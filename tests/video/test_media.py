"""V1 media access: manifest, PTS mapping, VFR, rotation, cuts, duplicates, clips (section 18.1)."""

from __future__ import annotations

import json
import subprocess

import av
import cv2
import numpy as np
import pytest

from andaaz.schemas import FrameIndex, SourceManifest, Stage
from andaaz.video.frames import export_clip, fetch_frames, load_frame_image, pts_ms_from_id
from andaaz.video.ingest import detect_vfr, ingest_recording
from andaaz.video.timeline import index_recording


def vfr_time_ms(n: int) -> float:
    return n * 1000 / 30 if n < 30 else 1000 + (n - 30) * 100


def decoded_lumas(path) -> list[float]:
    """Mean gray level of every frame, decoded independently in presentation order."""
    with av.open(str(path)) as c:
        return [float(cv2.cvtColor(f.to_ndarray(format="bgr24"), cv2.COLOR_BGR2GRAY).mean())
                for f in c.decode(video=0)]


def nearest_frame(value: float, lumas: list[float]) -> int:
    return int(np.argmin([abs(value - x) for x in lumas]))


def luma(ctx, ref) -> float:
    img = load_frame_image(ctx, ref)
    return float(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).mean())


# --------------------------------------------------------------------------- ingest


def test_ingest_cfr_manifest(synth, make_ctx):
    ctx = make_ctx()
    art = ingest_recording(ctx, synth["cfr"])
    m = art.payload
    assert len(m.content_sha256) == 64
    assert m.has_audio and m.rotation == 0
    assert (m.display_width, m.display_height) == (320, 180)
    assert 3900 <= m.duration_ms <= 4100
    v = next(s for s in m.streams if s.codec_type == "video")
    assert v.codec_name == "h264" and v.time_base and v.start_pts is not None
    assert v.variable_frame_rate is False
    # H.264 without rotation: the original is the working copy; audio extracted at 16 kHz mono.
    assert m.working_ref == m.original_ref
    wav = ctx.store.local_path(ctx.key("media/audio.wav"))
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(wav)],
                                     capture_output=True, text=True, check=True).stdout)["streams"][0]
    assert info["sample_rate"] == "16000" and info["channels"] == 1
    # Persisted under the run key layout and reloadable.
    assert ctx.load(Stage.ingest, SourceManifest).payload == m


def test_ingest_vfr_without_audio(synth, make_ctx):
    ctx = make_ctx()
    art = ingest_recording(ctx, synth["vfr"])
    m = art.payload
    assert m.has_audio is False
    assert next(s for s in m.streams if s.codec_type == "video").variable_frame_rate is True
    codes = {d.code for d in art.diagnostics}
    assert {"no_audio", "variable_frame_rate"} <= codes
    assert not ctx.store.exists(ctx.key("media/audio.wav"))


def test_detect_vfr_rule():
    assert detect_vfr([0, 512, 1024, 1536, 2048]) is False
    assert detect_vfr([0, 512, 1024, 1536, 3072, 4608, 6144]) is True


def test_rotation_metadata_and_working_copy(synth, make_ctx):
    ctx = make_ctx("rot-01")
    art = ingest_recording(ctx, synth["rot"])
    m = art.payload
    assert m.rotation in (90, 270)
    assert (m.display_width, m.display_height) == (180, 320)
    assert m.working_ref != m.original_ref and "working_copy" in {d.code for d in art.diagnostics}
    # Our display orientation must match ffmpeg's autorotated working copy pixel-for-pixel (roughly).
    refs = fetch_frames(ctx, m, times_ms=[1000])
    ours = load_frame_image(ctx, refs[0])
    assert ours.shape[:2] == (320, 180)
    with av.open(str(ctx.store.local_path(m.working_ref))) as c:
        theirs = None
        for fr in c.decode(video=0):
            if float(fr.pts * fr.time_base) >= 1.0 - 1e-3:
                theirs = fr.to_ndarray(format="bgr24")
                break
    assert theirs is not None and theirs.shape[:2] == (320, 180)
    assert float(np.mean(np.abs(ours.astype(int) - theirs.astype(int)))) < 12
    # Rotating the other way (a sign error on the display matrix) would not match.
    wrong = cv2.rotate(ours, cv2.ROTATE_180)
    assert float(np.mean(np.abs(wrong.astype(int) - theirs.astype(int)))) > 25


def test_av1_or_hevc_would_need_working_copy():
    from andaaz.schemas import StreamInfo
    from andaaz.video.ingest import needs_working_copy

    m = SourceManifest(recording_id="x", original_ref="k", content_sha256="0" * 64, duration_ms=1000,
                       has_audio=False, streams=[StreamInfo(index=0, codec_type="video", codec_name="av1")])
    assert needs_working_copy(m) == ["codec:av1"]


# --------------------------------------------------------------------------- PTS mapping


def test_fetch_frames_returns_actual_pts_cfr(synth, make_ctx):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["cfr"]).payload
    times = [0, 510, 1234, 2999, 3500]
    refs = fetch_frames(ctx, m, times_ms=times)
    lumas = decoded_lumas(synth["cfr"])
    assert [r.requested_ms for r in refs] == times
    for t, r in zip(times, refs, strict=True):
        n = int(np.floor(t * 30 / 1000 + 1e-9))
        assert r.pts_ms == round(n * 1000 / 30)
        assert r.pts_ms <= t < r.pts_ms + 34
        assert nearest_frame(luma(ctx, r), lumas) == n  # the picture really is frame n
        assert pts_ms_from_id(r.frame_id) == r.pts_ms


def test_fetch_frames_vfr_uses_pts_not_frame_number(synth, make_ctx):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["vfr"]).payload
    times = [500, 1050, 2000, 4420, 6900]
    refs = fetch_frames(ctx, m, times_ms=times)
    lumas = decoded_lumas(synth["vfr"])
    for t, r in zip(times, refs, strict=True):
        n = nearest_frame(luma(ctx, r), lumas)
        assert abs(r.pts_ms - vfr_time_ms(n)) <= 1, (t, n, r.pts_ms)
        assert r.pts_ms <= t
    # Nominal-FPS arithmetic would put 4.42 s at frame 132, which does not exist; PTS gives frame 64.
    assert nearest_frame(luma(ctx, refs[3]), lumas) == 64


def test_burst_duplicates_marked_and_ids_parse(synth, make_ctx):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["vfr"]).payload
    # 20 fps burst over a 10 fps section: every second request lands on the same source frame.
    refs = fetch_frames(ctx, m, times_ms=[3000 + 50 * k for k in range(6)])
    originals = [r for r in refs if r.duplicate_of is None]
    dups = [r for r in refs if r.duplicate_of]
    assert len(originals) == 3 and len(dups) == 3
    assert all(d.duplicate_of in {o.frame_id for o in originals} for d in dups)
    assert len({r.frame_id for r in refs}) == len(refs)
    assert all(pts_ms_from_id(d.frame_id) == d.pts_ms for d in dups)


def test_fetch_by_frame_id_and_crop_keeps_parent(synth, make_ctx):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["cfr"]).payload
    first = fetch_frames(ctx, m, times_ms=[1500])[0]
    again = fetch_frames(ctx, m, frame_ids=[first.frame_id])[0]
    assert again.frame_id == first.frame_id and again.pts == first.pts
    crop = fetch_frames(ctx, m, frame_ids=[first.frame_id], crop=(0.25, 0.25, 0.5, 0.5))[0]
    assert crop.crop is not None and crop.crop.parent_frame_id == first.frame_id
    assert crop.frame_id.startswith(first.frame_id + ".c")
    assert (crop.width, crop.height) == (160, 90)


# --------------------------------------------------------------------------- index, cuts, gaps


def test_index_cfr_two_fps_cut_and_scenes(synth, make_ctx):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["cfr"]).payload
    art = index_recording(ctx, m, rate_fps=2.0)
    ix = art.payload
    assert [f.requested_ms for f in ix.frames] == [0, 500, 1000, 1500, 2000, 2500, 3000, 3500]
    assert all(0 <= f.requested_ms - f.pts_ms < 34 for f in ix.frames)
    assert all(f.ref and ctx.store.exists(f.ref) for f in ix.frames)
    assert len(ix.scenes) == 2
    cut = ix.scenes[1]
    assert cut.boundary_kind == "cut" and abs(cut.start_ms - 2000) <= 70
    assert [f.scene_id for f in ix.frames] == ["scene-001"] * 4 + ["scene-002"] * 4
    assert any(g.gap_kind == "cut" for g in ix.gaps)
    assert ctx.load(Stage.frame_index, FrameIndex).payload == ix


def test_index_configurable_rate_vfr(synth, make_ctx):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["vfr"]).payload
    ix = index_recording(ctx, m, rate_fps=20.0).payload
    # Requested 20 fps over a 10 fps section: duplicates are marked, not counted as new evidence.
    late = [f for f in ix.frames if f.requested_ms >= 1100]
    assert sum(1 for f in late if f.duplicate_of) >= len(late) // 2 - 1
    for f in ix.frames:
        assert f.pts_ms <= f.requested_ms
    # No cut in a single continuous synthetic shot (luma ramps slowly).
    assert len(ix.scenes) == 1


def test_static_frames_marked_duplicate(tmp_path, make_ctx):
    still = tmp_path / "still.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=160x90:r=10:d=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(still)], check=True)
    ctx = make_ctx("still")
    m = ingest_recording(ctx, still).payload
    ix = index_recording(ctx, m, rate_fps=2.0).payload
    assert ix.frames[0].duplicate_of is None
    assert all(f.duplicate_of == ix.frames[0].frame_id for f in ix.frames[1:])


def test_quality_detectors_on_arrays():
    from andaaz.video import quality as Q

    rng = np.random.default_rng(0)
    sharp = (rng.random((180, 320, 3)) * 255).astype(np.uint8)
    blurred = cv2.GaussianBlur(sharp, (31, 31), 10)
    assert Q.frame_quality(sharp).sharpness > 10 * Q.frame_quality(blurred).sharpness
    assert "dark" in Q.frame_quality(np.full((90, 160, 3), 5, np.uint8)).flags
    assert "bright" in Q.frame_quality(np.full((90, 160, 3), 250, np.uint8)).flags
    qs = [Q.frame_quality(sharp) for _ in range(5)] + [Q.frame_quality(blurred)]
    Q.mark_blur(qs)
    assert "blur" in qs[-1].flags and "blur" not in qs[0].flags
    # Global shift: a pan of 8 px is measured.
    base = cv2.GaussianBlur((rng.random((90, 160)) * 255).astype(np.float32), (5, 5), 1)
    moved = np.roll(base, 8, axis=1)
    assert 6 < Q.global_shift(base, moved) < 10
    # Haze proxy: a washed-out (steamy) frame has a higher dark channel.
    hazy = cv2.addWeighted(sharp, 0.4, np.full_like(sharp, 230), 0.6, 0)
    assert Q.dark_channel_mean(hazy) > Q.dark_channel_mean(sharp) + 50


def test_cut_detector_ignores_gradual_change():
    from andaaz.video import quality as Q

    rng = np.random.default_rng(1)
    texture = rng.integers(0, 120, (90, 160, 3)).astype(np.int16)
    other = rng.integers(0, 120, (90, 160, 3)).astype(np.int16)
    samples = []
    for i in range(40):
        img = texture + np.array([40 + i, 60, 100 - i // 2], np.int16)  # slow drift (lighting/stirring)
        if i >= 25:
            img = other + np.array([10, 130, 20], np.int16)  # hard cut to a different shot
        samples.append(Q.scan_sample(i * 66, np.clip(img, 0, 255).astype(np.uint8)))
    cuts = Q.detect_cuts(samples)
    assert len(cuts) == 1 and cuts[0][1] == 25 * 66


# --------------------------------------------------------------------------- clips


def test_export_clip_has_sound_and_right_window(synth, make_ctx):
    ctx = make_ctx()
    m = ingest_recording(ctx, synth["cfr"]).payload
    key = export_clip(ctx, m, 500, 1500)
    path = ctx.store.local_path(key)
    cmd = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]
    info = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
    kinds = {s["codec_type"]: s for s in info["streams"]}
    assert kinds["video"]["codec_name"] == "h264" and "audio" in kinds
    assert abs(float(info["format"]["duration"]) - 1.0) < 0.1
    with av.open(str(path)) as c:
        first = next(c.decode(video=0)).to_ndarray(format="gray")
    # First frame of the clip is source frame 15 (0.5 s). Y plane of the clip vs Y of the source.
    with av.open(str(synth["cfr"])) as c:
        src_y = [float(f.to_ndarray(format="gray").mean()) for f in c.decode(video=0)]
    assert nearest_frame(float(first.mean()), src_y) in (14, 15, 16)
    with pytest.raises(ValueError):
        export_clip(ctx, m, 1500, 1500)

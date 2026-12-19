"""Ingest an original recording: hash, probe, working copy, 16 kHz mono audio (section 12.1).

Time convention: recording-relative milliseconds are ``pts * time_base * 1000 - origin_offset_ms``
where ``origin_offset_ms`` is the earliest stream start in the container (the shared origin).
Raw stream start PTS and time bases are kept in ``SourceManifest.streams`` for debugging.

Rotation convention: ``SourceManifest.rotation`` is the clockwise rotation (0/90/180/270) that turns
stored pixels into the displayed orientation. ``display_width``/``display_height`` are post-rotation.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

from andaaz.runtime import LocalStore, RunContext, sha256_file
from andaaz.schemas import Artifact, Diagnostic, Severity, SourceManifest, Stage, StreamInfo

# Codecs a browser and the Bedrock video models handle without a working copy.
_DIRECT_VIDEO_CODECS = {"h264"}
_DIRECT_CONTAINERS = {"mov,mp4,m4a,3gp,3g2,mj2"}

ORIGINAL_KEY = "media/original{ext}"
WORKING_KEY = "media/working.mp4"
AUDIO_KEY = "media/audio.wav"


class MediaError(RuntimeError):
    pass


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise MediaError(f"{cmd[0]} failed ({proc.returncode}): {proc.stderr.strip()[-800:]}")
    return proc


def ffprobe(path: Path) -> dict[str, Any]:
    out = _run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)])
    return json.loads(out.stdout)


def _rotation_cw(stream: dict[str, Any]) -> int:
    """Clockwise display rotation from the display matrix (ffprobe reports counter-clockwise)."""
    ccw = None
    for sd in stream.get("side_data_list", []) or []:
        if "rotation" in sd:
            ccw = float(sd["rotation"])
    if ccw is None and "rotate" in (stream.get("tags") or {}):
        # Legacy tag is already clockwise.
        return int(round(float(stream["tags"]["rotate"]))) % 360
    if ccw is None:
        return 0
    return int(round(-ccw)) % 360


def _fraction(value: str | None) -> Fraction | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        f = Fraction(value)
    except (ValueError, ZeroDivisionError):
        return None
    return f if f > 0 else None


def video_packet_pts(path: Path, stream_index: int) -> list[int]:
    """Presentation timestamps of every video packet (demux only, no decode), sorted."""
    out = _run(["ffprobe", "-v", "error", "-select_streams", str(stream_index), "-show_entries",
                "packet=pts", "-of", "csv=p=0", str(path)])
    pts = [int(line.split(",")[0]) for line in out.stdout.split() if line and line.split(",")[0] != "N/A"]
    return sorted(pts)


def detect_vfr(pts: list[int], tolerance: float = 0.1, min_fraction: float = 0.02) -> bool:
    """True when frame durations vary: more than ``min_fraction`` of deltas differ from the
    median delta by more than ``tolerance`` (relative)."""
    if len(pts) < 3:
        return False
    deltas = [b - a for a, b in zip(pts, pts[1:], strict=False) if b > a]
    if not deltas:
        return False
    med = sorted(deltas)[len(deltas) // 2]
    off = sum(1 for d in deltas if abs(d - med) > tolerance * med)
    return off / len(deltas) > min_fraction


def _start_ms(stream: dict[str, Any]) -> float:
    tb = _fraction(stream.get("time_base"))
    sp = stream.get("start_pts")
    if tb is None or sp is None:
        st = stream.get("start_time")
        return float(st) * 1000 if st not in (None, "N/A") else 0.0
    return float(sp * tb * 1000)


def probe_manifest(recording_id: str, path: Path, original_ref: str,
                   sha: str) -> tuple[SourceManifest, list[Diagnostic]]:
    info = ffprobe(path)
    fmt = info.get("format", {})
    diags: list[Diagnostic] = []
    streams: list[StreamInfo] = []
    raw_streams = info.get("streams", [])
    video = [s for s in raw_streams if s.get("codec_type") == "video"
             and not (s.get("disposition") or {}).get("attached_pic")]
    audio = [s for s in raw_streams if s.get("codec_type") == "audio"]
    origin = min((_start_ms(s) for s in video + audio), default=0.0)

    for s in raw_streams:
        ctype = s.get("codec_type")
        ctype = ctype if ctype in {"video", "audio", "subtitle", "data"} else "other"
        dur = s.get("duration")
        dur_ms = int(round(float(dur) * 1000)) if dur not in (None, "N/A") else None
        avg = _fraction(s.get("avg_frame_rate"))
        vfr = None
        if ctype == "video" and s in video:
            pts = video_packet_pts(path, s["index"])
            vfr = detect_vfr(pts)
            r = _fraction(s.get("r_frame_rate"))
            if vfr:
                diags.append(Diagnostic(code="variable_frame_rate", severity=Severity.info,
                                        message=f"stream {s['index']} has variable frame durations "
                                                f"(nominal {r}); times come from PTS", stage=Stage.ingest))
        streams.append(StreamInfo(
            index=s["index"], codec_type=ctype, codec_name=s.get("codec_name"),
            time_base=s.get("time_base"), start_pts=s.get("start_pts"), duration_ms=dur_ms,
            width=s.get("width"), height=s.get("height"),
            rotation=_rotation_cw(s) if ctype == "video" else 0,
            avg_fps=float(avg) if (avg and ctype == "video") else None, variable_frame_rate=vfr,
        ))

    if not video:
        raise MediaError("no video stream")
    v = video[0]
    rot = _rotation_cw(v)
    w, h = v.get("width"), v.get("height")
    dw, dh = (h, w) if rot in (90, 270) else (w, h)
    fdur = fmt.get("duration")
    if fdur not in (None, "N/A"):
        duration_ms = int(round(float(fdur) * 1000 - (origin - float(fmt.get("start_time") or 0) * 1000)))
    else:
        duration_ms = max((st.duration_ms or 0) for st in streams)
    if not audio:
        diags.append(Diagnostic(code="no_audio", severity=Severity.warning,
                                message="recording has no audio stream; speech evidence unavailable",
                                stage=Stage.ingest))
    manifest = SourceManifest(
        recording_id=recording_id, original_ref=original_ref, content_sha256=sha,
        duration_ms=max(duration_ms, 1), has_audio=bool(audio), has_video=True,
        origin_offset_ms=int(round(origin)), display_width=dw, display_height=dh, rotation=rot,
        streams=streams,
    )
    return manifest, diags


def needs_working_copy(manifest: SourceManifest, format_name: str | None = None) -> list[str]:
    """Reasons a browser/model-friendly H.264 working copy is required (empty = use original)."""
    reasons = []
    v = primary_video(manifest)
    if v.codec_name not in _DIRECT_VIDEO_CODECS:
        reasons.append(f"codec:{v.codec_name}")
    if manifest.rotation:
        reasons.append(f"rotation:{manifest.rotation}")
    if format_name is not None and format_name not in _DIRECT_CONTAINERS:
        reasons.append(f"container:{format_name}")
    a = [s for s in manifest.streams if s.codec_type == "audio"]
    if a and a[0].codec_name not in {"aac", "mp3"}:
        reasons.append(f"audio:{a[0].codec_name}")
    return reasons


def primary_video(manifest: SourceManifest) -> StreamInfo:
    for s in manifest.streams:
        if s.codec_type == "video":
            return s
    raise MediaError("manifest has no video stream")


def primary_audio(manifest: SourceManifest) -> StreamInfo | None:
    return next((s for s in manifest.streams if s.codec_type == "audio"), None)


def audio_offset_ms(manifest: SourceManifest) -> int:
    """Recording-relative start of the extracted audio (audio.wav time 0)."""
    a = primary_audio(manifest)
    if a is None or a.start_pts is None or not a.time_base:
        return 0
    return int(round(float(a.start_pts * Fraction(a.time_base) * 1000))) - manifest.origin_offset_ms


def make_working_copy(src: Path, dst: Path, has_audio: bool) -> None:
    """H.264/AAC MP4 in display orientation, keeping source timestamps (no frame-rate conversion)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:v:0"]
    if has_audio:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
            "-fps_mode", "passthrough", "-movflags", "+faststart", str(dst)]
    _run(cmd)


def extract_audio(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    _run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-vn", "-ac", "1",
          "-ar", "16000", "-c:a", "pcm_s16le", str(dst)])


def scratch_path(ctx: RunContext, key: str) -> Path:
    """Where to write a file destined for ``key``: in place for LocalStore, else a temp cache."""
    if isinstance(ctx.store, LocalStore):
        p = ctx.store.local_path(key)
    else:
        p = Path(tempfile.gettempdir()) / "andaaz-scratch" / key
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def commit_file(ctx: RunContext, key: str, path: Path, content_type: str) -> str:
    """Make ``path`` available under ``key`` (no-op when it was written in place)."""
    if isinstance(ctx.store, LocalStore):
        target = ctx.store.local_path(key)
        if target.resolve() != Path(path).resolve():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    else:
        ctx.store.put_bytes(key, Path(path).read_bytes(), content_type)
    return key


def ingest_recording(ctx: RunContext, source_path: Path) -> Artifact[SourceManifest]:
    source_path = Path(source_path)
    sha = sha256_file(source_path)
    ext = source_path.suffix.lower() or ".bin"
    original_key = ctx.key(ORIGINAL_KEY.format(ext=ext))
    commit_file(ctx, original_key, source_path, "video/mp4")

    manifest, diags = probe_manifest(ctx.recording_id, source_path, original_key, sha)
    fmt = ffprobe(source_path).get("format", {}).get("format_name")
    reasons = needs_working_copy(manifest, fmt)
    hashes = {"original": sha}
    if reasons:
        tmp = scratch_path(ctx, ctx.key(WORKING_KEY))
        make_working_copy(source_path, tmp, manifest.has_audio)
        working_key = commit_file(ctx, ctx.key(WORKING_KEY), tmp, "video/mp4")
        diags.append(Diagnostic(code="working_copy", severity=Severity.info,
                                message="H.264 working copy created: " + ", ".join(reasons),
                                stage=Stage.ingest))
        hashes["working"] = sha256_file(tmp)
    else:
        working_key = original_key
    manifest = manifest.model_copy(update={"working_ref": working_key})

    if manifest.has_audio:
        tmpa = scratch_path(ctx, ctx.key(AUDIO_KEY))
        extract_audio(source_path, tmpa)
        commit_file(ctx, ctx.key(AUDIO_KEY), tmpa, "audio/wav")
        hashes["audio"] = sha256_file(tmpa)

    art = Artifact[SourceManifest](envelope=ctx.envelope(Stage.ingest, hashes=hashes), payload=manifest,
                                   diagnostics=diags)
    ctx.save(art)
    return art


def source_path(ctx: RunContext, manifest: SourceManifest) -> Path:
    """Local path of the original (frames are decoded from the original for full fidelity)."""
    return Path(ctx.store.local_path(manifest.original_ref))

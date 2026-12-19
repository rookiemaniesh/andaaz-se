"""PTS-accurate frame access: decode, ordered bursts, crops and short clips (section 12.1).

Frames are decoded from the original with PyAV. Every returned frame carries its actual source PTS
and time base; the requested time is stored separately. Frame IDs derive from the actual
recording-relative time (``F012500`` = 12.500 s), so the same source frame gets the same ID whether
it came from the periodic index or a dense burst. Times are never derived from frame number.
"""

from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import av
import cv2
import numpy as np

from andaaz.runtime import RunContext
from andaaz.schemas import Crop, FrameRef, SourceManifest
from andaaz.video.ingest import MediaError, commit_file, primary_video, scratch_path, source_path

FRAME_KEY = "media/frames/{frame_id}.jpg"
CLIP_KEY = "media/clips/{clip_id}.mp4"
JPEG_QUALITY = 88


@dataclass
class DecodedFrame:
    pts: int
    time_base: Fraction
    pts_ms: int  # recording-relative, rounded
    pts_ms_exact: float
    image: np.ndarray  # BGR, display orientation
    key_frame: bool


def frame_id_for(pts_ms: int, suffix: str = "") -> str:
    return f"F{pts_ms:06d}{suffix}"


def pts_ms_from_id(frame_id: str) -> int:
    """Recording time encoded in a frame ID (``F012500`` or ``F012500.c1a2b``)."""
    if not frame_id.startswith("F"):
        raise ValueError(f"not a frame id: {frame_id}")
    digits = frame_id[1:].split(".", 1)[0]
    return int(digits)


def rotate_display(img: np.ndarray, rotation_cw: int) -> np.ndarray:
    if rotation_cw == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if rotation_cw == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if rotation_cw == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return img


def _open(path: Path):
    container = av.open(str(path))
    stream = container.streams.video[0]
    stream.codec_context.thread_type = "AUTO"
    return container, stream


def _to_ms(pts: int, tb: Fraction, origin_ms: int) -> float:
    return float(pts * tb * 1000) - origin_ms


def iter_decoded(path: Path, manifest: SourceManifest, *, width: int | None = None,
                 height: int | None = None) -> Iterator[DecodedFrame]:
    """Decode every frame in presentation order. Optional (stored-orientation) resize for scans."""
    container, stream = _open(path)
    rot = manifest.rotation
    try:
        for frame in container.decode(stream):
            if frame.pts is None:
                continue
            tb = frame.time_base or stream.time_base
            if width and height:
                img = frame.reformat(width=width, height=height, format="bgr24").to_ndarray()
            else:
                img = frame.to_ndarray(format="bgr24")
            ms = _to_ms(frame.pts, tb, manifest.origin_offset_ms)
            yield DecodedFrame(pts=frame.pts, time_base=Fraction(tb), pts_ms=max(0, int(round(ms))),
                               pts_ms_exact=ms, image=rotate_display(img, rot), key_frame=frame.key_frame)
    finally:
        container.close()


def select_at(frames: Iterable[DecodedFrame],
              targets_ms: list[float]) -> Iterator[tuple[float, DecodedFrame]]:
    """For each sorted target time yield the frame being displayed at that time (last frame with
    PTS <= target; the first frame for targets before it). Consumes ``frames`` once."""
    targets = sorted(targets_ms)
    i = 0
    prev: DecodedFrame | None = None
    for fr in frames:
        while i < len(targets) and fr.pts_ms_exact > targets[i] + 1e-6:
            yield targets[i], (prev or fr)
            i += 1
        if i >= len(targets):
            return
        prev = fr
    while i < len(targets) and prev is not None:
        yield targets[i], prev
        i += 1


# ---------------------------------------------------------------------------
# Storage helpers
# ---------------------------------------------------------------------------


def encode_jpeg(img: np.ndarray, max_width: int | None = None, quality: int = JPEG_QUALITY) -> bytes:
    if max_width and img.shape[1] > max_width:
        scale = max_width / img.shape[1]
        img = cv2.resize(img, (max_width, int(round(img.shape[0] * scale))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise MediaError("jpeg encode failed")
    return buf.tobytes()


def store_frame(ctx: RunContext, frame_id: str, img: np.ndarray) -> str:
    key = ctx.key(FRAME_KEY.format(frame_id=frame_id))
    if not ctx.store.exists(key):
        ctx.store.put_bytes(key, encode_jpeg(img), "image/jpeg")
    return key


def load_frame_bytes(ctx: RunContext, ref: FrameRef, max_width: int | None = None) -> bytes:
    if ref.ref is None:
        raise MediaError(f"frame {ref.frame_id} has no stored image")
    data = ctx.store.get_bytes(ref.ref)
    if max_width is None:
        return data
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return encode_jpeg(img, max_width=max_width, quality=85)


def load_frame_image(ctx: RunContext, ref: FrameRef) -> np.ndarray:
    data = ctx.store.get_bytes(ref.ref)  # type: ignore[arg-type]
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def apply_crop(img: np.ndarray, crop: Crop) -> np.ndarray:
    h, w = img.shape[:2]
    x0, y0 = int(crop.x * w), int(crop.y * h)
    x1, y1 = min(w, int(round((crop.x + crop.w) * w))), min(h, int(round((crop.y + crop.h) * h)))
    return img[y0:max(y1, y0 + 1), x0:max(x1, x0 + 1)]


def crop_suffix(crop: Crop) -> str:
    h = hashlib.sha1(f"{crop.x:.4f},{crop.y:.4f},{crop.w:.4f},{crop.h:.4f}".encode()).hexdigest()[:6]
    return f".c{h}"


# ---------------------------------------------------------------------------
# Ordered bursts
# ---------------------------------------------------------------------------


def fetch_frames(ctx: RunContext, manifest: SourceManifest, *, times_ms: list[float] | None = None,
                 frame_ids: list[str] | None = None, crop: tuple[float, float, float, float] | None = None,
                 store: bool = True, reseek_gap_ms: float = 4000) -> list[FrameRef]:
    """Fetch the frames displayed at ``times_ms`` (or the frames named by ``frame_ids``) in time order.

    Seeks to the keyframe preceding each burst, decodes forward and verifies the returned PTS. The
    returned ``FrameRef.pts_ms`` is the actual frame time; ``requested_ms`` is the request. A
    request that lands on the same source frame as an earlier one is marked ``duplicate_of``.
    ``crop`` is a normalized (x, y, w, h) box in display orientation; the parent ID is kept.
    """
    if (times_ms is None) == (frame_ids is None):
        raise ValueError("pass exactly one of times_ms or frame_ids")
    targets = sorted(float(t) for t in (times_ms if times_ms is not None
                                        else [pts_ms_from_id(f) for f in frame_ids or []]))
    if not targets:
        return []
    path = source_path(ctx, manifest)
    v = primary_video(manifest)
    tb = Fraction(v.time_base) if v.time_base else None
    container, stream = _open(path)
    tb = tb or Fraction(stream.time_base)
    results: list[tuple[float, DecodedFrame]] = []
    try:
        i = 0
        while i < len(targets):
            # Burst: consecutive targets within reseek_gap_ms share one seek.
            j = i + 1
            while j < len(targets) and targets[j] - targets[j - 1] <= reseek_gap_ms:
                j += 1
            burst = targets[i:j]
            seek_pts = int((burst[0] + manifest.origin_offset_ms) / 1000 / tb)
            container.seek(max(seek_pts, 0), stream=stream, backward=True, any_frame=False)

            def gen():
                for frame in container.decode(stream):
                    if frame.pts is None:
                        continue
                    ftb = Fraction(frame.time_base or stream.time_base)
                    ms = _to_ms(frame.pts, ftb, manifest.origin_offset_ms)
                    yield frame, ftb, ms

            prev = None
            k = 0
            for frame, ftb, ms in gen():
                while k < len(burst) and ms > burst[k] + 1e-6:
                    chosen = prev if prev is not None else (frame, ftb, ms)
                    results.append((burst[k], _materialize(*chosen, manifest)))
                    k += 1
                if k >= len(burst):
                    break
                prev = (frame, ftb, ms)
            while k < len(burst) and prev is not None:
                results.append((burst[k], _materialize(*prev, manifest)))
                k += 1
            i = j
    finally:
        container.close()

    refs: list[FrameRef] = []
    seen: dict[int, str] = {}
    crop_obj = None
    for requested, fr in results:
        # A frame far after the target means the decoder could not supply it (e.g. before first frame).
        quality = ["seek_after_target"] if fr.pts_ms_exact - requested > 500 else []
        fid = frame_id_for(fr.pts_ms)
        img = fr.image
        if crop is not None:
            crop_obj = Crop(parent_frame_id=fid, x=crop[0], y=crop[1], w=crop[2], h=crop[3])
            img = apply_crop(img, crop_obj)
            fid = fid + crop_suffix(crop_obj)
        dup = seen.get(fr.pts)
        ref_key = store_frame(ctx, fid, img) if store else None
        refs.append(FrameRef(
            frame_id=fid if dup is None else f"{fid}.r{sum(1 for r in refs if r.duplicate_of == dup) + 1}",
            stream_index=v.index, pts=fr.pts, time_base=str(fr.time_base), pts_ms=fr.pts_ms,
            requested_ms=max(0, int(round(requested))), ref=ref_key, width=img.shape[1],
            height=img.shape[0], crop=crop_obj, quality=quality, duplicate_of=dup,
        ))
        if dup is None:
            seen[fr.pts] = fid
    return refs


def _materialize(frame, ftb: Fraction, ms: float, manifest: SourceManifest) -> DecodedFrame:
    img = rotate_display(frame.to_ndarray(format="bgr24"), manifest.rotation)
    return DecodedFrame(pts=frame.pts, time_base=ftb, pts_ms=max(0, int(round(ms))), pts_ms_exact=ms,
                        image=img, key_frame=frame.key_frame)


# ---------------------------------------------------------------------------
# Clips
# ---------------------------------------------------------------------------


def export_clip(ctx: RunContext, manifest: SourceManifest, start_ms: int, end_ms: int,
                *, clip_id: str | None = None, max_height: int = 720) -> str:
    """Short H.264/AAC MP4 of [start_ms, end_ms) with original sound, display orientation.

    Returns the store key. The clip's own time 0 corresponds to ``start_ms`` in the recording.
    """
    if end_ms <= start_ms:
        raise ValueError("end_ms must be greater than start_ms")
    start_ms = max(0, start_ms)
    end_ms = min(end_ms, manifest.duration_ms)
    clip_id = clip_id or f"clip-{start_ms:06d}-{end_ms:06d}"
    key = ctx.key(CLIP_KEY.format(clip_id=clip_id))
    if ctx.store.exists(key):
        return key
    src = source_path(ctx, manifest)
    out = scratch_path(ctx, key)
    abs_start = (start_ms + manifest.origin_offset_ms) / 1000
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{abs_start:.3f}", "-i", str(src),
           "-t", f"{(end_ms - start_ms) / 1000:.3f}", "-map", "0:v:0"]
    if manifest.has_audio:
        cmd += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "128k"]
    cmd += ["-vf", f"scale=-2:'min({max_height},ih)'", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "23", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise MediaError(f"clip export failed: {proc.stderr.strip()[-500:]}")
    commit_file(ctx, key, out, "video/mp4")
    return key

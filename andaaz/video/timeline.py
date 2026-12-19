"""Periodic PTS-accurate frame index with scenes, quality flags and gaps (section 12.1–12.2).

One decode pass over the original:
- every frame (capped at ``scan_fps``) feeds cut and motion detection at 160 px width;
- at each requested time ``k / rate_fps`` the frame on screen at that time is selected, its actual
  PTS recorded next to the requested time, and the full-resolution image stored by frame ID.
Indexing a frame does not mean a model saw it.
"""

from __future__ import annotations

from fractions import Fraction

import av
import cv2
import numpy as np

from andaaz.runtime import RunContext
from andaaz.schemas import Artifact, Diagnostic, FrameIndex, FrameRef, Severity, SourceManifest, Stage
from andaaz.video import quality as Q
from andaaz.video.frames import frame_id_for, rotate_display, store_frame
from andaaz.video.ingest import primary_video, source_path

SCAN_W, SCAN_H = 160, 90
DUPLICATE_MAD = 0.6  # mean absolute luma difference below which two indexed frames are identical


def _scan_size(manifest: SourceManifest) -> tuple[int, int]:
    v = primary_video(manifest)
    if v.width and v.height:
        h = max(2, int(round(SCAN_W * v.height / v.width)) // 2 * 2)
        return SCAN_W, h
    return SCAN_W, SCAN_H


def index_recording(ctx: RunContext, manifest: SourceManifest, rate_fps: float = 2.0,
                    scan_fps: float = 15.0, store_images: bool = True) -> Artifact[FrameIndex]:
    if rate_fps <= 0:
        raise ValueError("rate_fps must be positive")
    path = source_path(ctx, manifest)
    v = primary_video(manifest)
    step_ms = 1000.0 / rate_fps
    n_targets = int(np.floor((manifest.duration_ms - 1) / step_ms)) + 1
    targets = [k * step_ms for k in range(n_targets)]
    sw, sh = _scan_size(manifest)

    container = av.open(str(path))
    stream = container.streams.video[0]
    stream.codec_context.thread_type = "AUTO"
    scan: list[Q.ScanSample] = []
    frame_times: list[float] = []
    selected: list[tuple[float, int, Fraction, float, np.ndarray, np.ndarray]] = []
    ti = 0
    prev = None  # (frame, tb, ms, small)
    last_scan_ms = -1e9

    def select(target: float, item) -> None:
        frame, tb, ms, small = item
        full = rotate_display(frame.to_ndarray(format="bgr24"), manifest.rotation)
        selected.append((target, frame.pts, tb, ms, full, small))

    try:
        for frame in container.decode(stream):
            if frame.pts is None:
                continue
            tb = Fraction(frame.time_base or stream.time_base)
            ms = float(frame.pts * tb * 1000) - manifest.origin_offset_ms
            frame_times.append(ms)
            small = rotate_display(frame.reformat(width=sw, height=sh, format="bgr24").to_ndarray(),
                                   manifest.rotation)
            if ms - last_scan_ms >= 1000.0 / scan_fps - 1e-6:
                scan.append(Q.scan_sample(max(0, int(round(ms))), small))
                last_scan_ms = ms
            while ti < len(targets) and ms > targets[ti] + 1e-6:
                select(targets[ti], prev if prev is not None else (frame, tb, ms, small))
                ti += 1
            prev = (frame, tb, ms, small)
        while ti < len(targets) and prev is not None:
            select(targets[ti], prev)
            ti += 1
    finally:
        container.close()

    diags: list[Diagnostic] = []
    duration = manifest.duration_ms

    # Cuts, scenes, motion, PTS holes.
    cuts = Q.detect_cuts(scan)
    scenes = Q.scenes_from_cuts(cuts, duration)
    motion = Q.motion_track(scan, cuts)
    pts_gaps: list[tuple[int, int]] = []
    if len(frame_times) > 2:
        deltas = np.diff(frame_times)
        med = float(np.median(deltas))
        for a, d in zip(frame_times, deltas, strict=False):
            if d > max(3 * med, 500):
                pts_gaps.append((max(0, int(round(a))), int(round(a + d))))

    # Build frame refs.
    refs: list[FrameRef] = []
    qualities: list[Q.FrameQuality] = []
    by_pts: dict[int, str] = {}
    last_small = None
    last_id = None
    used_ids: set[str] = set()
    for target, pts, tb, ms, full, small in selected:
        pts_ms = max(0, int(round(ms)))
        dup = by_pts.get(pts)
        if dup is not None:
            fid = f"{dup}.r{sum(1 for r in refs if r.duplicate_of == dup) + 1}"
            key = next(r.ref for r in refs if r.frame_id == dup)
            q = qualities[[r.frame_id for r in refs].index(dup)]
        else:
            fid = frame_id_for(pts_ms)
            n = 0
            while fid in used_ids:  # distinct frames rounding to the same millisecond
                n += 1
                fid = frame_id_for(pts_ms, f".t{n}")
            key = store_frame(ctx, fid, full) if store_images else None
            q = Q.frame_quality(full)
            if last_small is not None:
                mad = float(np.mean(np.abs(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
                                           - cv2.cvtColor(last_small, cv2.COLOR_BGR2GRAY)
                                           .astype(np.float32))))
                if mad < DUPLICATE_MAD:
                    dup = last_id  # frozen/repeated picture: no additional evidence
            by_pts[pts] = fid
            last_small, last_id = small, (dup or fid)
        used_ids.add(fid)
        qualities.append(q)
        refs.append(FrameRef(frame_id=fid, stream_index=v.index, pts=pts, time_base=str(tb),
                             pts_ms=pts_ms, requested_ms=int(round(target)), ref=key,
                             width=full.shape[1], height=full.shape[0], duplicate_of=dup))

    Q.mark_blur(qualities)
    motion_flag = {t for t, val in motion if val > Q.MOTION_FRAC_PER_S}
    cut_times = [c[1] for c in cuts]
    for r, q in zip(refs, qualities, strict=False):
        flags = list(dict.fromkeys(q.flags))
        if any(abs(r.pts_ms - t) <= step_ms for t in motion_flag):
            flags.append("motion")
        if any(abs(r.pts_ms - t) < step_ms for t in cut_times):
            flags.append("near_cut")
        if r.pts_ms - (r.requested_ms or 0) > 1.5 * step_ms:
            flags.append("late_frame")
        r.quality = flags
        r.scene_id = next((s.scene_id for s in scenes if s.start_ms <= r.pts_ms < s.end_ms),
                          scenes[-1].scene_id if scenes else None)

    gaps = Q.quality_gaps([r.pts_ms for r in refs], qualities, motion, cuts, int(step_ms), duration,
                          pts_gaps)
    if pts_gaps:
        diags.append(Diagnostic(code="pts_holes", severity=Severity.warning,
                                message=f"{len(pts_gaps)} intervals without decoded frames",
                                ids=[g.id for g in gaps if g.gap_kind == "missing_video"],
                                stage=Stage.frame_index))
    n_dup = sum(1 for r in refs if r.duplicate_of)
    diags.append(Diagnostic(code="index_summary", severity=Severity.info,
                            message=f"{len(refs)} indexed frames at {rate_fps} fps, {len(frame_times)} "
                                    f"decoded, {len(cuts)} cuts, {len(scenes)} scenes, {n_dup} duplicates, "
                                    f"{len(gaps)} gaps", stage=Stage.frame_index))
    index = FrameIndex(recording_id=manifest.recording_id, rate_fps=rate_fps, frames=refs,
                       scenes=scenes, gaps=gaps)
    art = Artifact[FrameIndex](
        envelope=ctx.envelope(Stage.frame_index, inputs=[f"{manifest.recording_id}:{ctx.run_id}:ingest"],
                              hashes={"original": manifest.content_sha256},
                              prompt_version=f"index.v1@{rate_fps}fps"),
        payload=index, diagnostics=diags)
    ctx.save(art)
    return art


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------


def frames_in(index: FrameIndex, start_ms: int, end_ms: int, *, include_duplicates: bool = False
              ) -> list[FrameRef]:
    return [f for f in index.frames if start_ms <= f.pts_ms < end_ms
            and (include_duplicates or f.duplicate_of is None)]


def scene_at(index: FrameIndex, t_ms: int):
    for s in index.scenes:
        if s.start_ms <= t_ms < s.end_ms:
            return s
    return index.scenes[-1] if index.scenes else None


def gaps_between(index: FrameIndex, start_ms: int, end_ms: int, kinds: set[str] | None = None):
    return [g for g in index.gaps if g.start_ms < end_ms and g.end_ms > start_ms
            and (kinds is None or g.gap_kind in kinds)]

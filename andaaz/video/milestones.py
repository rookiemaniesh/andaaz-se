"""Retrieve the cook's own reference view just before an anchor action (section 15, Approach B).

"Carrots just before milk went in": the last clear, sharp, low-steam, low-motion frame of the same
continuous preparation before the anchor. Never generated imagery. If a camera cut separates the
best view from the anchor, or quality gaps lie between them, the result carries a gap warning.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from andaaz.runtime import RunContext
from andaaz.schemas import Action, FrameIndex, FrameRef, MilestoneFrame, SourceManifest
from andaaz.video import quality as Q
from andaaz.video.frames import fetch_frames, load_frame_image
from andaaz.video.timeline import gaps_between, scene_at

GUARD_MS = 300  # skip frames right at the anchor (the pour itself)
LOOKBACK_MS = 20_000
DENSE_LOOKBACK_MS = 3_000
MIN_REL_SHARPNESS = 0.6
MAX_HAZE_RISE = 15.0
MAX_MOTION_MAD = 18.0


@dataclass
class Scored:
    ref: FrameRef
    sharpness: float
    haze: float
    motion: float
    flags: list[str]


def _score(ctx: RunContext, refs: list[FrameRef]) -> list[Scored]:
    out: list[Scored] = []
    prev_small = None
    for r in sorted(refs, key=lambda f: f.pts_ms):
        img = load_frame_image(ctx, r)
        q = Q.frame_quality(img)
        small = cv2.cvtColor(cv2.resize(img, (160, 90)), cv2.COLOR_BGR2GRAY).astype(np.float32)
        motion = float(np.mean(np.abs(small - prev_small))) if prev_small is not None else 0.0
        prev_small = small
        out.append(Scored(r, q.sharpness, q.haze, motion, list(dict.fromkeys(q.flags + list(r.quality)))))
    return out


def _acceptable(s: Scored, med_sharp: float, med_haze: float) -> bool:
    return (not ({"dark", "bright", "blur", "motion"} & set(s.flags))
            and s.sharpness >= MIN_REL_SHARPNESS * med_sharp and s.sharpness >= Q.BLUR_ABS
            and s.haze <= med_haze + MAX_HAZE_RISE and s.motion <= MAX_MOTION_MAD)


def retrieve_milestone(ctx: RunContext, anchor: Action | int, index: FrameIndex,
                       manifest: SourceManifest | None = None, *, label: str | None = None,
                       lookback_ms: int = LOOKBACK_MS, dense: bool = True,
                       evidence_ids: list[str] | None = None) -> MilestoneFrame | None:
    if isinstance(anchor, Action):
        if anchor.event_bounds_ms is None:
            return None
        anchor_ms = anchor.event_bounds_ms[0]
        evidence_ids = list(evidence_ids or anchor.evidence_ids)
    else:
        anchor_ms = int(anchor)
    scene = scene_at(index, anchor_ms)
    if scene is None:
        return None
    lo = max(scene.start_ms, anchor_ms - lookback_ms)
    hi = anchor_ms - GUARD_MS
    warning = None
    cands = [f for f in index.frames if lo <= f.pts_ms < hi and f.duplicate_of is None]
    if dense and manifest is not None and hi - lo > 0:
        times = [t for t in np.arange(max(lo, hi - DENSE_LOOKBACK_MS), hi, 200.0)]
        if times:
            have = {f.pts_ms for f in cands}
            cands += [f for f in fetch_frames(ctx, manifest, times_ms=times)
                      if f.duplicate_of is None and f.pts_ms not in have and lo <= f.pts_ms < hi]
            cands = [f.model_copy(update={"scene_id": scene.scene_id}) if f.scene_id is None else f
                     for f in cands]
    if len(cands) < 2:
        # The anchor's shot starts (almost) at the anchor: fall back to the previous shot, with a warning.
        prev = [s for s in index.scenes if s.end_ms <= scene.start_ms]
        if prev:
            p = prev[-1]
            start = max(p.start_ms, anchor_ms - lookback_ms)
            cands = [f for f in index.frames if start <= f.pts_ms < p.end_ms and f.duplicate_of is None]
            warning = (f"camera cut at {scene.start_ms} ms between this view and the anchor at "
                       f"{anchor_ms} ms; continuity with the anchored preparation is not verified")
    if not cands:
        return None
    scored = _score(ctx, cands)
    med_sharp = float(np.percentile([s.sharpness for s in scored], 80))  # sharp reference level
    med_haze = float(np.median([s.haze for s in scored]))
    good = [s for s in scored if _acceptable(s, med_sharp, med_haze)]
    if not good and warning is None:
        # Nothing clear in this shot: the last clear view of the previous shot, with a cut warning.
        prev = [s for s in index.scenes if s.end_ms <= scene.start_ms]
        if prev:
            p = prev[-1]
            back = [f for f in index.frames if f.duplicate_of is None
                    and max(p.start_ms, anchor_ms - lookback_ms) <= f.pts_ms < p.end_ms]
            back_scored = _score(ctx, back) if back else []
            if back_scored:
                ref_sharp = float(np.percentile([s.sharpness for s in back_scored], 80))
                ref_haze = float(np.median([s.haze for s in back_scored]))
                good = [s for s in back_scored if _acceptable(s, ref_sharp, ref_haze)]
                if good:
                    scored = back_scored
                    warning = (f"no clear view after the camera cut at {scene.start_ms} ms; showing the last "
                               "clear view before it, continuity not verified")
    if good:
        best = max(good, key=lambda s: s.ref.pts_ms)  # the latest clear view before the anchor
    else:
        best = max(scored, key=lambda s: s.sharpness - 2 * max(0.0, s.haze - med_haze))
        warning = "; ".join(x for x in (warning, "no clear view found; best available frame") if x)
    between = [g for g in gaps_between(index, best.ref.pts_ms, anchor_ms)
               if g.gap_kind in {"cut", "steam", "occlusion", "blur", "camera_motion", "unavailable"}]
    if between and warning is None:
        kinds = sorted({g.gap_kind for g in between})
        warning = (f"{', '.join(kinds)} between this view ({best.ref.pts_ms} ms) and the anchor "
                   f"({anchor_ms} ms)")
    return MilestoneFrame(frame_id=best.ref.frame_id, pts_ms=best.ref.pts_ms,
                          label=label or "Just before the anchored action", ref=best.ref.ref,
                          crop=best.ref.crop, gap_warning=warning, evidence_ids=list(evidence_ids or []))

"""Cheap per-frame quality signals → scene segments and gap evidence (section 12.1 step 5).

All functions take BGR uint8 arrays. Signals are proposals for review, never evidence of an action.
- scene cuts: HSV histogram Bhattacharyya distance between consecutive scan frames, adaptive to the
  local level so continuous stirring or panning does not read as a cut
- blur: variance of the Laplacian (relative to the recording's own median, with an absolute floor)
- exposure: mean luma and clipped fractions
- camera motion: global phase-correlation shift between consecutive scan frames
- haze: dark-channel mean, a weak proxy for steam / fogged lens (used by milestone ranking)
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from andaaz.schemas import GapEvidence, SceneSegment

CUT_ABS = 0.45  # Bhattacharyya distance that always counts as a cut
CUT_MIN = 0.28  # minimum distance for an adaptive cut
CUT_RATIO = 4.0  # distance must exceed this multiple of the local median
BLUR_REL = 0.30  # sharpness below this fraction of the recording median
BLUR_ABS = 25.0  # and below this absolute Laplacian variance (at 640 px width)
DARK_MEAN, BRIGHT_MEAN = 35.0, 225.0
CLIP_FRACTION = 0.45
MOTION_FRAC_PER_S = 0.35  # global shift per second as a fraction of frame width
MIN_GAP_MS = 400


@dataclass
class ScanSample:
    pts_ms: int
    hist: np.ndarray
    gray: np.ndarray  # small grayscale, float32


@dataclass
class FrameQuality:
    sharpness: float
    mean_luma: float
    dark_frac: float
    bright_frac: float
    haze: float
    flags: list[str] = field(default_factory=list)


def hsv_hist(img: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0, 1], None, [18, 8], [0, 180, 0, 256])
    v = cv2.calcHist([hsv], [2], None, [16], [0, 256])
    hist = np.concatenate([h.ravel(), v.ravel()]).astype(np.float32)
    return hist / max(float(hist.sum()), 1.0)


def hist_distance(a: np.ndarray, b: np.ndarray) -> float:
    return float(cv2.compareHist(a, b, cv2.HISTCMP_BHATTACHARYYA))


def scan_sample(pts_ms: int, small_bgr: np.ndarray) -> ScanSample:
    gray = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return ScanSample(pts_ms=pts_ms, hist=hsv_hist(small_bgr), gray=gray)


def detect_cuts(samples: list[ScanSample], window: int = 15) -> list[tuple[int, int, float]]:
    """Return (last_ms_before, first_ms_after, distance) for each detected cut."""
    if len(samples) < 2:
        return []
    d = np.array([hist_distance(a.hist, b.hist) for a, b in zip(samples, samples[1:], strict=False)])
    cuts = []
    for i, dist in enumerate(d):
        lo, hi = max(0, i - window), min(len(d), i + window + 1)
        neighbours = np.concatenate([d[lo:i], d[i + 1:hi]])
        local = float(np.median(neighbours)) if neighbours.size else 0.0
        if dist >= CUT_ABS or (dist >= CUT_MIN and dist >= CUT_RATIO * max(local, 0.02)):
            # Suppress a second detection inside the same transition.
            if cuts and samples[i].pts_ms - cuts[-1][1] < 200:
                if dist > cuts[-1][2]:
                    cuts[-1] = (samples[i].pts_ms, samples[i + 1].pts_ms, float(dist))
                continue
            cuts.append((samples[i].pts_ms, samples[i + 1].pts_ms, float(dist)))
    return cuts


def scenes_from_cuts(cuts: list[tuple[int, int, float]], duration_ms: int) -> list[SceneSegment]:
    bounds = [0] + [c[1] for c in cuts if 0 < c[1] < duration_ms] + [duration_ms]
    scenes = []
    for n, (a, b) in enumerate(zip(bounds, bounds[1:], strict=False)):
        if b <= a:
            continue
        scenes.append(SceneSegment(scene_id=f"scene-{n + 1:03d}", start_ms=a, end_ms=b,
                                   boundary_kind="start" if n == 0 else "cut"))
    return scenes


def global_shift(a: np.ndarray, b: np.ndarray) -> float:
    """Magnitude of the global translation between two small grayscale frames (pixels)."""
    win = cv2.createHanningWindow(a.shape[::-1], cv2.CV_32F)
    (dx, dy), _resp = cv2.phaseCorrelate(a, b, win)
    return float(np.hypot(dx, dy))


def motion_track(samples: list[ScanSample], cuts: list[tuple[int, int, float]]) -> list[tuple[int, float]]:
    """(pts_ms, shift as fraction of width per second) between consecutive samples, skipping cuts."""
    cut_after = {c[0] for c in cuts}
    out = []
    for a, b in zip(samples, samples[1:], strict=False):
        if a.pts_ms in cut_after or b.pts_ms <= a.pts_ms:
            continue
        shift = global_shift(a.gray, b.gray) / a.gray.shape[1]
        out.append((b.pts_ms, shift * 1000 / (b.pts_ms - a.pts_ms)))
    return out


def dark_channel_mean(img: np.ndarray, patch: int = 15) -> float:
    small = cv2.resize(img, (320, int(320 * img.shape[0] / img.shape[1]))) if img.shape[1] > 320 else img
    dc = np.min(small, axis=2)
    dc = cv2.erode(dc, np.ones((patch, patch), np.uint8))
    return float(dc.mean())


def frame_quality(img: np.ndarray) -> FrameQuality:
    work = img
    if img.shape[1] != 640:
        work = cv2.resize(img, (640, max(1, int(round(640 * img.shape[0] / img.shape[1])))),
                          interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    mean = float(gray.mean())
    dark = float((gray < 16).mean())
    bright = float((gray > 240).mean())
    q = FrameQuality(sharpness=sharp, mean_luma=mean, dark_frac=dark, bright_frac=bright,
                     haze=dark_channel_mean(work))
    if mean < DARK_MEAN or dark > CLIP_FRACTION:
        q.flags.append("dark")
    if mean > BRIGHT_MEAN or bright > CLIP_FRACTION:
        q.flags.append("bright")
    return q


def mark_blur(qualities: list[FrameQuality]) -> None:
    sharp = [q.sharpness for q in qualities if not ({"dark", "bright"} & set(q.flags))]
    if not sharp:
        return
    med = float(np.median(sharp))
    for q in qualities:
        if q.sharpness < BLUR_REL * med and q.sharpness < BLUR_ABS:
            q.flags.append("blur")


def _runs(times: list[int], flagged: list[bool], frame_ms: int) -> list[tuple[int, int]]:
    runs = []
    start = None
    for t, f in zip(times, flagged, strict=False):
        if f and start is None:
            start = t
        elif not f and start is not None:
            runs.append((start, t))
            start = None
    if start is not None:
        runs.append((start, times[-1] + frame_ms))
    return runs


def quality_gaps(times: list[int], qualities: list[FrameQuality], motion: list[tuple[int, float]],
                 cuts: list[tuple[int, int, float]], frame_ms: int, duration_ms: int,
                 pts_gaps: list[tuple[int, int]] | None = None) -> list[GapEvidence]:
    gaps: list[GapEvidence] = []
    for a, b, dist in cuts:
        if b > a:
            gaps.append(GapEvidence(id=f"G-cut-{b:06d}", start_ms=a, end_ms=b, gap_kind="cut",
                                    note=f"histogram distance {dist:.2f}; continuity not established"))
    for flag, kind in (("blur", "blur"), ("dark", "exposure"), ("bright", "exposure")):
        for a, b in _runs(times, [flag in q.flags for q in qualities], frame_ms):
            b = min(max(b, a + 1), duration_ms)
            if b - a >= MIN_GAP_MS and b > a:
                gaps.append(GapEvidence(id=f"G-{flag}-{a:06d}", start_ms=a, end_ms=b, gap_kind=kind,
                                        note=flag))
    if motion:
        mt = [t for t, _ in motion]
        flags = [v > MOTION_FRAC_PER_S for _, v in motion]
        step = int(np.median(np.diff(mt))) if len(mt) > 1 else frame_ms
        for a, b in _runs(mt, flags, step):
            b = min(b, duration_ms)
            if b - a >= MIN_GAP_MS:
                gaps.append(GapEvidence(id=f"G-motion-{a:06d}", start_ms=a, end_ms=b,
                                        gap_kind="camera_motion", note="large global shift"))
    for a, b in pts_gaps or []:
        gaps.append(GapEvidence(id=f"G-nopts-{a:06d}", start_ms=a, end_ms=b, gap_kind="missing_video",
                                note="no decoded frames in this interval (source timestamps)"))
    gaps.sort(key=lambda g: (g.start_ms, g.id))
    return gaps

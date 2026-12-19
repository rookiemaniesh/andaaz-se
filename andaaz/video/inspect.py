"""Detailed inspection of one ``VisualRequest`` with ordered dense frames (section 13.2).

For each candidate interval: a full-scene reference frame plus time-ordered frames before, during
and after the interval at 5-10 FPS (split into several calls when the window is long). The prompt is
neutral and asks for visible facts first, completed versus possible loads and explicit unknowns.
Code validates every cited frame ID against the frames actually supplied, derives times from PTS and
never reports zero when inspection fails.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from andaaz.model import ImagePart, ModelError, ModelRequest
from andaaz.runtime import RunContext, model_for
from andaaz.schemas import (
    FrameIndex,
    FrameRef,
    FrameSupport,
    Measurement,
    ObservationEvidence,
    SourceManifest,
    Stage,
    Visibility,
    VisualRequest,
)
from andaaz.video.discovery import ACTIONS, TRANSFER_ACTIONS, Batch, frame_label, merge_boundary_events
from andaaz.video.frames import fetch_frames, load_frame_bytes
from andaaz.video.structured import complete_structured
from andaaz.video.timeline import scene_at

PROMPT_VERSION = "inspect.v1"
IMAGE_WIDTH = 768
MIN_FPS, MAX_FPS = 5.0, 10.0
PAD_BEFORE_MS, PAD_AFTER_MS = 1000, 1500
MAX_CALLS_PER_INTERVAL = 4


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore")


class SupportOut(_Out):
    frame_id: str
    claim: str


class InspectObsOut(_Out):
    start_frame: str
    end_frame: str
    action: Literal[ACTIONS]  # type: ignore[valid-type]
    phase: Literal["before", "loading", "travel", "transfer", "after", "demonstration", "stir",
                   "unknown"] = "unknown"
    description: str = Field(description="Visible facts only.")
    material_description: str | None = Field(default=None, description="Appearance, not a guessed name.")
    material_candidates: list[str] = Field(default=[], description="Only if a label is readable.")
    source_vessel: str | None = None
    target_vessel: str | None = None
    tool: str | None = None
    completed_loads: int | None = Field(default=None, ge=0, description="Loads seen fully entering.")
    possible_loads: int | None = Field(default=None, ge=0, description="Loads not confirmed.")
    fill_level: Literal["level", "heaped", "partial", "uncertain"] | None = None
    readout: str | None = Field(default=None, description="Readable marking or scale value, verbatim.")
    state_before: str | None = None
    state_after: str | None = None
    unchanged: str | None = Field(default=None, description="What visibly stayed the same.")
    visibility: Literal["clear", "partial", "occluded", "unknown"] = "unknown"
    alternatives: list[str] = Field(default=[], description="Other explanations that remain possible.")
    unknowns: list[str] = Field(default=[], description="Phases or facts not visible in these frames.")
    support: list[SupportOut] = []


class InspectOut(_Out):
    observations: list[InspectObsOut] = []
    unanswered_questions: list[str] = []


SYSTEM = """You inspect a short, time-ordered burst of frames from a home-cooking recording.
Each image is preceded by its label ("Frame F012500 at 12.500 s"); the first image is a full-scene
reference. Work in this order:
1. Visible facts: which vessels, tools and hands appear, what changes between frames, what stays the same.
2. Possible transfers as sequences: loading, travel, tilt, falling material, emptier tool, changed
   destination, return for a refill. A tool near a vessel alone is not a transfer. Stirring, scraping,
   tapping, lifting to show, tasting and aborted attempts are not new loads.
3. Count completed_loads only for loads you see enter the destination; uncertain ones go to
   possible_loads. Use null when you cannot count.
4. Describe materials by appearance. Do not infer identity from colour. Name only readable labels.
5. State explicit unknowns for phases that are hidden, blurred, off-frame or cut.
Cite only the frame IDs you were given. Return the result with the submit_result tool."""


def _window_times(start_ms: int, end_ms: int, n_calls_max: int = MAX_CALLS_PER_INTERVAL,
                  per_call: int = 9) -> tuple[list[list[float]], float]:
    """Split [start, end) into calls of ``per_call`` frames at >= MIN_FPS when the budget allows."""
    span = max(1, end_ms - start_ms)
    fps = min(MAX_FPS, max(MIN_FPS, per_call * 1000 / span))
    needed = math.ceil(span * fps / 1000)
    calls = math.ceil(needed / per_call)
    if calls > n_calls_max:
        calls = n_calls_max
        fps = calls * per_call * 1000 / span
    step = 1000 / fps
    times = [start_ms + k * step for k in range(int(span / step) + 1) if start_ms + k * step < end_ms]
    windows = [times[i:i + per_call] for i in range(0, len(times), per_call)]
    return windows, fps


def _reference_frame(index: FrameIndex, start_ms: int, scene_id: str | None) -> FrameRef | None:
    cands = [f for f in index.frames if f.duplicate_of is None and f.pts_ms < start_ms
             and (scene_id is None or f.scene_id == scene_id) and "blur" not in f.quality]
    if cands:
        target = start_ms - 2000
        return min(cands, key=lambda f: abs(f.pts_ms - target))
    same = [f for f in index.frames if f.duplicate_of is None and f.scene_id == scene_id]
    return same[0] if same else None


def _user_text(req: VisualRequest, frames: list[FrameRef], ref: FrameRef | None, cut_note: str | None,
               fps: float) -> str:
    lines = []
    if ref is not None:
        lines.append(f"Reference (full scene): {ref.frame_id}.")
    lines.append(f"Burst frames in time order at about {fps:.1f} fps: "
                 + ", ".join(f.frame_id for f in frames) + ".")
    if cut_note:
        lines.append(cut_note)
    lines.append("Questions:")
    lines += [f"- {q}" for q in req.questions]
    lines.append("Report observations first, then list any question you cannot answer from these frames "
                 "in unanswered_questions.")
    return "\n".join(lines)


def _convert(out: InspectOut, req: VisualRequest, frames: list[FrameRef], by_id: dict[str, FrameRef],
             window_id: str, model_id: str, next_ms: int) -> list[ObservationEvidence]:
    obs: list[ObservationEvidence] = []
    burst = sorted(frames, key=lambda f: f.pts_ms)
    for n, o in enumerate(out.observations):
        if o.start_frame not in by_id or o.end_frame not in by_id:
            continue
        support = [FrameSupport(frame_id=s.frame_id, pts_ms=by_id[s.frame_id].pts_ms, claim=s.claim)
                   for s in o.support if s.frame_id in by_id]
        rejected = [s.frame_id for s in o.support if s.frame_id not in by_id]
        if not support:
            continue
        a, b = sorted((by_id[o.start_frame], by_id[o.end_frame]), key=lambda f: f.pts_ms)
        later = [f.pts_ms for f in burst if f.pts_ms > b.pts_ms]
        end = later[0] if later else next_ms
        limitations = [f"unknown: {u}" for u in o.unknowns]
        limitations += [f"alternative: {x}" for x in o.alternatives]
        if rejected:
            limitations.append(f"rejected {len(rejected)} citations of frames not supplied")
        count, possible = o.completed_loads, o.possible_loads
        if count and len({s.frame_id for s in support}) < 2:
            possible, count = (possible or 0) + count, None
            limitations.append("count downgraded: fewer than two supporting frames")
        if count and o.action not in TRANSFER_ACTIONS:
            limitations.append(f"count reported for non-transfer action {o.action}")
        state = " | ".join(x for x in (
            o.description, o.state_before and f"before: {o.state_before}",
            o.state_after and f"after: {o.state_after}", o.unchanged and f"unchanged: {o.unchanged}") if x)
        scene = a.scene_id or "scene-000"
        ns = f"{scene}/{req.request_id}"
        measurement = None
        if count is not None or possible is not None or o.fill_level or o.readout:
            measurement = Measurement(method="visible_load_count", fill_level=o.fill_level, readout=o.readout)
        obs.append(ObservationEvidence(
            id=f"VI-{req.request_id}-{window_id}-{n}", start_ms=a.pts_ms, end_ms=max(end, a.pts_ms + 1),
            origin="inspection", request_ids=[req.request_id], source_ref=f"inspect/{window_id}",
            scene_id=a.scene_id, action_hint=o.action, phase=o.phase,
            source_track=f"{ns}/{o.source_vessel}" if o.source_vessel else None,
            target_track=f"{ns}/{o.target_vessel}" if o.target_vessel else None,
            tool_track=f"{ns}/{o.tool}" if o.tool else None,
            material_description=o.material_description, ingredient_candidates=o.material_candidates,
            count=count, possible_count=possible,
            count_unit="load" if (count is not None or possible is not None) else None,
            measurement=measurement, state_description=state, visibility=Visibility(o.visibility),
            support=support, limitations=limitations, speech_assisted=req.origin == "speech_claim",
            model_id=model_id, prompt_version=PROMPT_VERSION))
    for q in out.unanswered_questions:
        if obs:
            obs[-1].limitations.append(f"unanswered: {q}")
    return obs


def failed_observation(req: VisualRequest, start_ms: int, end_ms: int, reason: str,
                       model_id: str | None) -> ObservationEvidence:
    """Explicit 'not inspected' record: unknown, never zero."""
    return ObservationEvidence(
        id=f"VI-{req.request_id}-failed-{start_ms:06d}", start_ms=start_ms, end_ms=max(end_ms, start_ms + 1),
        origin="inspection", request_ids=[req.request_id], action_hint="unknown",
        visibility=Visibility.unavailable, count=None, possible_count=None,
        limitations=[f"inspection_failed: {reason}"], speech_assisted=req.origin == "speech_claim",
        model_id=model_id, prompt_version=PROMPT_VERSION)


def inspect_interval(ctx: RunContext, request: VisualRequest, index: FrameIndex,
                     manifest: SourceManifest | None = None, *, model_id: str | None = None
                     ) -> list[ObservationEvidence]:
    if manifest is None:
        manifest = ctx.load(Stage.ingest, SourceManifest).payload
    model_id = model_id or model_for("vision")
    results: list[ObservationEvidence] = []
    if not request.candidate_intervals:
        return [failed_observation(request, 0, 1, f"no candidate interval ({request.status})", model_id)]
    per_call = max(2, ctx.budget.max_images_per_request - 1)
    for ci, iv in enumerate(request.candidate_intervals):
        mid = (iv.start_ms + iv.end_ms) // 2
        scene = scene_at(index, mid)
        start = max(0, iv.start_ms - PAD_BEFORE_MS)
        end = min(manifest.duration_ms, iv.end_ms + PAD_AFTER_MS)
        notes = []
        if scene is not None:
            crosses = any(s.start_ms > iv.start_ms and s.start_ms < iv.end_ms for s in index.scenes)
            if not crosses:
                if start < scene.start_ms or end > scene.end_ms:
                    notes.append("context truncated at a camera cut")
                start, end = max(start, scene.start_ms), min(end, scene.end_ms)
        windows, fps = _window_times(start, end, per_call=per_call)
        ref = _reference_frame(index, start, scene.scene_id if scene else None)
        cut_note = None
        if any(s.start_ms > start and s.start_ms < end for s in index.scenes):
            cut_note = "A camera cut occurs inside this burst; do not assume continuity across it."
        all_obs: list[ObservationEvidence] = []
        batches: list[Batch] = []
        if ctx.model is None:
            results.append(failed_observation(request, iv.start_ms, iv.end_ms, "no model client", model_id))
            continue
        for wi, times in enumerate(windows):
            window_id = f"i{ci}w{wi}"
            try:
                frames = [f for f in fetch_frames(ctx, manifest, times_ms=times) if f.duplicate_of is None]
                frames = [f.model_copy(update={"scene_id": (scene_at(index, f.pts_ms).scene_id
                                                            if index.scenes else None)}) for f in frames]
                images = []
                if ref is not None:
                    images.append(ImagePart(data=load_frame_bytes(ctx, ref, max_width=IMAGE_WIDTH),
                                            label=frame_label(ref) + " (reference, full scene)"))
                images += [ImagePart(data=load_frame_bytes(ctx, f, max_width=IMAGE_WIDTH),
                                     label=frame_label(f)) for f in frames]
                req = ModelRequest(stage=Stage.inspection, prompt_version=PROMPT_VERSION, system=SYSTEM,
                                   user_text=_user_text(request, frames, ref, cut_note, fps), images=images,
                                   model_id=model_id, role="vision", max_tokens=4096)
                out, resp = complete_structured(ctx.model, req, InspectOut)
            except (ModelError, OSError, RuntimeError) as exc:
                lo = int(times[0])
                hi = int(times[-1]) + int(1000 / fps)
                all_obs.append(failed_observation(request, lo, hi, str(exc)[:200], model_id))
                continue
            by_id = {f.frame_id: f for f in frames}
            if ref is not None:
                by_id[ref.frame_id] = ref
            next_ms = min(end, int(times[-1] + 1000 / fps))
            converted = _convert(out, request, frames, by_id, window_id, resp.model_id or model_id, next_ms)
            for o in converted:
                o.limitations.extend(n for n in notes if n not in o.limitations)
                if fps < MIN_FPS:
                    o.limitations.append(f"sampled at {fps:.1f} fps (below {MIN_FPS:.0f})")
            all_obs += converted
            batches.append(Batch(batch_id=window_id, frames=frames))
        seen = [o for o in all_obs if o.visibility != Visibility.unavailable]
        merged = merge_boundary_events(seen, batches)
        results += merged + [o for o in all_obs if o.visibility == Visibility.unavailable]
    return results


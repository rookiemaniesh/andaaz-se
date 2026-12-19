"""Independent visual discovery over ordered, labelled frames (section 12.3 visual path).

The model sees only frames (no transcript, no recipe, no expected ingredient). Each batch carries
<= 10 time-ordered frames labelled "Frame F012500 at 12.500 s", consecutive batches share one boundary
frame. Model output is validated in code:
- only supplied frame IDs may be cited; times come from the index, never from the model;
- a completed load needs at least two supporting frames, otherwise it is only a possible load;
- events split across a batch boundary are merged with their counts left for inspection.
Output: ``ObservationEvidence`` (origin="visual_discovery") and ``DisplayedTextEvidence``.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from andaaz.model import ImagePart, ModelError, ModelRequest
from andaaz.runtime import RunContext, model_for
from andaaz.schemas import (
    Artifact,
    Diagnostic,
    DisplayedTextEvidence,
    FrameIndex,
    FrameRef,
    FrameSupport,
    ModelRun,
    ObservationEvidence,
    RecordingInput,
    Severity,
    SourceManifest,
    Stage,
    Visibility,
)
from andaaz.video.frames import load_frame_bytes
from andaaz.video.structured import complete_structured

PROMPT_VERSION = "discovery.v1"
BATCH_SIZE = 10
IMAGE_WIDTH = 640
REVIEW_PREFIX = "review: "

ACTIONS = (
    "add", "pour", "scoop", "sprinkle", "stir", "mix", "grind_or_blend", "peel_or_cut", "scrape",
    "lift_or_show", "press_or_mash", "taste", "cover_or_uncover", "heat_change", "remove_or_serve",
    "hold_or_present", "other", "unclear",
)
TRANSFER_ACTIONS = {"add", "pour", "scoop", "sprinkle"}


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore")


class FrameClaimOut(_Out):
    frame_id: str = Field(description="One of the supplied frame IDs, exactly as labelled.")
    claim: str = Field(description="What is visible in this frame that supports the event.")


class VesselOut(_Out):
    label: str = Field(description="Short local label, e.g. pan-1, bowl-2, jar-1, spoon-1.")
    description: str = Field(description="Visible appearance: material, colour, size relative to others.")


class EventOut(_Out):
    start_frame: str = Field(description="First supplied frame ID where the event is visible.")
    end_frame: str = Field(description="Last supplied frame ID where the event is visible.")
    action: Literal[ACTIONS]  # type: ignore[valid-type]
    description: str = Field(description="Neutral description of what visibly happens.")
    material_description: str | None = Field(
        default=None, description="Appearance of the material involved (e.g. 'orange paste', 'white "
        "granules'). Do not name an ingredient unless a label is readable.")
    material_candidates: list[str] = Field(
        default=[], description="Possible identities only if strongly supported by what is visible.")
    source_vessel: str | None = Field(default=None, description="Vessel label the material leaves, if seen.")
    target_vessel: str | None = Field(default=None, description="Vessel label the material enters, if seen.")
    tool: str | None = Field(default=None, description="Tool or hand used, if seen.")
    completed_loads: int | None = Field(
        default=None, ge=0, description="Loads/pours seen fully entering the target. null if not counted.")
    possible_loads: int | None = Field(
        default=None, ge=0, description="Loads that may have entered but whose completion is not visible.")
    state_description: str | None = Field(
        default=None, description="Visible state of the food (colour, texture, moisture, bubbles...).")
    visibility: Literal["clear", "partial", "occluded", "unknown"] = "unknown"
    editorial_role: Literal["current_action", "preview", "replay", "recap", "outcome_illustration",
                            "ingredient_display", "recipe_card", "unrelated", "unknown"] = "unknown"
    support: list[FrameClaimOut] = Field(default=[], description="Frames that show the event.")
    needs_closer_review: bool = Field(
        default=False, description="True if a denser look would change the interpretation or count.")
    review_reason: str | None = None


class TextOut(_Out):
    frame_ids: list[str]
    text: str = Field(description="Exactly as displayed, in its original script.")
    text_kind: Literal["ingredient_declaration", "package_marking", "subtitle", "end_card", "title",
                       "other"] = "other"
    language: str | None = None
    script: str | None = Field(default=None, description="e.g. Latin, Devanagari")


class DiscoveryOut(_Out):
    vessels: list[VesselOut] = []
    events: list[EventOut] = []
    displayed_text: list[TextOut] = []


SYSTEM = """You annotate home-cooking video frames for an evidence database.
You receive time-ordered frames from one recording. Each frame is preceded by its label, e.g.
"Frame F012500 at 12.500 s". You have no narration and no recipe. Report only what is visible.

Rules:
- Describe materials by appearance ("white granules", "orange paste", "clear liquid"). Name an
  ingredient only in material_candidates, and only if a label is readable or appearance is decisive.
- A transfer needs visible evidence: a loaded tool or tilted vessel over the destination, falling
  material, an emptier tool or changed destination. A spoon near a pan alone is not a transfer.
- Count completed_loads only for loads you see enter the destination. Put uncertain ones in
  possible_loads. Stirring, scraping, lifting to show, or tapping a spoon is not a new load.
- Use local labels (pan-1, bowl-1, jar-1, spoon-1) consistently within this batch.
- Cite only frame IDs from the labels you were given. Never invent frame IDs or times.
- Report on-screen text (captions, titles, package labels) exactly as written in displayed_text.
- If frames show a camera cut, do not assume the same vessel or continuous action across it.
- Mark needs_closer_review when a denser look could change what happened or how many loads.
Return the result with the submit_result tool."""


@dataclass
class Batch:
    batch_id: str
    frames: list[FrameRef]


def make_batches(index: FrameIndex, *, size: int = BATCH_SIZE, overlap: int = 1,
                 start_ms: int | None = None, end_ms: int | None = None) -> list[Batch]:
    frames = [f for f in index.frames if f.duplicate_of is None and f.crop is None
              and (start_ms is None or f.pts_ms >= start_ms) and (end_ms is None or f.pts_ms < end_ms)]
    batches = []
    step = max(1, size - overlap)
    i = 0
    while i < len(frames):
        chunk = frames[i:i + size]
        batches.append(Batch(batch_id=f"b{len(batches):03d}", frames=chunk))
        if i + size >= len(frames):
            break
        i += step
    return batches


def frame_label(f: FrameRef) -> str:
    return f"Frame {f.frame_id} at {f.pts_ms / 1000:.3f} s"


def _user_text(batch: Batch, index: FrameIndex) -> str:
    ids = [f.frame_id for f in batch.frames]
    lines = [f"Frames in this batch, in time order: {', '.join(ids)}."]
    scenes = sorted({f.scene_id for f in batch.frames if f.scene_id})
    for a, b in zip(batch.frames, batch.frames[1:], strict=False):
        if a.scene_id != b.scene_id:
            lines.append(f"A camera cut was detected between {a.frame_id} and {b.frame_id}.")
    flagged = [f"{f.frame_id} ({', '.join(q for q in f.quality if q != 'near_cut')})"
               for f in batch.frames if any(q != "near_cut" for q in f.quality)]
    if flagged:
        lines.append("Frames with quality warnings: " + "; ".join(flagged) + ".")
    if len(scenes) == 1:
        lines.append("All frames are within one continuous shot.")
    lines.append("List the vessels, every visible event (including stirring and showing), and any "
                 "on-screen text. Use empty lists when nothing applies.")
    return "\n".join(lines)


def build_request(ctx: RunContext, batch: Batch, index: FrameIndex, model_id: str | None) -> ModelRequest:
    images = [ImagePart(data=load_frame_bytes(ctx, f, max_width=IMAGE_WIDTH), format="jpeg",
                        label=frame_label(f)) for f in batch.frames]
    return ModelRequest(stage=Stage.discovery, prompt_version=PROMPT_VERSION, system=SYSTEM,
                        user_text=_user_text(batch, index), images=images, model_id=model_id,
                        role="video_discovery", max_tokens=4096, temperature=0.0)


# ---------------------------------------------------------------------------
# Validation → evidence
# ---------------------------------------------------------------------------


def _slug(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.:\-]+", "-", label.strip())[:60] or "unknown"


def _end_ms(index_frames: list[FrameRef], f: FrameRef, duration_ms: int) -> int:
    later = [x.pts_ms for x in index_frames if x.pts_ms > f.pts_ms and x.duplicate_of is None]
    return min(later[0], duration_ms) if later else min(duration_ms, f.pts_ms + 500)


def _normalize_frame_ids(out: DiscoveryOut, by_id: dict[str, FrameRef]) -> None:
    """Repair only unambiguous formatting slips ("108500" or "f108500" for supplied "F108500").
    Anything else stays as cited and is rejected by validation."""

    def fix(fid: str) -> str:
        if fid in by_id:
            return fid
        bare = fid.strip().lstrip("Ff")
        for cand in ("F" + bare, f"F{int(bare):06d}" if bare.isdigit() else None):
            if cand and cand in by_id:
                return cand
        return fid

    for ev in out.events:
        ev.start_frame, ev.end_frame = fix(ev.start_frame), fix(ev.end_frame)
        for s in ev.support:
            s.frame_id = fix(s.frame_id)
    for t in out.displayed_text:
        t.frame_ids = [fix(f) for f in t.frame_ids]


def convert_batch(out: DiscoveryOut, batch: Batch, index: FrameIndex, *, duration_ms: int,
                  model_id: str, prompt_version: str = PROMPT_VERSION
                  ) -> tuple[list[ObservationEvidence], list[DisplayedTextEvidence], list[Diagnostic]]:
    by_id = {f.frame_id: f for f in batch.frames}
    _normalize_frame_ids(out, by_id)
    obs: list[ObservationEvidence] = []
    texts: list[DisplayedTextEvidence] = []
    diags: list[Diagnostic] = []

    def bad(code: str, msg: str, ids: list[str]) -> None:
        diags.append(Diagnostic(code=code, severity=Severity.warning, message=msg, ids=ids,
                                stage=Stage.discovery))

    for n, ev in enumerate(out.events):
        if ev.start_frame not in by_id or ev.end_frame not in by_id:
            bad("invalid_frame_ref", f"{batch.batch_id} event {n}: interval cites a frame not supplied",
                [x for x in (ev.start_frame, ev.end_frame) if x not in by_id][:2])
            continue
        a, b = by_id[ev.start_frame], by_id[ev.end_frame]
        if b.pts_ms < a.pts_ms:
            a, b = b, a
        support = []
        for s in ev.support:
            if s.frame_id not in by_id:
                bad("invalid_frame_ref", f"{batch.batch_id} event {n}: support cites a frame not supplied",
                    [s.frame_id][:1])
                continue
            support.append(FrameSupport(frame_id=s.frame_id, pts_ms=by_id[s.frame_id].pts_ms,
                                        claim=s.claim))
        if not support:
            bad("unsupported_event", f"{batch.batch_id} event {n}: no valid frame support; dropped", [])
            continue
        limitations: list[str] = []
        count, possible = ev.completed_loads, ev.possible_loads
        if count and len({s.frame_id for s in support}) < 2:
            # One frame cannot show a load leaving, entering and the tool returning.
            possible = (possible or 0) + count
            count = None
            limitations.append("count downgraded: fewer than two supporting frames")
        if ev.action not in TRANSFER_ACTIONS and count:
            limitations.append(f"count reported for non-transfer action {ev.action}")
        scene = a.scene_id or "scene-000"
        ns = f"{scene}/{batch.batch_id}"
        if ev.needs_closer_review:
            limitations.append(REVIEW_PREFIX + (ev.review_reason or "denser frames could change the count"))
        if any(f.scene_id != a.scene_id for f in batch.frames if a.pts_ms <= f.pts_ms <= b.pts_ms):
            limitations.append("interval crosses a detected camera cut")
        start, end = a.pts_ms, _end_ms(index.frames, b, duration_ms)
        obs.append(ObservationEvidence(
            id=f"VD-{start:06d}-{batch.batch_id}-{n}", start_ms=start, end_ms=max(end, start + 1),
            origin="visual_discovery", source_ref=f"discovery/{batch.batch_id}", scene_id=a.scene_id,
            action_hint=ev.action,
            source_track=f"{ns}/{_slug(ev.source_vessel)}" if ev.source_vessel else None,
            target_track=f"{ns}/{_slug(ev.target_vessel)}" if ev.target_vessel else None,
            tool_track=f"{ns}/{_slug(ev.tool)}" if ev.tool else None,
            material_description=ev.material_description, ingredient_candidates=ev.material_candidates,
            count=count, possible_count=possible,
            count_unit="load" if (count is not None or possible is not None) else None,
            state_description=(ev.description if not ev.state_description
                               else f"{ev.description} | state: {ev.state_description}"),
            editorial_role=ev.editorial_role, visibility=Visibility(ev.visibility),
            support=support, limitations=limitations, model_id=model_id, prompt_version=prompt_version,
        ))

    for n, t in enumerate(out.displayed_text):
        valid = [fid for fid in t.frame_ids if fid in by_id]
        if len(valid) != len(t.frame_ids):
            bad("invalid_frame_ref", f"{batch.batch_id} text {n}: cites a frame not supplied",
                [fid for fid in t.frame_ids if fid not in by_id][:3])
        if not valid or not t.text.strip():
            continue
        frames = sorted((by_id[f] for f in valid), key=lambda f: f.pts_ms)
        start, end = frames[0].pts_ms, _end_ms(index.frames, frames[-1], duration_ms)
        texts.append(DisplayedTextEvidence(
            id=f"DT-{start:06d}-{batch.batch_id}-{n}", start_ms=start, end_ms=max(end, start + 1),
            text=t.text.strip(), language=t.language, script=t.script,
            frame_ids=[f.frame_id for f in frames], text_kind=t.text_kind, model_id=model_id))
    return obs, texts, diags


def merge_boundary_events(obs: list[ObservationEvidence], batches: list[Batch]) -> list[ObservationEvidence]:
    """Merge same-action events from consecutive batches whose intervals meet at the shared
    boundary frame (one event split by batching). Counts are not added: the shared frame may show
    the same load twice, so merged counts become possible counts awaiting inspection."""
    consecutive = {(a.batch_id, b.batch_id) for a, b in zip(batches, batches[1:], strict=False)}
    obs = sorted(obs, key=lambda o: (o.start_ms, o.id))
    merged: list[ObservationEvidence] = []
    for o in obs:
        o_batch = (o.source_ref or "").rsplit("/", 1)[-1].split("+")[0]
        idx = None
        for i, m in enumerate(merged):
            m_batch = (m.source_ref or "").rsplit("+", 1)[-1].rsplit("/", 1)[-1]
            if (m.action_hint == o.action_hint and m.scene_id == o.scene_id
                    and (m_batch, o_batch) in consecutive and o.start_ms <= m.end_ms):
                idx = i
                break
        if idx is None:
            merged.append(o)
            continue
        m = merged[idx]
        counts = [c for c in (m.count, m.possible_count, o.count, o.possible_count) if c]
        support = {s.frame_id: s for s in m.support + o.support}
        extra = [f"merged with {o.id} across a batch boundary"]
        if counts:
            extra.append(REVIEW_PREFIX + "event split across batches; count needs inspection")
        merged[idx] = m.model_copy(update={
            "end_ms": max(m.end_ms, o.end_ms),
            "support": sorted(support.values(), key=lambda s: s.pts_ms),
            "count": None if counts else m.count,
            "possible_count": sum(counts) if counts else m.possible_count,
            "limitations": list(dict.fromkeys(m.limitations + o.limitations + extra)),
            "source_ref": f"{m.source_ref}+{o_batch}",
        })
    return merged


def merge_texts(texts: list[DisplayedTextEvidence], max_gap_ms: int = 1500) -> list[DisplayedTextEvidence]:
    texts = sorted(texts, key=lambda t: (t.start_ms, t.id))
    out: list[DisplayedTextEvidence] = []
    for t in texts:
        prev = next((p for p in reversed(out) if p.text.casefold() == t.text.casefold()), None)
        if prev is not None and t.start_ms - prev.end_ms <= max_gap_ms:
            i = out.index(prev)
            out[i] = prev.model_copy(update={
                "end_ms": max(prev.end_ms, t.end_ms),
                "frame_ids": sorted(set(prev.frame_ids) | set(t.frame_ids))})
        else:
            out.append(t)
    return out


# ---------------------------------------------------------------------------
# Stage entry point
# ---------------------------------------------------------------------------


def discover_scenes(ctx: RunContext, manifest: SourceManifest, index: FrameIndex, *,
                    model_id: str | None = None, start_ms: int | None = None, end_ms: int | None = None,
                    batch_size: int = BATCH_SIZE, workers: int = 4, save: bool = True,
                    ) -> Artifact[RecordingInput]:
    if ctx.model is None:
        raise RuntimeError("discover_scenes needs ctx.model (BedrockClient or FixtureClient)")
    model_id = model_id or model_for("video_discovery")
    batch_size = min(batch_size, ctx.budget.max_images_per_request)
    batches = make_batches(index, size=batch_size, start_ms=start_ms, end_ms=end_ms)

    def run(batch: Batch):
        req = build_request(ctx, batch, index, model_id)
        try:
            out, resp = complete_structured(ctx.model, req, DiscoveryOut)
            return batch, out, resp.model_id, None
        except ModelError as exc:
            return batch, None, model_id, str(exc)[:300]

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(run, batches))

    obs: list[ObservationEvidence] = []
    texts: list[DisplayedTextEvidence] = []
    diags: list[Diagnostic] = []
    gaps = []
    for batch, out, mid, err in results:
        if out is None:
            diags.append(Diagnostic(code="discovery_batch_failed", severity=Severity.error,
                                    message=f"{batch.batch_id}: {err}",
                                    ids=[f.frame_id for f in batch.frames][:1], stage=Stage.discovery))
            continue
        o, t, d = convert_batch(out, batch, index, duration_ms=manifest.duration_ms, model_id=mid)
        obs += o
        texts += t
        diags += d
    obs = merge_boundary_events(obs, batches)
    texts = merge_texts(texts)
    inspected = sorted({f.frame_id for b in batches for f in b.frames})
    failed = {b.batch_id for b, out, _, _ in results if out is None}
    diags.append(Diagnostic(
        code="discovery_coverage", severity=Severity.info,
        message=f"{len(batches)} batches ({len(failed)} failed), {len(inspected)} frames sent to {model_id}; "
                f"{len(obs)} observations, {len(texts)} displayed texts", stage=Stage.discovery))
    # Failed batches are explicit unavailable intervals, never silent "nothing happened".
    from andaaz.schemas import GapEvidence

    for b in batches:
        if b.batch_id in failed:
            s, e = b.frames[0].pts_ms, _end_ms(index.frames, b.frames[-1], manifest.duration_ms)
            gaps.append(GapEvidence(id=f"G-uninspected-{s:06d}", start_ms=s, end_ms=max(e, s + 1),
                                    gap_kind="unavailable", note=f"discovery batch {b.batch_id} failed"))
    payload = RecordingInput(recording_id=manifest.recording_id, duration_ms=manifest.duration_ms,
                             media_ref=manifest.working_ref, evidence=[*obs, *texts, *gaps])
    usage = [u for u in ctx.model.usage() if u.stage == Stage.discovery] if ctx.model else []
    art = Artifact[RecordingInput](
        envelope=ctx.envelope(Stage.discovery, inputs=[f"{manifest.recording_id}:{ctx.run_id}:frame_index"],
                              model_id=model_id, prompt_version=PROMPT_VERSION,
                              hashes={"original": manifest.content_sha256}),
        payload=payload, diagnostics=diags + [_usage_diag(u) for u in usage])
    if save:
        ctx.save(art)
    return art


def _usage_diag(u: ModelRun) -> Diagnostic:
    return Diagnostic(code="model_usage", severity=Severity.info, stage=Stage.discovery,
                      message=f"{u.model_id}: {u.calls} calls, {u.retries} retries, in={u.input_tokens} "
                              f"out={u.output_tokens} latency_ms={u.latency_ms} failures={len(u.failures)}")

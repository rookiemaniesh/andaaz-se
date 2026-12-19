"""Post-render visual pass: a step whose object is still unnamed asks the video what goes in.

Runs after render and before the editor. Each vague step ("Add the ingredient (not named).",
"Put everything.", an observation-only appearance label) gets one neutral question over its time
window (cited speech ± 2 s, else its replay clip). An answer that names one of the cook's spoken
ingredients fills the step ("seen"), preferring one not used yet at that point; an appearance-only
answer is written as such; nothing else is ever named. The inspected frame becomes a milestone.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from andaaz.model import ModelError
from andaaz.runtime import RunContext
from andaaz.schemas import (
    CandidateInterval,
    Diagnostic,
    FrameIndex,
    MilestoneFrame,
    ObservationEvidence,
    RecipeOutput,
    RecipeStep,
    RecordingInput,
    Severity,
    SourceIndexEntry,
    SourceManifest,
    Stage,
    Visibility,
    VisualRequest,
)

MAX_REQUESTS = 20
MAX_PARALLEL = 8
PAD_MS = 2000
QUESTION = (
    "What is being added or poured into the pan or jar at this moment? Name it only if a label or a "
    "clearly identifiable food is visible; otherwise describe its appearance."
)
VAGUE = re.compile(
    r"\bthe ingredient \(not named\)|\bthe unnamed material\b|\(unnamed in narration\)|\(not named[^)]*\)"
    r"|\beverything\b|\bthe contents\b|\bcontents of the \w+\b",
    re.I,
)
# the vague object phrase to replace: "the yellow chunks (unnamed in narration)", "the ingredient (not named)"
_OBJECT = re.compile(
    r"\bthe [\w -]*?\((?:not named|unnamed)[^)]*\)|\beverything\b"
    r"|\b(?:the )?contents of the \w+|\bthe contents\b",
    re.I,
)


# "yellow fruit, likely a mango": the appearance is evidence, the guess is not
_GUESS = re.compile(
    r"[,;(]?\s*\b(likely|possibly|probably|maybe|perhaps|appears to be|looks like|which looks|resembl\w*)\b",
    re.I,
)


def _diag(code: str, message: str, ids: list[str] | None = None, sev: Severity = Severity.info) -> Diagnostic:
    return Diagnostic(code=code, severity=sev, message=message, ids=ids or [], stage=Stage.inspection)


def vague_steps(recipe: RecipeOutput) -> list[RecipeStep]:
    return [s for s in recipe.steps if s.status != "prohibited" and VAGUE.search(s.beginner_wording)]


def _window(step: RecipeStep, recording: RecordingInput, duration_ms: int) -> tuple[int, int] | None:
    spans = {e.id: e for e in recording.evidence}
    src = [spans[w.evidence_id] for w in step.original_wording if w.evidence_id in spans]
    if src:
        lo, hi = min(e.start_ms for e in src), max(e.end_ms for e in src)
    elif step.replay:
        lo, hi = min(r.start_ms for r in step.replay), max(r.end_ms for r in step.replay)
    else:
        return None
    return max(0, lo - PAD_MS), min(duration_ms, hi + PAD_MS)


def choose_name(obs: ObservationEvidence, spoken: list[str], used: set[str]) -> str | None:
    """A spoken ingredient the video shows (unused ones first); never a name the cook did not say."""
    cands = [c.strip().lower() for c in obs.ingredient_candidates if c.strip()]
    hits = [n for n in spoken if any(n == c or n in c or c in n for c in cands)]
    hits.sort(key=lambda n: (n in used, -len(n)))
    return hits[0] if hits else None


def fill_step(step: RecipeStep, obs: ObservationEvidence, name: str | None) -> str | None:
    """Rewrite the vague object; returns the new wording (``None`` if nothing usable was seen)."""
    if name:
        what = f"the {name}"
    elif obs.material_description:
        looks = _GUESS.split(obs.material_description.strip())[0].strip(" ,.;").lower()
        if not looks:
            return None
        what = f"the {looks} (not named by the cook)"
    else:
        return None
    new, n = _OBJECT.subn(what, step.beginner_wording, count=1)
    if not n:
        return None
    step.beginner_wording = new
    step.field_evidence.setdefault("object", []).append(obs.id)
    if obs.support:
        f = obs.support[0]
        step.milestones.append(
            MilestoneFrame(frame_id=f.frame_id, pts_ms=f.pts_ms, label=f"Seen: {what}", evidence_ids=[obs.id])
        )
    return new


def resolve_vague_steps(
    ctx: RunContext,
    recording: RecordingInput,
    recipe: RecipeOutput,
    *,
    manifest: SourceManifest | None = None,
    index: FrameIndex | None = None,
) -> list[Diagnostic]:
    """Fills vague steps in place; always ends with one ``pointing.post_render`` diagnostic."""
    steps = vague_steps(recipe)

    def summary(asked: int, named: int, looks: int, unresolved: int, note: str = "") -> Diagnostic:
        return _diag(
            "pointing.post_render",
            f"asked {asked}, named {named}, appearance {looks}, unresolved {unresolved}"
            + (f" ({note})" if note else ""),
        )

    if not steps:
        return [summary(0, 0, 0, 0)]
    if manifest is None or index is None or not index.frames:
        from andaaz.pointing import _load_media

        media = _load_media(ctx)
        if media is None:
            return [summary(0, 0, 0, len(steps), "no video for this run")]
        manifest, index = media
    if getattr(ctx, "offline", False) or ctx.model is None:
        return [summary(0, 0, 0, len(steps), "no model client")]
    from andaaz.video.inspect import inspect_interval

    try:  # fetch the original once before threads share it
        from andaaz.video.ingest import source_path

        source_path(ctx, manifest)
    except Exception as exc:  # noqa: BLE001 - storage failure leaves the steps as they are
        return [summary(0, 0, 0, len(steps), f"original not available: {str(exc)[:120]}")]

    jobs = []
    for s in steps[:MAX_REQUESTS]:
        win = _window(s, recording, manifest.duration_ms)
        if win is None:
            continue
        jobs.append(
            (
                s,
                VisualRequest(
                    recording_id=recording.recording_id,
                    request_id=f"PR-{s.order}",
                    origin="speech_claim",
                    claim_ids=[],
                    candidate_intervals=[
                        CandidateInterval(start_ms=win[0], end_ms=win[1], provider="post_render")
                    ],
                    questions=[QUESTION],
                    requested_evidence=["interaction", "full_scene"],
                    priority="important",
                ),
            )
        )

    def run(job):
        try:
            return inspect_interval(ctx, job[1], index, manifest)
        except (ModelError, OSError, RuntimeError) as exc:
            return exc

    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL, max(1, len(jobs)))) as pool:
        results = list(pool.map(run, jobs))

    spoken = [line.name.lower() for line in recipe.ingredients]
    diags: list[Diagnostic] = []
    named = looks = 0
    for (s, _), res in zip(jobs, results, strict=True):
        if isinstance(res, Exception):
            diags.append(_diag("pointing.inspection_failed", str(res)[:200], [s.id], Severity.warning))
            continue
        seen = [
            o
            for o in res
            if o.visibility != Visibility.unavailable and (o.material_description or o.ingredient_candidates)
        ]
        if not seen:
            continue
        seen.sort(
            key=lambda o: (o.phase not in {"transfer", "loading", "travel"}, not o.ingredient_candidates)
        )
        before = " ".join(x.beginner_wording.lower() for x in recipe.steps if x.order < s.order)
        used = {n for n in spoken if re.search(rf"\b{re.escape(n)}\b", before)}
        o = seen[0]
        name = next((n for n in (choose_name(x, spoken, used) for x in seen) if n), None)
        if name:
            o = next(x for x in seen if choose_name(x, spoken, used) == name)
        old = s.beginner_wording
        if fill_step(s, o, name) is None:
            continue
        named += bool(name)
        looks += not name
        recipe.source_index[o.id] = SourceIndexEntry(
            kind="observation",
            start_ms=o.start_ms,
            end_ms=o.end_ms,
            text=", ".join(o.ingredient_candidates) or o.material_description,
        )
        diags.append(_diag("pointing.step_resolved", f"'{old}' → '{s.beginner_wording}'", [s.id, o.id]))
    diags.append(summary(len(jobs), named, looks, len(steps) - named - looks))
    return diags

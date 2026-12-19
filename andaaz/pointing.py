"""Ask the video what an unresolved pointing word points at.

A claim like "ye daal denge" whose "ye" no earlier claim explains gets one short visual request at
that moment: what is in the cook's hand or being poured. A readable label names it with ``seen``
provenance; otherwise only its appearance is kept ("the yellow paste the cook adds (unnamed)"), and
render falls back to "the ingredient the cook points to (not named)" when nothing is visible.

Runs only when the frame index and manifest of the run are available (the deployed understand
stage and the media CLI); offline text runs skip it.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from andaaz.model import ModelError
from andaaz.referring import argument_refers
from andaaz.runtime import RunContext
from andaaz.schemas import (
    CandidateInterval,
    Claim,
    ClaimKind,
    Diagnostic,
    FrameIndex,
    ObservationEvidence,
    RecordingInput,
    Referent,
    Severity,
    SourceManifest,
    Stage,
    Visibility,
    VisualRequest,
)

MAX_POINTER_REQUESTS = 20
MAX_PARALLEL = 8
PAD_MS = 1500
QUESTION = (
    "The cook says 'this' or 'that' here without naming it. What ingredient or material is in the "
    "cook's hand, spoon or container, or being poured or added, at this moment? Describe its "
    "appearance (colour, texture, form). Name it only if a package label is readable."
)


def _pointers(claims: list[Claim]) -> list[tuple[Claim, int]]:
    out = []
    for c in claims:
        if c.kind in {ClaimKind.prohibition, ClaimKind.summary, ClaimKind.outcome}:
            continue
        for i, a in enumerate(c.arguments):
            # the same test render uses for "the ingredient the cook points to (not named)"
            if (
                a.role in {"ingredient", "portion"}
                and argument_refers(a)
                and (a.referent is None or a.referent.basis == "unresolved")
            ):
                if a.referent is None:
                    a.referring = True
                    a.referent = Referent(basis="unresolved")
                out.append((c, i))
    return out


def _load_media(ctx: RunContext) -> tuple[SourceManifest, FrameIndex] | None:
    if getattr(ctx, "offline", False) or getattr(ctx, "model", None) is None:
        return None
    try:
        manifest = ctx.load(Stage.ingest, SourceManifest).payload
        index = ctx.load(Stage.frame_index, FrameIndex).payload
    except Exception:  # no media for this run (text-only input)
        return None
    return (manifest, index) if index.frames else None


def _summary(
    asked: int, answered: int, named: int, looks: int, unresolved: int, note: str = ""
) -> Diagnostic:
    return Diagnostic(
        code="pointing.summary",
        severity=Severity.info,
        message=(
            f"asked {asked}, answered {answered}, named {named}, appearance-only {looks}, "
            f"unresolved {unresolved}" + (f" ({note})" if note else "")
        ),
        ids=[],
        stage=Stage.inspection,
    )


def inspect_pointers(
    ctx: RunContext,
    recording: RecordingInput,
    claims: list[Claim],
    *,
    manifest: SourceManifest | None = None,
    index: FrameIndex | None = None,
) -> tuple[list[ObservationEvidence], list[Diagnostic]]:
    """Inspect the moments of unresolved pointing words; fills ``referent`` in place. Always ends
    with one ``pointing.summary`` diagnostic."""
    pointers = _pointers(claims)
    if not pointers:
        return [], [_summary(0, 0, 0, 0, 0)]
    diags: list[Diagnostic] = []
    if manifest is not None and index is not None and index.frames:
        if getattr(ctx, "offline", False) or getattr(ctx, "model", None) is None:
            return [], [_summary(0, 0, 0, 0, len(pointers), "no model client")]
        media = (manifest, index)
    else:
        media = _load_media(ctx)
    if media is None:
        return [], [_summary(0, 0, 0, 0, len(pointers), "no video for this run")]
    manifest, index = media
    from andaaz.video.inspect import inspect_interval  # heavy imports only when media exists

    try:  # fetch the original once (S3Store downloads to its /tmp cache) before threads share it
        from andaaz.video.ingest import source_path

        source_path(ctx, manifest)
    except Exception as exc:  # noqa: BLE001 - any storage failure leaves the pointers unresolved
        return [], [_summary(0, 0, 0, 0, len(pointers), f"original not available: {str(exc)[:120]}")]

    spans = {e.id: e for e in recording.evidence}
    jobs: list[tuple[Claim, int, VisualRequest]] = []
    for c, i in pointers[:MAX_POINTER_REQUESTS]:
        src = [spans[s.evidence_id] for s in c.sources if s.evidence_id in spans]
        if not src:
            continue
        lo = max(0, min(e.start_ms for e in src) - PAD_MS)
        hi = min(manifest.duration_ms, max(e.end_ms for e in src) + PAD_MS)
        req = VisualRequest(
            recording_id=recording.recording_id,
            request_id=f"P-{c.id}-{i}",
            origin="speech_claim",
            claim_ids=[c.id],
            candidate_intervals=[CandidateInterval(start_ms=lo, end_ms=hi, provider="pointing_word")],
            questions=[QUESTION],
            requested_evidence=["interaction", "full_scene"],
            priority="important",
        )
        jobs.append((c, i, req))
    if len(pointers) > MAX_POINTER_REQUESTS:
        diags.append(
            Diagnostic(
                code="pointing.budget_exhausted",
                severity=Severity.info,
                message=f"{len(pointers) - MAX_POINTER_REQUESTS} pointing words not inspected (budget)",
                ids=[c.id for c, _ in pointers[MAX_POINTER_REQUESTS:]],
                stage=Stage.inspection,
            )
        )

    def run(job):
        _, _, req = job
        try:
            return inspect_interval(ctx, req, index, manifest)
        except (ModelError, OSError, RuntimeError) as exc:
            return exc

    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL, max(1, len(jobs)))) as pool:
        results = list(pool.map(run, jobs))

    found: list[ObservationEvidence] = []
    answered = named = looks = 0
    for (c, i, _req), res in zip(jobs, results, strict=True):
        arg = c.arguments[i]
        if isinstance(res, Exception):
            diags.append(
                Diagnostic(
                    code="pointing.inspection_failed",
                    severity=Severity.warning,
                    message=str(res)[:200],
                    ids=[c.id],
                    stage=Stage.inspection,
                )
            )
            continue
        seen = [
            o
            for o in res
            if o.visibility != Visibility.unavailable and (o.material_description or o.ingredient_candidates)
        ]
        if not seen:
            continue
        answered += 1
        # prefer what is moving into the dish over what merely sits in view
        seen.sort(
            key=lambda o: (o.phase not in {"transfer", "loading", "travel"}, not o.ingredient_candidates)
        )
        o = seen[0]
        found.extend(x for x in res if x.visibility != Visibility.unavailable)
        at = arg.referent.at_ms if arg.referent else None
        arg.referent = Referent(basis="visual", observation_id=o.id, at_ms=at)
        if o.ingredient_candidates:
            arg.normalized = o.ingredient_candidates[0]  # a readable label: named, "seen"
            named += 1
        else:
            looks += 1
        how = (
            f"label '{o.ingredient_candidates[0]}'"
            if o.ingredient_candidates
            else f"appearance '{o.material_description}'"
        )
        diags.append(
            Diagnostic(
                code="pointing.resolved_visually",
                severity=Severity.info,
                message=f"'{arg.text}' resolved from the video by {how}",
                ids=[c.id, o.id],
                stage=Stage.inspection,
            )
        )
    diags.append(_summary(len(jobs), answered, named, looks, len(pointers) - answered))
    return found, diags

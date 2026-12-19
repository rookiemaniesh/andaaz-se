"""Alignment stage runner: retrieval -> verification -> review -> occurrence proposals."""

from __future__ import annotations

import hashlib

from andaaz.alignment.baselines import Prediction
from andaaz.alignment.occurrences import propose_occurrences
from andaaz.alignment.retrieval import RetrievalConfig
from andaaz.alignment.review import Inspector, ModelReviewer
from andaaz.alignment.verify import Verification, VerifyConfig, verify
from andaaz.schemas import AlignmentResult, Artifact, Claim, ContextSnapshot, RecordingInput, Stage


def align(
    ctx,
    recording: RecordingInput,
    claims: list[Claim],
    context: ContextSnapshot | None = None,
    *,
    retrieval_config: RetrievalConfig | None = None,
    config: VerifyConfig | None = None,
    inspector: Inspector | None = None,
    reviewer: ModelReviewer | None = None,
) -> tuple[AlignmentResult, Verification]:
    v = verify(
        ctx,
        recording,
        claims,
        context=context,
        retrieval_config=retrieval_config,
        config=config,
        inspector=inspector,
        reviewer=reviewer,
    )
    occ = propose_occurrences(v.retrieval.index.recording, claims, v.associations, v.retrieval.index)
    result = AlignmentResult(
        recording_id=recording.recording_id,
        context_snapshot_id=v.context_snapshot_id,
        candidates=v.retrieval.candidates,
        traces=v.retrieval.traces,
        associations=v.associations,
        field_decisions=v.field_decisions,
        coverage=v.coverage,
        justifications=v.justifications,
        assumptions=v.assumptions,
        uncertainties=v.uncertainties,
        intentions=v.intentions,
        occurrences=occ,
        review_requests=v.review_requests,
        diagnostics=v.diagnostics,
    )
    return result, v


def run_alignment(
    ctx, recording: RecordingInput, claims: list[Claim], context: ContextSnapshot | None = None, **kw
) -> Artifact[AlignmentResult]:
    """Stage entry point: persist ``Artifact[AlignmentResult]`` under ``runs/<run>/verification.json``."""
    result, _ = align(ctx, recording, claims, context, **kw)
    digest = hashlib.sha256(recording.model_dump_json().encode()).hexdigest()
    art = Artifact[AlignmentResult](
        envelope=ctx.envelope(
            Stage.verification, inputs=[f"{recording.recording_id}:claims"], hashes={"recording": digest}
        ),
        payload=result,
        diagnostics=result.diagnostics,
    )
    if getattr(ctx, "store", None) is not None:
        ctx.save(art)
    return art


def pipeline_prediction(v: Verification) -> Prediction:
    """Claim -> single supported specific observation (occurrence or pointing), else None."""
    out: Prediction = {}
    for q in v.retrieval.queries:
        if q.question not in {"occurrence", "pointing"}:
            continue
        link = v.supported_link(q.claim_ids[0], q.question)
        out[q.claim_ids[0]] = link[0] if link and len(link) == 1 else None
    return out

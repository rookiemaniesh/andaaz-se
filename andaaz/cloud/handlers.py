"""AWS Lambda entrypoints, one per pipeline stage, all served from one container image.

Step Functions passes the same small state to every task::

    {"recording_id": "rec-…", "run_id": "run-…", "source_key": "rec-…/media/original.mp4"}

Each handler builds a ``RunContext`` over the data bucket (``DATA_BUCKET``) with a live
``BedrockClient``, resolves the stage function through ``andaaz.cloud.registry``, persists the
stage artifact under ``<recording>/runs/<run>/<stage>.json``, updates ``RunStatus`` (DynamoDB +
``status.json``) and returns a few IDs and counts. Payloads never travel through the state machine.

Error contract with the state machine (infra/andaaz_infra/pipeline.py):
- ``RetryableStageError``: throttling / transient model or AWS errors. Retried with backoff.
- ``StageUnavailable``: a stage module is not in this build. Not retried; the run fails clearly.
- anything else: not retried; the ``Catch`` branch calls ``mark_failed``.

Logs carry IDs, counts and error types only, never transcript text or footage.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from andaaz.cloud.registry import StageUnavailable, resolve
from andaaz.cloud.status import PROGRESS, StatusWriter
from andaaz.model import ModelError
from andaaz.runtime import Budget, RunContext, S3Store
from andaaz.schemas import (
    ActionGraph,
    Artifact,
    Association,
    CandidateAssociation,
    ClaimSet,
    Diagnostic,
    FrameIndex,
    LedgerResult,
    ModelRun,
    ObservationEvidence,
    RecipeOutput,
    RecordingInput,
    Severity,
    SourceManifest,
    Stage,
    VisualRequest,
)

__all__ = [
    "RetryableStageError", "StageUnavailable", "ingest", "transcribe", "frame_index", "discovery",
    "extraction", "requests", "inspection", "verification", "resolution", "finalize", "mark_failed",
]

log = logging.getLogger("andaaz.cloud")
log.setLevel(os.environ.get("ANDAAZ_LOG_LEVEL", "INFO"))

_ID = re.compile(r"^[A-Za-z0-9_.:\-]{1,200}$")
_THROTTLE_CODES = {
    "ThrottlingException", "Throttling", "TooManyRequestsException", "LimitExceededException",
    "ServiceUnavailableException", "ServiceUnavailable", "InternalServerException",
    "InternalFailureException", "RequestLimitExceeded", "SlowDown", "ProvisionedThroughputExceededException",
}
_PRIORITY = {"recipe_critical": 0, "important": 1, "coverage": 2, "cosmetic": 3}
METRIC_NAMESPACE = os.environ.get("ANDAAZ_METRIC_NAMESPACE", "AndaazSe")


class RetryableStageError(RuntimeError):
    """Transient failure; the state machine retries the task (matched by this class name)."""


# --------------------------------------------------------------------------- context


def _store() -> S3Store:
    bucket = os.environ.get("DATA_BUCKET")
    if not bucket:
        raise RuntimeError("DATA_BUCKET is not set")
    return S3Store(bucket)


def _model_client():
    from andaaz.bedrock import BedrockClient

    return BedrockClient(region=os.environ.get("BEDROCK_REGION") or os.environ.get("AWS_REGION", "us-east-1"))


def _budget() -> Budget:
    budget = Budget()
    if v := os.environ.get("ANDAAZ_MAX_INSPECTION_REQUESTS"):
        budget.max_inspection_requests = int(v)
    return budget


def _ids(event: dict[str, Any]) -> tuple[str, str]:
    rid, run = event.get("recording_id"), event.get("run_id")
    if not (isinstance(rid, str) and _ID.match(rid) and isinstance(run, str) and _ID.match(run)):
        raise ValueError("event needs valid recording_id and run_id")
    return rid, run


def _context(event: dict[str, Any], *, uses_model: bool) -> RunContext:
    rid, run = _ids(event)
    return RunContext(recording_id=rid, run_id=run, store=_store(),
                      model=_model_client() if uses_model else None, budget=_budget())


def _clear_cache() -> None:
    """Warm containers keep /tmp; drop the previous invocation's downloads first."""
    shutil.rmtree(os.environ.get("ANDAAZ_CACHE", "/tmp/andaaz-cache"), ignore_errors=True)


# --------------------------------------------------------------------------- artifact helpers


def _save_as(ctx: RunContext, artifact: Artifact, name: str) -> str:
    """Persist an artifact under ``runs/<run>/<name>.json`` (for per-item or derived artifacts)."""
    key = ctx.run_key(f"{name}.json")
    ctx.store.put_bytes(key, artifact.model_dump_json(indent=1).encode(), "application/json")
    return key


def _load_as(ctx: RunContext, name: str, payload_type: Any) -> Artifact:
    raw = json.loads(ctx.store.get_bytes(ctx.run_key(f"{name}.json")))
    return Artifact[payload_type].model_validate(raw, context={"trusted_artifact": True})


def _wrap(ctx: RunContext, stage: Stage, payload: Any, *, inputs: list[str] | None = None,
          diagnostics: list[Diagnostic] | None = None, artifact_suffix: str | None = None) -> Artifact:
    env = ctx.envelope(stage, inputs=inputs)
    if artifact_suffix:
        env = env.model_copy(update={"artifact_id": f"{env.artifact_id}:{artifact_suffix}"})
    return Artifact[Any](envelope=env, payload=payload, diagnostics=diagnostics or [])


def _artifact_id(ctx: RunContext, stage: Stage) -> str:
    return f"{ctx.recording_id}:{ctx.run_id}:{stage}"


# --------------------------------------------------------------------------- observability


def _emit_usage(ctx: RunContext, stage: str, usage_name: str | None = None) -> None:
    """Persist model usage next to the artifacts and publish it as CloudWatch EMF metrics."""
    if ctx.model is None:
        return
    runs: list[ModelRun] = ctx.model.usage()
    if not runs:
        return
    ctx.store.put_bytes(ctx.run_key("usage", f"{usage_name or stage}.json"),
                        json.dumps([r.model_dump(mode="json") for r in runs]).encode(), "application/json")
    for r in runs:
        print(json.dumps({
            "_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{
                "Namespace": METRIC_NAMESPACE, "Dimensions": [["Stage", "ModelId"], ["ModelId"]],
                "Metrics": [{"Name": "ModelCalls", "Unit": "Count"},
                            {"Name": "ModelRetries", "Unit": "Count"},
                            {"Name": "ModelFailures", "Unit": "Count"},
                            {"Name": "InputTokens", "Unit": "Count"},
                            {"Name": "OutputTokens", "Unit": "Count"},
                            {"Name": "ModelLatency", "Unit": "Milliseconds"}]}]},
            "Stage": stage, "ModelId": r.model_id, "ModelCalls": r.calls, "ModelRetries": r.retries,
            "ModelFailures": len(r.failures), "InputTokens": r.input_tokens or 0,
            "OutputTokens": r.output_tokens or 0, "ModelLatency": r.latency_ms or 0,
            "recording_id": ctx.recording_id, "run_id": ctx.run_id,
        }))


def _client_error_code(exc: BaseException) -> str | None:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return response.get("Error", {}).get("Code")
    return None


def _run(stage: Stage, event: dict[str, Any], body: Callable[[RunContext], dict[str, Any]], *,
         uses_model: bool, update_status: bool = True) -> dict[str, Any]:
    _clear_cache()
    ctx = _context(event, uses_model=uses_model)
    status = StatusWriter(ctx.store)
    if update_status:
        status.update(ctx.recording_id, ctx.run_id, status="running", stage=stage,
                      progress=PROGRESS.get(stage))
    started = time.monotonic()
    fields = {"stage": str(stage), "recording_id": ctx.recording_id, "run_id": ctx.run_id}
    log.info("stage.start", extra=fields)
    try:
        result = body(ctx)
    except Exception as exc:
        code = _client_error_code(exc)
        retryable = (isinstance(exc, ModelError) and exc.retryable) or code in _THROTTLE_CODES
        log.warning("stage.error", extra={**fields, "error_type": type(exc).__name__, "aws_code": code,
                                          "retryable": retryable})
        if retryable:
            raise RetryableStageError(f"{stage}: {code or 'model call throttled or unavailable'}") from exc
        # Record which stage broke so mark_failed can report it (parallel branches included).
        try:
            status.update(ctx.recording_id, ctx.run_id, status="running", stage=stage,
                          message=f"{stage} failed: {type(exc).__name__}")
        except Exception:
            log.exception("stage.status_update_failed", extra=fields)
        raise
    finally:
        try:
            _emit_usage(ctx, str(stage), event.get("_usage_name"))
        except Exception:
            log.exception("stage.usage_not_recorded", extra=fields)
    log.info("stage.done", extra={**fields, "duration_ms": int((time.monotonic() - started) * 1000)})
    return {"recording_id": ctx.recording_id, "run_id": ctx.run_id, "stage": str(stage), **result}


# --------------------------------------------------------------------------- stages


def ingest(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Original upload → SourceManifest (+ working copy and audio written by the stage)."""

    def body(ctx: RunContext) -> dict[str, Any]:
        source_key = event.get("source_key")
        if not isinstance(source_key, str) or not source_key.startswith(f"{ctx.recording_id}/media/original"):
            raise ValueError("source_key must point at this recording's media/original.<ext>")
        local: Path = ctx.store.local_path(source_key)
        art = resolve("ingest_recording")(ctx, local)
        key = ctx.save(art)
        manifest: SourceManifest = art.payload
        try:
            StatusWriter(ctx.store).set_recording_fields(
                ctx.recording_id, duration_ms=manifest.duration_ms,
                working_ref=manifest.working_ref or "", has_audio=manifest.has_audio)
        except Exception as exc:  # recording row is optional (e.g. a manual run); never fail ingest
            log.warning("ingest.recording_row_not_updated", extra={"error_type": type(exc).__name__})
        return {"artifact": key, "duration_ms": manifest.duration_ms, "has_audio": manifest.has_audio}

    return _run(Stage.ingest, event, body, uses_model=False)


def _manifest(ctx: RunContext) -> SourceManifest:
    return ctx.load(Stage.ingest, SourceManifest).payload


def transcribe(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Amazon Transcribe (hi-IN + en-IN) → RecordingInput with speech evidence only."""

    def body(ctx: RunContext) -> dict[str, Any]:
        art = resolve("transcribe")(ctx, _manifest(ctx))
        key = ctx.save(art)
        return {"artifact": key, "speech_spans": len(art.payload.evidence)}

    # Parallel branch: the frame branch owns the visible stage so the two don't flip-flop.
    return _run(Stage.transcribe, event, body, uses_model=False, update_status=False)


def frame_index(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """PTS-accurate frame index, scenes, cuts and quality gaps."""

    def body(ctx: RunContext) -> dict[str, Any]:
        rate = float(os.environ.get("ANDAAZ_INDEX_FPS", "2.0"))
        art = resolve("index_recording")(ctx, _manifest(ctx), rate_fps=rate)
        key = ctx.save(art)
        idx: FrameIndex = art.payload
        return {"artifact": key, "frames": len(idx.frames), "scenes": len(idx.scenes)}

    return _run(Stage.frame_index, event, body, uses_model=False)


def discovery(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Independent visual pass → RecordingInput with observations only."""

    def body(ctx: RunContext) -> dict[str, Any]:
        index = ctx.load(Stage.frame_index, FrameIndex).payload
        art = resolve("discover_scenes")(ctx, _manifest(ctx), index)
        key = ctx.save(art)
        return {"artifact": key, "observations": len(art.payload.evidence)}

    return _run(Stage.discovery, event, body, uses_model=True)


def extraction(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Pass 1 over speech evidence → ClaimSet (+ VisualQuestions)."""

    def body(ctx: RunContext) -> dict[str, Any]:
        speech = ctx.load(Stage.transcribe, RecordingInput).payload
        art = resolve("extract_claims")(ctx, speech)
        key = ctx.save(art)
        claims: ClaimSet = art.payload
        return {"artifact": key, "claims": len(claims.claims), "questions": len(claims.questions)}

    return _run(Stage.extraction, event, body, uses_model=True)


def _observations(recording: RecordingInput) -> list[ObservationEvidence]:
    return [e for e in recording.evidence if isinstance(e, ObservationEvidence)]


def requests(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Merge speech questions and discovery candidates → VisualRequest[]; returns IDs for the Map."""

    def body(ctx: RunContext) -> dict[str, Any]:
        claims = ctx.load(Stage.extraction, ClaimSet).payload
        found = _observations(ctx.load(Stage.discovery, RecordingInput).payload)
        index = ctx.load(Stage.frame_index, FrameIndex).payload
        built: list[VisualRequest] = list(resolve("build_requests")(ctx, claims, found, index))
        ordered = sorted(built, key=lambda r: _PRIORITY.get(r.priority, 9))  # stable within a priority
        limit = ctx.budget.max_inspection_requests
        selected = ordered[:limit]
        skipped = [r.model_copy(update={"status": "budget_exhausted"}) for r in ordered[limit:]]
        diags = [Diagnostic(code="inspection_budget_exhausted", severity=Severity.warning,
                            message=f"{len(skipped)} visual requests over the budget of {limit}",
                            ids=[r.request_id for r in skipped], stage=Stage.requests)] if skipped else []
        art = _wrap(ctx, Stage.requests, selected + skipped, diagnostics=diags,
                    inputs=[_artifact_id(ctx, Stage.extraction), _artifact_id(ctx, Stage.discovery)])
        key = ctx.save(art)
        return {"artifact": key, "request_ids": [r.request_id for r in selected],
                "skipped": len(skipped)}

    return _run(Stage.requests, event, body, uses_model=False)


def _inspection_name(request_id: str) -> str:
    return f"inspection/{request_id.replace('/', '_')}"


def inspection(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """One VisualRequest (a Map item) → ObservationEvidence[] at runs/<run>/inspection/<id>.json."""
    request_id = event.get("request_id")
    if not isinstance(request_id, str) or not _ID.match(request_id.replace("/", "_")):
        raise ValueError("event needs a valid request_id")

    def body(ctx: RunContext) -> dict[str, Any]:
        reqs = ctx.load(Stage.requests, list[VisualRequest]).payload
        req = next((r for r in reqs if r.request_id == request_id), None)
        if req is None:
            raise ValueError(f"request {request_id} not found in requests artifact")
        index = ctx.load(Stage.frame_index, FrameIndex).payload
        observations: list[ObservationEvidence] = list(resolve("inspect_interval")(ctx, req, index))
        art = _wrap(ctx, Stage.inspection, observations, artifact_suffix=request_id,
                    inputs=[_artifact_id(ctx, Stage.requests)])
        key = _save_as(ctx, art, _inspection_name(request_id))
        return {"artifact": key, "request_id": request_id, "observations": len(observations)}

    usage_event = {**event, "_usage_name": _inspection_name(request_id)}
    return _run(Stage.inspection, usage_event, body, uses_model=True)


def _merged_recording(ctx: RunContext) -> tuple[RecordingInput, list[Diagnostic], int]:
    """Speech + discovery + inspection evidence in one RecordingInput (first ID wins)."""
    speech = ctx.load(Stage.transcribe, RecordingInput).payload
    found = ctx.load(Stage.discovery, RecordingInput).payload
    reqs = ctx.load(Stage.requests, list[VisualRequest]).payload
    evidence = list(speech.evidence) + list(found.evidence)
    missing: list[str] = []
    for req in reqs:
        if req.status == "budget_exhausted":
            continue
        key = ctx.run_key(f"{_inspection_name(req.request_id)}.json")
        if not ctx.store.exists(key):
            missing.append(req.request_id)
            continue
        evidence.extend(_load_as(ctx, _inspection_name(req.request_id), list[ObservationEvidence]).payload)
    seen: set[str] = set()
    unique = []
    for ev in evidence:
        if ev.id in seen:
            continue
        seen.add(ev.id)
        unique.append(ev)
    diags = [Diagnostic(code="inspection_missing", severity=Severity.warning,
                        message=f"{len(missing)} visual requests have no inspection result",
                        ids=missing, stage=Stage.inspection)] if missing else []
    merged = speech.model_copy(update={"evidence": unique,
                                       "duration_ms": speech.duration_ms or found.duration_ms})
    return merged, diags, len(evidence) - len(unique)


def verification(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Merge evidence, retrieve candidate associations and verify them."""

    def body(ctx: RunContext) -> dict[str, Any]:
        recording, diags, duplicates = _merged_recording(ctx)
        _save_as(ctx, _wrap(ctx, Stage.verification, recording, diagnostics=diags,
                            artifact_suffix="recording"), "recording")
        claims = ctx.load(Stage.extraction, ClaimSet).payload
        candidates: list[CandidateAssociation] = list(resolve("retrieve_candidates")(recording, claims))
        ctx.save(_wrap(ctx, Stage.retrieval, candidates, inputs=[_artifact_id(ctx, Stage.extraction)]))
        associations: list[Association] = list(
            resolve("verify_associations")(ctx, recording, claims, candidates))
        key = ctx.save(_wrap(ctx, Stage.verification, associations, diagnostics=diags,
                             inputs=[_artifact_id(ctx, Stage.retrieval)]))
        return {"artifact": key, "evidence": len(recording.evidence), "duplicate_ids": duplicates,
                "candidates": len(candidates), "associations": len(associations),
                "missing_inspections": len(diags[0].ids) if diags else 0}

    return _run(Stage.verification, event, body, uses_model=True)


def _recording(ctx: RunContext) -> RecordingInput:
    return _load_as(ctx, "recording", RecordingInput).payload


def resolution(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Pass 2 → ActionGraph."""

    def body(ctx: RunContext) -> dict[str, Any]:
        recording = _recording(ctx)
        claims = ctx.load(Stage.extraction, ClaimSet).payload
        associations = ctx.load(Stage.verification, list[Association]).payload
        art = resolve("resolve_graph")(ctx, recording, claims, associations)
        key = ctx.save(art)
        graph: ActionGraph = art.payload
        return {"artifact": key, "actions": len(graph.actions), "entities": len(graph.entities)}

    return _run(Stage.resolution, event, body, uses_model=True)


def _collect_usage(ctx: RunContext, current: list[ModelRun]) -> list[ModelRun]:
    """Model usage of every stage of this run (saved by ``_emit_usage``) plus ``current``."""
    names = [str(s) for s in (Stage.discovery, Stage.extraction, Stage.verification, Stage.resolution)]
    try:
        reqs = ctx.load(Stage.requests, list[VisualRequest]).payload
        names += [_inspection_name(r.request_id) for r in reqs if r.status != "budget_exhausted"]
    except Exception:  # usage is informational; a missing artifact must not fail finalize
        pass
    runs: list[ModelRun] = []
    for name in names:
        key = ctx.run_key("usage", f"{name}.json")
        if ctx.store.exists(key):
            runs += [ModelRun.model_validate(raw) for raw in json.loads(ctx.store.get_bytes(key))]
    merged: dict[tuple[str, str], ModelRun] = {}
    for run in [*runs, *(r.model_copy() for r in current)]:
        k = (str(run.stage), run.model_id)
        if k not in merged:
            merged[k] = run
            continue
        m = merged[k]
        m.calls += run.calls
        m.retries += run.retries
        m.input_tokens = (m.input_tokens or 0) + (run.input_tokens or 0)
        m.output_tokens = (m.output_tokens or 0) + (run.output_tokens or 0)
        m.latency_ms = (m.latency_ms or 0) + (run.latency_ms or 0)
        m.failures = [*m.failures, *run.failures]
    return list(merged.values())


def finalize(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Replay the ledger, validate, render → runs/<run>/recipe.json; status succeeded/partial."""

    def body(ctx: RunContext) -> dict[str, Any]:
        recording = _recording(ctx)
        claims = ctx.load(Stage.extraction, ClaimSet).payload
        associations = ctx.load(Stage.verification, list[Association]).payload
        graph = ctx.load(Stage.resolution, ActionGraph).payload
        res_id = _artifact_id(ctx, Stage.resolution)

        ledger: LedgerResult = resolve("replay_ledger")(graph)
        ctx.save(_wrap(ctx, Stage.replay, ledger, inputs=[res_id]))
        StatusWriter(ctx.store).update(ctx.recording_id, ctx.run_id, status="running",
                                       stage=Stage.render, progress=PROGRESS[Stage.render])
        diagnostics: list[Diagnostic] = list(resolve("validate_graph")(recording, claims, graph))
        ctx.save(_wrap(ctx, Stage.validation, diagnostics, inputs=[res_id]))

        art = resolve("render_recipe")(ctx, recording, claims, graph, ledger, associations)
        ctx.save(art)
        recipe: RecipeOutput = art.payload
        if not recipe.model_runs:
            current = ctx.model.usage() if ctx.model is not None else []
            recipe = recipe.model_copy(update={"model_runs": _collect_usage(ctx, current)})
        verify_art = _load_as(ctx, str(Stage.verification), list[Association])
        missing = any(d.code == "inspection_missing" for d in verify_art.diagnostics)
        partial = recipe.partial or missing
        if partial and not recipe.partial:
            recipe = recipe.model_copy(update={"partial": True})
        recipe_key = ctx.run_key("recipe.json")
        ctx.store.put_bytes(recipe_key, recipe.model_dump_json().encode(), "application/json")
        errors = sum(1 for d in diagnostics if d.severity == Severity.error)
        StatusWriter(ctx.store).update(
            ctx.recording_id, ctx.run_id, status="partial" if partial else "succeeded",
            stage=Stage.render, progress=1.0,
            message=f"{errors} validation errors" if errors else None)
        return {"artifact": recipe_key, "steps": len(recipe.steps), "ingredients": len(recipe.ingredients),
                "open_issues": len(recipe.open_issues), "validation_errors": errors, "partial": partial}

    return _run(Stage.replay, {**event, "_usage_name": str(Stage.render)}, body, uses_model=True)


# --------------------------------------------------------------------------- failure


def _error_summary(error: Any) -> tuple[str, str]:
    """(error type, short message) from a Step Functions Catch payload ``{"Error", "Cause"}``."""
    if not isinstance(error, dict):
        return "UnknownError", ""
    err_type = str(error.get("Error") or "UnknownError")
    cause = error.get("Cause") or ""
    message = ""
    if isinstance(cause, str):
        try:
            parsed = json.loads(cause)
            if isinstance(parsed, dict):
                err_type = str(parsed.get("errorType") or err_type)
                message = str(parsed.get("errorMessage") or "")
        except json.JSONDecodeError:
            message = cause
    # Keep it short: model validation messages can echo input text.
    return err_type[:100], message.splitlines()[0][:200] if message else ""


def mark_failed(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Catch target: record ``failed`` with the error type, keep the stage that was running."""
    rid, run = _ids(event)
    err_type, message = _error_summary(event.get("error"))
    store = _store()
    writer = StatusWriter(store)
    stage = None
    if writer.runs_table:
        item = writer.ddb.Table(writer.runs_table).get_item(
            Key={"recording_id": rid, "run_id": run}).get("Item") or {}
        stage = item.get("stage")
    text = f"{err_type}: {message}" if message else err_type
    writer.update(rid, run, status="failed", stage=stage, message=text[:300])
    log.error("run.failed", extra={"recording_id": rid, "run_id": run, "error_type": err_type,
                                   "stage": stage})
    return {"recording_id": rid, "run_id": run, "status": "failed", "error_type": err_type}

"""AWS Lambda entrypoints, one per pipeline stage, all served from one container image.

    ingest → (transcribe ∥ frame_index → discovery) → understand → finalize

``understand`` merges the evidence (``andaaz.media_pipeline.merge_recording``) and runs
``andaaz.pipeline.run_text_pipeline`` (extraction, alignment, resolution, replay, validation, render),
which writes ``runs/<run>/recipe.json``. ``finalize`` only records the terminal status.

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
    FrameIndex,
    ModelRun,
    RecipeOutput,
    RecordingInput,
    Severity,
    SourceManifest,
    Stage,
)

__all__ = [
    "RetryableStageError", "StageUnavailable", "ingest", "transcribe", "frame_index", "discovery",
    "understand", "finalize", "mark_failed",
]

log = logging.getLogger("andaaz.cloud")
log.setLevel(os.environ.get("ANDAAZ_LOG_LEVEL", "INFO"))

_ID = re.compile(r"^[A-Za-z0-9_.:\-]{1,200}$")
_THROTTLE_CODES = {
    "ThrottlingException", "Throttling", "TooManyRequestsException", "LimitExceededException",
    "ServiceUnavailableException", "ServiceUnavailable", "InternalServerException",
    "InternalFailureException", "RequestLimitExceeded", "SlowDown", "ProvisionedThroughputExceededException",
}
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
    """Original upload → SourceManifest, working copy and audio (written by the stage)."""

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
        from andaaz.speech.transcribe import TranscribeConfig

        cfg = TranscribeConfig(bucket=os.environ["DATA_BUCKET"],
                               prefix=os.environ.get("ANDAAZ_TRANSCRIBE_PREFIX", "tmp/transcribe"),
                               timeout_seconds=float(os.environ.get("ANDAAZ_TRANSCRIBE_TIMEOUT", "780")))
        art = resolve("transcribe")(ctx, _manifest(ctx), cfg=cfg)
        return {"artifact": ctx.save(art), "speech_spans": len(art.payload.evidence)}

    # Parallel branch: the frame branch owns the visible stage so progress does not flip-flop.
    return _run(Stage.transcribe, event, body, uses_model=False, update_status=False)


def frame_index(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """PTS-accurate frame index, scenes, cuts and quality gaps (frames stored under media/frames/)."""

    def body(ctx: RunContext) -> dict[str, Any]:
        rate = float(os.environ.get("ANDAAZ_INDEX_FPS", "2.0"))
        art = resolve("index_recording")(ctx, _manifest(ctx), rate_fps=rate)
        idx: FrameIndex = art.payload
        return {"artifact": ctx.save(art), "frames": len(idx.frames), "scenes": len(idx.scenes)}

    return _run(Stage.frame_index, event, body, uses_model=False)


def discovery(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Independent visual pass (never sees the transcript) → RecordingInput with observations."""

    def body(ctx: RunContext) -> dict[str, Any]:
        index = ctx.load(Stage.frame_index, FrameIndex).payload
        art = resolve("discover_scenes")(ctx, _manifest(ctx), index)
        return {"artifact": ctx.run_key(f"{Stage.discovery}.json"), "observations": len(art.payload.evidence)}

    return _run(Stage.discovery, event, body, uses_model=True)


def _title(recording_id: str) -> str | None:
    table = os.environ.get("RECORDINGS_TABLE")
    if not table:
        return None
    try:
        item = StatusWriter().ddb.Table(table).get_item(Key={"recording_id": recording_id}).get("Item")
    except Exception:
        return None
    return (item or {}).get("title")


def understand(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Merge evidence, then extraction → alignment → resolution → replay → validation → render."""

    def body(ctx: RunContext) -> dict[str, Any]:
        manifest = _manifest(ctx)
        speech = ctx.load(Stage.transcribe, RecordingInput).payload
        index = ctx.load(Stage.frame_index, FrameIndex).payload
        found = ctx.load(Stage.discovery, RecordingInput).payload
        recording: RecordingInput = resolve("merge_recording")(manifest, speech, index, found,
                                                               title=_title(ctx.recording_id))
        ctx.store.put_bytes(ctx.run_key("recording.json"), recording.model_dump_json(indent=1).encode(),
                            "application/json")
        StatusWriter(ctx.store).update(ctx.recording_id, ctx.run_id, status="running",
                                       stage=Stage.extraction, progress=PROGRESS[Stage.extraction])
        result = resolve("run_text_pipeline")(ctx, recording, align=True,
                                              manifest=manifest, frame_index=index)
        recipe: RecipeOutput = result.recipe.payload
        return {"artifact": result.keys.get("recipe", ctx.run_key("recipe.json")),
                "evidence": len(recording.evidence), "claims": len(result.claims.payload.claims),
                "steps": len(recipe.steps), "validation_errors": sum(
                    1 for d in result.validation if d.severity == Severity.error)}

    return _run(Stage.extraction, event, body, uses_model=True)


def finalize(event: dict[str, Any], _context_obj: Any = None) -> dict[str, Any]:
    """Check runs/<run>/recipe.json and record ``succeeded`` or ``partial``."""
    _clear_cache()
    ctx = _context(event, uses_model=False)
    key = ctx.run_key("recipe.json")
    recipe = RecipeOutput.model_validate(json.loads(ctx.store.get_bytes(key)),
                                         context={"trusted_artifact": True})
    errors = sum(1 for d in recipe.diagnostics if d.severity == Severity.error)
    partial = recipe.partial or errors > 0
    StatusWriter(ctx.store).update(
        ctx.recording_id, ctx.run_id, status="partial" if partial else "succeeded", stage=Stage.render,
        progress=1.0, message=f"{errors} validation errors" if errors else None)
    log.info("run.done", extra={"recording_id": ctx.recording_id, "run_id": ctx.run_id, "partial": partial})
    return {"recording_id": ctx.recording_id, "run_id": ctx.run_id, "artifact": key,
            "steps": len(recipe.steps), "open_issues": len(recipe.open_issues), "partial": partial}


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

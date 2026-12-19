from __future__ import annotations

import json
import sys
import types

import _fake_stages
import boto3
import pytest
from conftest import BUCKET, RECORDINGS, RUNS

from andaaz.cloud import handlers, registry
from andaaz.model import ModelError
from andaaz.schemas import ModelRun, RecipeOutput, Stage

RID, RUN = "rec-abc", "run-1"
EVENT = {"recording_id": RID, "run_id": RUN, "source_key": f"{RID}/media/original.mp4"}


class FakeModel:
    def __init__(self):
        self.runs: list[ModelRun] = []

    def usage(self):
        return self.runs


@pytest.fixture
def stages(monkeypatch):
    for name in _fake_stages.ALL:
        monkeypatch.setenv(f"ANDAAZ_IMPL_{name.upper()}", f"_fake_stages:{name}")
    models: list[FakeModel] = []

    def factory():
        m = FakeModel()
        m.runs.append(ModelRun(stage=Stage.extraction, model_id="m", calls=1, input_tokens=10,
                               output_tokens=5, latency_ms=7))
        models.append(m)
        return m

    monkeypatch.setattr(handlers, "_model_client", factory)
    return models


def _get(key: str) -> dict:
    return json.loads(boto3.client("s3").get_object(Bucket=BUCKET, Key=key)["Body"].read())


def _run_item() -> dict:
    return boto3.resource("dynamodb").Table(RUNS).get_item(Key={"recording_id": RID, "run_id": RUN})["Item"]


def _upload_and_register():
    boto3.client("s3").put_object(Bucket=BUCKET, Key=EVENT["source_key"], Body=b"fake video")
    boto3.resource("dynamodb").Table(RECORDINGS).put_item(Item={
        "recording_id": RID, "owner_sub": "u1", "created_at": "2026-12-18T00:00:00+00:00",
        "latest_run_id": RUN, "status": "queued", "title": "Gajar halwa"})


def _run_media():
    return {name: getattr(handlers, name)(dict(EVENT))
            for name in ("ingest", "transcribe", "frame_index", "discovery")}


def test_full_pipeline_with_fake_stages(aws, stages):
    _upload_and_register()
    out = _run_media()
    assert out["ingest"]["duration_ms"] == 60_000
    assert out["discovery"]["observations"] == 1
    und = handlers.understand(dict(EVENT))
    assert und["evidence"] == 2  # speech + discovery observation, merged by the real merge_recording
    # pointing inspection needs the video: the handler passes the run's manifest and frame index
    assert _fake_stages.WIRED["manifest"].duration_ms == 60_000
    assert _fake_stages.WIRED["frame_index"] is not None
    fin = handlers.finalize(dict(EVENT))
    assert fin["partial"] is False

    recipe = RecipeOutput.model_validate(_get(f"{RID}/runs/{RUN}/recipe.json"))
    assert recipe.title == "Gajar halwa"  # title from the recordings table
    assert _get(f"{RID}/runs/{RUN}/recording.json")["recording_id"] == RID
    item = _run_item()
    assert item["status"] == "succeeded" and float(item["progress"]) == 1.0
    assert _get(f"{RID}/runs/{RUN}/status.json")["status"] == "succeeded"
    rec = boto3.resource("dynamodb").Table(RECORDINGS).get_item(Key={"recording_id": RID})["Item"]
    assert rec["status"] == "succeeded" and int(rec["duration_ms"]) == 60_000
    usage = boto3.client("s3").list_objects_v2(Bucket=BUCKET, Prefix=f"{RID}/runs/{RUN}/usage/")
    assert usage["KeyCount"] == 2  # discovery + understand
    for res in [*out.values(), und, fin]:
        assert len(json.dumps(res)) < 1024


def test_finalize_marks_partial_on_validation_errors(aws, stages):
    _upload_and_register()
    recipe = RecipeOutput(recording_id=RID, partial=True)
    boto3.client("s3").put_object(Bucket=BUCKET, Key=f"{RID}/runs/{RUN}/recipe.json",
                                  Body=recipe.model_dump_json().encode())
    assert handlers.finalize(dict(EVENT))["partial"] is True
    assert _run_item()["status"] == "partial"


def test_missing_stage_module_fails_clearly(aws, monkeypatch):
    monkeypatch.setenv("ANDAAZ_IMPL_INGEST_RECORDING", "andaaz.video.not_merged:ingest_recording")
    boto3.client("s3").put_object(Bucket=BUCKET, Key=EVENT["source_key"], Body=b"fake video")
    with pytest.raises(registry.StageUnavailable, match="andaaz.video.not_merged:ingest_recording"):
        handlers.ingest(dict(EVENT))
    item = _run_item()
    assert item["stage"] == "ingest" and "StageUnavailable" in item["message"]


def test_retryable_model_error_is_retryable(aws, stages, monkeypatch):
    _upload_and_register()
    for name in ("ingest", "transcribe", "frame_index"):
        getattr(handlers, name)(dict(EVENT))

    def throttled(ctx, manifest, index):
        raise ModelError("throttled", retryable=True)

    mod = types.ModuleType("_throttled")
    mod.discover_scenes = throttled
    monkeypatch.setitem(sys.modules, "_throttled", mod)
    monkeypatch.setenv("ANDAAZ_IMPL_DISCOVER_SCENES", "_throttled:discover_scenes")
    with pytest.raises(handlers.RetryableStageError):
        handlers.discovery(dict(EVENT))


def test_rejects_bad_ids_and_foreign_source(aws, stages):
    with pytest.raises(ValueError):
        handlers.ingest({"recording_id": "../x", "run_id": RUN})
    with pytest.raises(ValueError, match="source_key"):
        handlers.ingest({**EVENT, "source_key": "rec-other/media/original.mp4"})


def test_mark_failed_records_error_type_and_stage(aws, stages):
    _upload_and_register()
    handlers.ingest(dict(EVENT))
    cause = json.dumps({"errorType": "ValueError", "errorMessage": "bad frame\nsecond line",
                        "stackTrace": ["..."]})
    out = handlers.mark_failed({**EVENT, "error": {"Error": "ValueError", "Cause": cause}})
    assert out["status"] == "failed"
    item = _run_item()
    assert item["status"] == "failed" and item["stage"] == "ingest"
    assert item["message"] == "ValueError: bad frame"
    assert _get(f"{RID}/runs/{RUN}/status.json")["status"] == "failed"


def test_registry_surfaces_broken_dependency(monkeypatch, tmp_path):
    pkg = tmp_path / "brokenstage"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("import not_a_real_dependency_xyz\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("ANDAAZ_IMPL_TRANSCRIBE", "brokenstage:transcribe")
    with pytest.raises(ModuleNotFoundError, match="not_a_real_dependency_xyz"):
        registry.resolve("transcribe")


def test_registry_resolves_every_real_stage_function(monkeypatch):
    for name in registry.STAGE_FUNCTIONS:
        monkeypatch.delenv(f"ANDAAZ_IMPL_{name.upper()}", raising=False)
    report = registry.report()
    assert set(report) == set(registry.STAGE_FUNCTIONS)
    missing = {k: v for k, v in report.items() if v.startswith("MISSING")}
    assert not missing

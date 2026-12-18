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
        "latest_run_id": RUN, "status": "queued"})


def _run_until_inspection():
    out = {}
    for name in ("ingest", "transcribe", "frame_index", "discovery", "extraction", "requests"):
        out[name] = getattr(handlers, name)(dict(EVENT))
    return out


def test_full_pipeline_with_fake_stages(aws, stages):
    _upload_and_register()
    out = _run_until_inspection()
    assert out["ingest"]["duration_ms"] == 60_000
    # requests are ordered by priority for the Map
    assert out["requests"]["request_ids"] == ["vr2", "vr3", "vr1"]
    for rid in out["requests"]["request_ids"]:
        res = handlers.inspection({**EVENT, "request_id": rid})
        assert res["observations"] == 1
    ver = handlers.verification(dict(EVENT))
    assert ver["evidence"] == 2 + 3 and ver["missing_inspections"] == 0
    handlers.resolution(dict(EVENT))
    fin = handlers.finalize(dict(EVENT))
    assert fin["partial"] is False

    recipe = RecipeOutput.model_validate(_get(f"{RID}/runs/{RUN}/recipe.json"))
    assert recipe.title == "Halwa"
    # usage of discovery, extraction, 3 inspections, verification, resolution, finalize (merged)
    assert recipe.model_runs and recipe.model_runs[0].calls == 8
    item = _run_item()
    assert item["status"] == "succeeded" and float(item["progress"]) == 1.0
    assert _get(f"{RID}/runs/{RUN}/status.json")["status"] == "succeeded"
    rec = boto3.resource("dynamodb").Table(RECORDINGS).get_item(Key={"recording_id": RID})["Item"]
    assert rec["status"] == "succeeded" and int(rec["duration_ms"]) == 60_000
    # every handler result is small
    for res in [*out.values(), ver, fin]:
        assert len(json.dumps(res)) < 1024


def test_budget_limits_map_items(aws, stages, monkeypatch):
    monkeypatch.setenv("ANDAAZ_MAX_INSPECTION_REQUESTS", "2")
    _upload_and_register()
    out = _run_until_inspection()
    assert out["requests"]["request_ids"] == ["vr2", "vr3"] and out["requests"]["skipped"] == 1
    art = _get(f"{RID}/runs/{RUN}/requests.json")
    assert [r["status"] for r in art["payload"]] == ["pending", "pending", "budget_exhausted"]


def test_missing_inspection_makes_partial_recipe(aws, stages):
    _upload_and_register()
    out = _run_until_inspection()
    handlers.inspection({**EVENT, "request_id": out["requests"]["request_ids"][0]})
    ver = handlers.verification(dict(EVENT))
    assert ver["missing_inspections"] == 2
    handlers.resolution(dict(EVENT))
    assert handlers.finalize(dict(EVENT))["partial"] is True
    assert _run_item()["status"] == "partial"


def test_missing_stage_module_fails_clearly(aws, monkeypatch):
    monkeypatch.delenv("ANDAAZ_IMPL_INGEST_RECORDING", raising=False)
    boto3.client("s3").put_object(Bucket=BUCKET, Key=EVENT["source_key"], Body=b"fake video")
    with pytest.raises(registry.StageUnavailable, match="andaaz.video.ingest:ingest_recording"):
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


def test_registry_report_lists_every_function():
    report = registry.report()
    assert set(report) == set(registry.STAGE_FUNCTIONS)

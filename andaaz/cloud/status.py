"""Run status bookkeeping shared by the stage handlers and the HTTP API.

The source of truth is the DynamoDB runs table (``RUNS_TABLE``: pk ``recording_id``, sk ``run_id``).
Every update is mirrored to ``<recording>/runs/<run>/status.json`` so a run can be inspected from
S3 alone, and the recordings table (``RECORDINGS_TABLE``) carries the latest run's status for the
recording list.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any

from andaaz.runtime import ArtifactStore
from andaaz.schemas import RunStatus, Stage

# Rough share of wall-clock time spent before each stage starts (for the progress bar only).
PROGRESS: dict[str, float] = {
    Stage.ingest: 0.02,
    Stage.transcribe: 0.10,
    Stage.frame_index: 0.10,
    Stage.discovery: 0.25,
    Stage.extraction: 0.40,
    Stage.requests: 0.50,
    Stage.inspection: 0.55,
    Stage.verification: 0.75,
    Stage.resolution: 0.85,
    Stage.replay: 0.92,
    Stage.render: 0.96,
}


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _dynamodb():
    import boto3

    return boto3.resource("dynamodb")


def status_from_item(item: dict[str, Any]) -> RunStatus:
    progress = item.get("progress")
    return RunStatus(
        recording_id=item["recording_id"], run_id=item["run_id"], status=item["status"],
        stage=item.get("stage") or None, message=item.get("message") or None,
        started_at=item.get("started_at"), updated_at=item.get("updated_at"),
        progress=float(progress) if progress is not None else None,
    )


class StatusWriter:
    def __init__(self, store: ArtifactStore | None = None, *, runs_table: str | None = None,
                 recordings_table: str | None = None, dynamodb=None):
        self.store = store
        self.runs_table = runs_table if runs_table is not None else os.environ.get("RUNS_TABLE")
        self.recordings_table = (recordings_table if recordings_table is not None
                                 else os.environ.get("RECORDINGS_TABLE"))
        self._ddb = dynamodb

    @property
    def ddb(self):
        if self._ddb is None:
            self._ddb = _dynamodb()
        return self._ddb

    def update(self, recording_id: str, run_id: str, *, status: str, stage: str | None = None,
               message: str | None = None, progress: float | None = None) -> RunStatus:
        from decimal import Decimal

        ts = now_iso()
        current = RunStatus(recording_id=recording_id, run_id=run_id, status=status,  # type: ignore[arg-type]
                            stage=Stage(stage) if stage else None, message=message,
                            started_at=ts, updated_at=ts, progress=progress)
        if self.runs_table:
            names = {"#s": "status", "#u": "updated_at", "#st": "started_at"}
            values: dict[str, Any] = {":s": status, ":u": ts}
            sets = ["#s = :s", "#u = :u", "#st = if_not_exists(#st, :u)"]
            removes: list[str] = []
            for attr, val in (("stage", stage), ("message", message)):
                names[f"#{attr}"] = attr
                if val is None:
                    removes.append(f"#{attr}")
                else:
                    values[f":{attr}"] = str(val)
                    sets.append(f"#{attr} = :{attr}")
            if progress is not None:
                names["#p"] = "progress"
                values[":p"] = Decimal(str(round(progress, 3)))
                sets.append("#p = :p")
            expr = "SET " + ", ".join(sets) + (" REMOVE " + ", ".join(removes) if removes else "")
            out = self.ddb.Table(self.runs_table).update_item(
                Key={"recording_id": recording_id, "run_id": run_id}, UpdateExpression=expr,
                ExpressionAttributeNames=names, ExpressionAttributeValues=values, ReturnValues="ALL_NEW",
            )
            current = status_from_item(out["Attributes"])
            self._mirror_to_recording(recording_id, run_id, status, ts)
        if self.store is not None:
            key = f"{recording_id}/runs/{run_id}/status.json"
            self.store.put_bytes(key, current.model_dump_json().encode(), "application/json")
        return current

    def _mirror_to_recording(self, recording_id: str, run_id: str, status: str, ts: str) -> None:
        if not self.recordings_table:
            return
        from botocore.exceptions import ClientError

        try:
            self.ddb.Table(self.recordings_table).update_item(
                Key={"recording_id": recording_id},
                UpdateExpression="SET #s = :s, updated_at = :u",
                ConditionExpression="latest_run_id = :r",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": status, ":u": ts, ":r": run_id},
            )
        except ClientError as exc:  # an older run finishing must not overwrite the latest status
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    def set_recording_fields(self, recording_id: str, **fields: Any) -> None:
        if not self.recordings_table or not fields:
            return
        names = {f"#{k}": k for k in fields}
        values = {f":{k}": v for k, v in fields.items()}
        self.ddb.Table(self.recordings_table).update_item(
            Key={"recording_id": recording_id},
            UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in fields),
            ConditionExpression="attribute_exists(recording_id)",
            ExpressionAttributeNames=names, ExpressionAttributeValues=values,
        )


def read_status_json(store: ArtifactStore, recording_id: str, run_id: str) -> RunStatus | None:
    key = f"{recording_id}/runs/{run_id}/status.json"
    if not store.exists(key):
        return None
    return RunStatus.model_validate(json.loads(store.get_bytes(key)))

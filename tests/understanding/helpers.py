"""Offline helpers for understanding-stage tests: a canned model client and fixture loaders."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from andaaz.model import ModelError, ModelRequest, ModelResponse, extract_json
from andaaz.runtime import LocalStore, RunContext
from andaaz.schemas import Association, RecordingInput

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class CannedClient:
    """Returns queued responses per stage and records the requests it saw.

    Responses go through the same ``extract_json`` + ``model_validate`` path as ``FixtureClient``.
    A queued ``ModelError`` instance is raised instead of answering.
    """

    parallel_safe = False  # answers come from an ordered queue

    def __init__(self, responses: dict[str, list[Any]] | None = None, model_id: str = "canned"):
        self.queues: dict[str, deque] = defaultdict(deque)
        for stage, items in (responses or {}).items():
            self.queues[stage].extend(items)
        self.requests: list[ModelRequest] = []
        self.model_id = model_id

    def add(self, stage: str, payload: Any) -> None:
        self.queues[stage].append(payload)

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        queue = self.queues[str(request.stage)]
        if not queue:
            raise ModelError(f"no canned response for {request.stage}")
        item = queue.popleft()
        if isinstance(item, Exception):
            raise item
        text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return ModelResponse(text=text, model_id=self.model_id)

    def complete_json(self, request, schema):
        resp = self.complete(request)
        try:
            return schema.model_validate(extract_json(resp.text)), resp
        except ModelError:
            raise
        except Exception as exc:
            raise ModelError(f"schema validation failed: {exc}", raw_text=resp.text) from exc

    def usage(self):
        return []


def load_json(*parts: str) -> Any:
    return json.loads((FIXTURES.joinpath(*parts)).read_text(encoding="utf-8"))


def load_recording(name: str = "halwa-01") -> RecordingInput:
    return RecordingInput.model_validate(load_json(name, "recording.json"))


def load_associations(name: str = "halwa-01") -> list[Association]:
    return [Association.model_validate(a) for a in load_json(name, "model_outputs", "associations.json")]


def make_ctx(tmp_path: Path, client, recording_id: str = "halwa-01") -> RunContext:
    return RunContext(recording_id=recording_id, run_id="test", store=LocalStore(tmp_path), model=client,
                      offline=True)


def speech_recording(*lines: str, recording_id: str = "t-01", gap_ms: int = 500) -> RecordingInput:
    """Speech-only recording with spans S1..Sn, 2 s each."""
    ev = []
    t = 0
    for i, text in enumerate(lines, 1):
        ev.append({"kind": "speech", "id": f"S{i}", "start_ms": t, "end_ms": t + 2000, "text": text})
        t += 2000 + gap_ms
    return RecordingInput.model_validate({"recording_id": recording_id, "evidence": ev})

"""Model client interface. Every model call in the pipeline goes through ``ModelClient``.

Implementations:
- ``BedrockClient`` (live, Converse API / InvokeModel) - implemented in ``andaaz.bedrock``.
- ``FixtureClient`` - replays recorded responses keyed by a request fingerprint, so the whole
  pipeline runs without AWS credentials.

Models never get authority over the ledger: they return proposals that code validates.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel

from andaaz.schemas import ModelRun, Stage

M = TypeVar("M", bound=BaseModel)


@dataclass(frozen=True)
class ImagePart:
    """An image sent to a model. ``label`` is shown to the model next to the image (frame ID + time)."""

    data: bytes
    format: Literal["jpeg", "png", "webp"] = "jpeg"
    label: str | None = None


@dataclass(frozen=True)
class VideoPart:
    """A video sent to a model, either inline bytes or an S3 URI in the model's region."""

    s3_uri: str | None = None
    data: bytes | None = None
    format: Literal["mp4", "mov", "webm", "mkv"] = "mp4"
    start_ms: int | None = None
    end_ms: int | None = None


@dataclass
class ModelRequest:
    stage: Stage
    prompt_version: str
    system: str
    user_text: str
    images: list[ImagePart] = field(default_factory=list)
    video: VideoPart | None = None
    model_id: str | None = None  # None = role default from config
    role: Literal["reason", "review", "fast", "vision", "video_discovery"] = "reason"
    max_tokens: int = 4096
    temperature: float = 0.0
    extra_body: dict[str, Any] | None = None  # model-specific InvokeModel fields (e.g. Pegasus)

    def fingerprint(self) -> str:
        """Stable cache/fixture key: prompt version, text and media digests."""
        h = hashlib.sha256()
        h.update(json.dumps([self.stage, self.prompt_version, self.role, self.system,
                             self.user_text], ensure_ascii=False).encode())
        if self.model_id:  # explicit model pins get their own key; role-routed keys stay stable
            h.update(f"model:{self.model_id}".encode())
        for img in self.images:
            h.update(hashlib.sha256(img.data).digest())
            h.update((img.label or "").encode())
        if self.video:
            h.update((self.video.s3_uri or "").encode())
            if self.video.data:
                h.update(hashlib.sha256(self.video.data).digest())
            h.update(f"{self.video.start_ms}:{self.video.end_ms}".encode())
        return h.hexdigest()[:32]


@dataclass
class ModelResponse:
    text: str
    model_id: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None
    stop_reason: str | None = None
    raw: dict[str, Any] | None = None


class ModelError(RuntimeError):
    """A model call failed or returned output that does not match the requested schema."""

    def __init__(self, message: str, *, retryable: bool = False, raw_text: str | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.raw_text = raw_text


class ModelClient(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse: ...

    def complete_json(self, request: ModelRequest, schema: type[M]) -> tuple[M, ModelResponse]:
        """Return a validated instance of ``schema``. Raise ``ModelError`` on invalid output."""
        ...

    def usage(self) -> list[ModelRun]: ...


def extract_json(text: str) -> Any:
    """Parse the first JSON object/array in ``text`` (tolerates code fences and preamble).

    JSON numbers stay Python ints/floats so schema validation applies the strict Decimal
    rules (strings in numeric fields are rejected for model output).
    """
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[1] if "\n" in stripped else stripped
        if stripped.rstrip().endswith("```"):
            stripped = stripped.rstrip()[:-3]
    decoder = json.JSONDecoder()
    for i, ch in enumerate(stripped):
        if ch in "{[":
            try:
                obj, _ = decoder.raw_decode(stripped[i:])
                return obj
            except json.JSONDecodeError:
                continue
    raise ModelError("no JSON object found in model output", raw_text=text)


class FixtureClient:
    """Replays recorded responses from ``<dir>/<fingerprint>.json``.

    In ``record`` mode it wraps a live client and writes every response it receives, so a
    live run can be replayed later without credentials.
    """

    def __init__(self, directory: Path, *, live: ModelClient | None = None, record: bool = False):
        self.directory = Path(directory)
        self.live = live
        self.record = record
        self._runs: dict[tuple[str, str], ModelRun] = {}

    def _path(self, request: ModelRequest) -> Path:
        return self.directory / f"{request.stage}-{request.fingerprint()}.json"

    def complete(self, request: ModelRequest) -> ModelResponse:
        path = self._path(request)
        if path.exists():
            data = json.loads(path.read_text())
            resp = ModelResponse(**data)
        elif self.live is not None:
            resp = self.live.complete(request)
            if self.record:
                self.directory.mkdir(parents=True, exist_ok=True)
                payload = {k: v for k, v in resp.__dict__.items() if k != "raw"}
                path.write_text(json.dumps(payload, ensure_ascii=False, indent=1))
        else:
            raise ModelError(f"no recorded response for {path.name}")
        self._track(request, resp)
        return resp

    def complete_json(self, request: ModelRequest, schema: type[M]) -> tuple[M, ModelResponse]:
        resp = self.complete(request)
        try:
            return schema.model_validate(extract_json(resp.text)), resp
        except ModelError:
            raise
        except Exception as exc:  # pydantic.ValidationError and friends
            raise ModelError(f"schema validation failed: {exc}", raw_text=resp.text) from exc

    def _track(self, request: ModelRequest, resp: ModelResponse) -> None:
        key = (str(request.stage), resp.model_id)
        run = self._runs.setdefault(
            key, ModelRun(stage=request.stage, model_id=resp.model_id,
                          prompt_version=request.prompt_version, input_tokens=0, output_tokens=0,
                          latency_ms=0)
        )
        run.calls += 1
        run.input_tokens = (run.input_tokens or 0) + (resp.input_tokens or 0)
        run.output_tokens = (run.output_tokens or 0) + (resp.output_tokens or 0)
        run.latency_ms = (run.latency_ms or 0) + (resp.latency_ms or 0)

    def usage(self) -> list[ModelRun]:
        return list(self._runs.values())

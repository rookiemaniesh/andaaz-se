"""Run context shared by every stage: where artifacts live, which models to use, budgets.

Artifact layout (identical locally and in S3, rooted at ``<root>/<recording_id>/``):

    media/original.<ext>            private original upload (never logged)
    media/working.mp4               H.264 working copy for viewing and model input
    media/audio.wav                 16 kHz mono audio for transcription
    media/frames/<frame_id>.jpg     indexed frames (only those we keep)
    media/clips/<clip_id>.mp4       short demonstration clips
    runs/<run_id>/<stage>.json      Artifact[...] per stage (envelope + payload)
    runs/<run_id>/status.json       RunStatus
    runs/<run_id>/recipe.json       final RecipeOutput (also the API response)
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, TypeVar

from pydantic import BaseModel

from andaaz.model import ModelClient
from andaaz.schemas import Artifact, Envelope, Stage

P = TypeVar("P", bound=BaseModel)

# Model roles -> Bedrock model IDs (us-east-1 cross-region inference profiles).
MODEL_SETS: dict[str, dict[str, str]] = {
    # Preferred: Claude for reasoning and frame inspection (Bedrock Marketplace subscription).
    "claude": {
        "reason": "us.anthropic.claude-opus-4-6-v1",       # Pass 1 / Pass 2 / verification
        "review": "us.anthropic.claude-opus-4-6-v1",       # rare targeted review of conflicts
        "fast": "us.anthropic.claude-haiku-4-5-20251001-v1:0",  # cheap chunks, wording pass
        "vision": "us.anthropic.claude-opus-4-6-v1",       # ordered-frame inspection
        "vision_baseline": "us.amazon.nova-2-lite-v1:0",   # comparison / cheap broad pass
        "video_discovery": "us.amazon.nova-2-lite-v1:0",   # native video discovery
        "video_segments": "us.twelvelabs.pegasus-1-5-v1:0",  # timestamped segmentation candidate
    },
    # Amazon first-party models only (no Marketplace subscription needed).
    "nova": {
        "reason": "us.amazon.nova-2-lite-v1:0",
        "review": "us.amazon.nova-pro-v1:0",
        "fast": "us.amazon.nova-2-lite-v1:0",
        "vision": "us.amazon.nova-2-lite-v1:0",
        "vision_baseline": "us.amazon.nova-pro-v1:0",
        "video_discovery": "us.amazon.nova-2-lite-v1:0",
        "video_segments": "us.amazon.nova-2-lite-v1:0",
    },
}
# ANDAAZ_MODEL_SET selects a set; ANDAAZ_MODEL_<ROLE> overrides a single role.
DEFAULT_MODEL_SET = "nova"
DEFAULT_MODELS = MODEL_SETS[DEFAULT_MODEL_SET]


def model_for(role: str) -> str:
    chosen = MODEL_SETS[os.environ.get("ANDAAZ_MODEL_SET", DEFAULT_MODEL_SET)]
    return os.environ.get(f"ANDAAZ_MODEL_{role.upper()}", chosen[role])


class ArtifactStore(Protocol):
    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> str: ...
    def get_bytes(self, key: str) -> bytes: ...
    def exists(self, key: str) -> bool: ...
    def local_path(self, key: str) -> Path:
        """A local file for ``key`` (downloads to a cache for remote stores)."""
        ...
    def uri(self, key: str) -> str: ...


class LocalStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _p(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents and p != self.root.resolve():
            raise ValueError(f"key escapes store root: {key}")
        return p

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> str:
        p = self._p(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)

    def get_bytes(self, key: str) -> bytes:
        return self._p(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._p(key).exists()

    def local_path(self, key: str) -> Path:
        return self._p(key)

    def uri(self, key: str) -> str:
        return self._p(key).as_uri()


class S3Store:
    def __init__(self, bucket: str, prefix: str = "", cache_dir: Path | None = None, client=None):
        import boto3

        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.s3 = client or boto3.client("s3")
        self.cache = Path(cache_dir or os.environ.get("ANDAAZ_CACHE", "/tmp/andaaz-cache"))

    def _k(self, key: str) -> str:
        return f"{self.prefix}/{key}" if self.prefix else key

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> str:
        extra = {"ContentType": content_type} if content_type else {}
        self.s3.put_object(Bucket=self.bucket, Key=self._k(key), Body=data,
                           ServerSideEncryption="aws:kms" if os.environ.get("ANDAAZ_KMS") else "AES256",
                           **extra)
        return self.uri(key)

    def get_bytes(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=self._k(key))["Body"].read()

    def exists(self, key: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.bucket, Key=self._k(key))
            return True
        except self.s3.exceptions.ClientError:
            return False

    def local_path(self, key: str) -> Path:
        p = self.cache / key
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            self.s3.download_file(self.bucket, self._k(key), str(p))
        return p

    def uri(self, key: str) -> str:
        return f"s3://{self.bucket}/{self._k(key)}"


@dataclass
class Budget:
    max_inspection_requests: int = 30
    max_images_per_request: int = 10
    max_review_rounds_per_issue: int = 1
    discovery_section_ms: int = 60_000


@dataclass
class RunContext:
    recording_id: str
    run_id: str
    store: ArtifactStore
    model: ModelClient | None = None
    budget: Budget = field(default_factory=Budget)
    offline: bool = False  # True = fixture mode, no AWS calls

    def key(self, *parts: str) -> str:
        return "/".join([self.recording_id, *parts])

    def run_key(self, *parts: str) -> str:
        return self.key("runs", self.run_id, *parts)

    def envelope(self, stage: Stage, *, inputs: list[str] | None = None, model_id: str | None = None,
                 prompt_version: str | None = None, hashes: dict[str, str] | None = None) -> Envelope:
        return Envelope(
            recording_id=self.recording_id, run_id=self.run_id, stage=stage,
            artifact_id=f"{self.recording_id}:{self.run_id}:{stage}",
            input_artifact_ids=inputs or [], content_hashes=hashes or {}, model_id=model_id,
            prompt_version=prompt_version, created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )

    def save(self, artifact: Artifact) -> str:
        key = self.run_key(f"{artifact.envelope.stage}.json")
        data = artifact.model_dump_json(indent=1).encode()
        self.store.put_bytes(key, data, "application/json")
        return key

    def load(self, stage: Stage, payload_type: type[P]) -> Artifact[P]:
        raw = json.loads(self.store.get_bytes(self.run_key(f"{stage}.json")))
        return Artifact[payload_type].model_validate(raw, context={"trusted_artifact": True})


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()

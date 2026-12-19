"""Minimal stand-ins for the stage functions, wired in through ANDAAZ_IMPL_* overrides."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from andaaz.schemas import (
    Artifact,
    ClaimSet,
    FrameIndex,
    FrameRef,
    ObservationEvidence,
    RecipeOutput,
    RecordingInput,
    SourceManifest,
    SpeechEvidence,
    Stage,
)


def _art(ctx, stage, payload):
    return Artifact[type(payload)](envelope=ctx.envelope(stage), payload=payload)


def ingest_recording(ctx, source_path: Path):
    assert source_path.read_bytes() == b"fake video"
    ctx.store.put_bytes(ctx.key("media", "working.mp4"), b"working", "video/mp4")
    return _art(ctx, Stage.ingest, SourceManifest(
        recording_id=ctx.recording_id, original_ref=str(source_path), content_sha256="0" * 64,
        duration_ms=60_000, has_audio=True, working_ref=ctx.key("media", "working.mp4")))


def transcribe(ctx, manifest, *, cfg=None, session=None, raw=None):
    assert cfg is not None and cfg.prefix == "tmp/transcribe"
    return _art(ctx, Stage.transcribe, RecordingInput(recording_id=ctx.recording_id, evidence=[
        SpeechEvidence(id="s1", start_ms=0, end_ms=1000, text="itna ghee")]))


def index_recording(ctx, manifest, rate_fps=2.0, scan_fps=15.0, store_images=True):
    return _art(ctx, Stage.frame_index, FrameIndex(recording_id=ctx.recording_id, rate_fps=rate_fps,
                                                   frames=[FrameRef(frame_id="f0001", pts_ms=0)]))


def discover_scenes(ctx, manifest, index, *, model_id=None, save=True):
    assert ctx.model is not None
    art = _art(ctx, Stage.discovery, RecordingInput(recording_id=ctx.recording_id, evidence=[
        ObservationEvidence(id="o1", start_ms=0, end_ms=500, origin="visual_discovery")]))
    ctx.save(art)
    return art


WIRED: dict = {}  # what the understand handler handed the text pipeline


def run_text_pipeline(ctx, recording, associations=None, *, wording_pass=False, align=True, manifest=None,
                      frame_index=None):
    assert align and any(e.kind == "observation" for e in recording.evidence)
    WIRED.update(manifest=manifest, frame_index=frame_index)
    recipe = RecipeOutput(recording_id=ctx.recording_id, title=recording.title or "Halwa")
    ctx.store.put_bytes(ctx.run_key("recipe.json"), recipe.model_dump_json().encode(), "application/json")
    return SimpleNamespace(recipe=_art(ctx, Stage.render, recipe), claims=_art(ctx, Stage.extraction,
                           ClaimSet(claims=[])), validation=[], keys={"recipe": ctx.run_key("recipe.json")})


ALL = ["ingest_recording", "transcribe", "index_recording", "discover_scenes", "run_text_pipeline"]

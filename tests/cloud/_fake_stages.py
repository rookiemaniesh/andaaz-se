"""Minimal stand-ins for the stage functions, wired in through ANDAAZ_IMPL_* overrides."""

from __future__ import annotations

from pathlib import Path

from andaaz.schemas import (
    ActionGraph,
    Artifact,
    ClaimSet,
    FrameIndex,
    FrameRef,
    LedgerResult,
    ObservationEvidence,
    RecipeOutput,
    RecordingInput,
    SourceManifest,
    SpeechEvidence,
    Stage,
    VisualRequest,
)


def _art(ctx, stage, payload):
    return Artifact[type(payload)](envelope=ctx.envelope(stage), payload=payload)


def ingest_recording(ctx, source_path: Path):
    assert source_path.read_bytes() == b"fake video"
    ctx.store.put_bytes(ctx.key("media", "working.mp4"), b"working", "video/mp4")
    return _art(ctx, Stage.ingest, SourceManifest(
        recording_id=ctx.recording_id, original_ref=str(source_path), content_sha256="0" * 64,
        duration_ms=60_000, has_audio=True, working_ref=ctx.key("media", "working.mp4")))


def transcribe(ctx, manifest):
    return _art(ctx, Stage.transcribe, RecordingInput(recording_id=ctx.recording_id, evidence=[
        SpeechEvidence(id="s1", start_ms=0, end_ms=1000, text="itna ghee")]))


def index_recording(ctx, manifest, rate_fps=2.0):
    return _art(ctx, Stage.frame_index, FrameIndex(recording_id=ctx.recording_id, rate_fps=rate_fps,
                                                   frames=[FrameRef(frame_id="f0001", pts_ms=0)]))


def discover_scenes(ctx, manifest, index):
    assert ctx.model is not None
    return _art(ctx, Stage.discovery, RecordingInput(recording_id=ctx.recording_id, evidence=[
        ObservationEvidence(id="o1", start_ms=0, end_ms=500, origin="visual_discovery")]))


def extract_claims(ctx, recording):
    return _art(ctx, Stage.extraction, ClaimSet(claims=[]))


def build_requests(ctx, claims, discovery, index):
    def req(i, priority):
        return VisualRequest(recording_id=ctx.recording_id, request_id=f"vr{i}", origin="visual_discovery",
                             questions=["what is added?"], priority=priority)
    return [req(1, "coverage"), req(2, "recipe_critical"), req(3, "important")]


def inspect_interval(ctx, request, index):
    return [ObservationEvidence(id=f"insp-{request.request_id}", start_ms=0, end_ms=500,
                                origin="inspection", request_ids=[request.request_id])]


def retrieve_candidates(recording, claims, graph_context=None):
    return []


def verify_associations(ctx, recording, claims, candidates):
    return []


def resolve_graph(ctx, recording, claims, associations):
    return _art(ctx, Stage.resolution, ActionGraph(recording_id=ctx.recording_id))


def replay_ledger(graph):
    return LedgerResult(recording_id=graph.recording_id)


def validate_graph(recording, claims, graph):
    return []


def render_recipe(ctx, recording, claims, graph, ledger, associations):
    return _art(ctx, Stage.render, RecipeOutput(recording_id=ctx.recording_id, title="Halwa"))


ALL = ["ingest_recording", "transcribe", "index_recording", "discover_scenes", "extract_claims",
       "build_requests", "inspect_interval", "retrieve_candidates", "verify_associations",
       "resolve_graph", "replay_ledger", "validate_graph", "render_recipe"]

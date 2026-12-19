"""Media pipeline: original video -> merged ``RecordingInput`` for the text pipeline.

    ingest -> ( transcribe  ||  frame index -> visual discovery ) -> merged evidence

Speech and visual discovery run independently (discovery never sees the transcript). The merged
recording carries speech spans, discovery observations, displayed text, and cut/quality/missing-audio
gaps, so later stages can tell "not visible" from "did not happen".
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from andaaz.runtime import RunContext
from andaaz.schemas import Artifact, FrameIndex, RecordingInput, SourceManifest
from andaaz.speech.transcribe import TranscribeConfig, transcribe
from andaaz.video.discovery import discover_scenes
from andaaz.video.ingest import ingest_recording
from andaaz.video.timeline import index_recording


@dataclass
class MediaResult:
    manifest: Artifact[SourceManifest]
    speech: Artifact[RecordingInput]
    index: Artifact[FrameIndex]
    discovery: Artifact[RecordingInput]
    recording: RecordingInput


def merge_recording(manifest: SourceManifest, speech: RecordingInput, index: FrameIndex,
                    discovery: RecordingInput, title: str | None = None) -> RecordingInput:
    evidence: list[Any] = []
    seen: set[str] = set()
    for e in [*speech.evidence, *discovery.evidence, *index.gaps]:
        if e.id in seen:
            continue
        seen.add(e.id)
        evidence.append(e)
    evidence.sort(key=lambda e: (e.start_ms, e.kind != "speech", e.id))
    return RecordingInput(recording_id=manifest.recording_id, title=title, language_hint=speech.language_hint,
                          duration_ms=manifest.duration_ms, media_ref=manifest.working_ref, evidence=evidence)


def run_media_pipeline(ctx: RunContext, source_path: Path, *, transcribe_cfg: TranscribeConfig | None = None,
                       session=None, raw_transcript: dict | None = None, rate_fps: float = 2.0,
                       discovery_model: str | None = None, title: str | None = None) -> MediaResult:
    manifest = ingest_recording(ctx, Path(source_path))
    m = manifest.payload

    def speech_branch() -> Artifact[RecordingInput]:
        return transcribe(ctx, m, cfg=transcribe_cfg, session=session, raw=raw_transcript)

    def visual_branch() -> tuple[Artifact[FrameIndex], Artifact[RecordingInput]]:
        index = index_recording(ctx, m, rate_fps=rate_fps)
        return index, discover_scenes(ctx, m, index.payload, model_id=discovery_model)

    with ThreadPoolExecutor(max_workers=2) as pool:
        speech_f = pool.submit(speech_branch)
        visual_f = pool.submit(visual_branch)
        speech = speech_f.result()
        index, discovery = visual_f.result()

    recording = merge_recording(m, speech.payload, index.payload, discovery.payload, title=title)
    ctx.store.put_bytes(ctx.run_key("recording.json"), recording.model_dump_json(indent=1).encode(),
                        "application/json")
    return MediaResult(manifest, speech, index, discovery, recording)

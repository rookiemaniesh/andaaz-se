"""Text pipeline orchestration: extraction -> resolution -> validation -> replay -> render.

Every stage artifact is persisted through ``ctx.save`` (LocalStore or S3Store layout from
``andaaz.runtime``). Model calls go through ``ctx.model``: a ``FixtureClient`` replays recorded
responses offline; ``RecordingFixtureClient`` wraps a live client and records what it receives.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from andaaz.consistency import check_ingredient_uses, guard_quantities, preparation_plans, prepare_drafts
from andaaz.extraction import extract_claims
from andaaz.model import FixtureClient, ModelRequest, ModelResponse
from andaaz.pointing import inspect_pointers
from andaaz.render import render_recipe
from andaaz.replay import replay_ledger
from andaaz.resolution import resolve_graph
from andaaz.runtime import RunContext
from andaaz.schemas import (
    ActionGraph,
    Artifact,
    Association,
    ClaimSet,
    Diagnostic,
    FrameIndex,
    LedgerResult,
    RecipeOutput,
    RecordingInput,
    SourceManifest,
    Stage,
)
from andaaz.validation import validate_graph


class RecordingFixtureClient(FixtureClient):
    """FixtureClient whose live path goes through ``live.complete_json`` (forced tool + schema).

    ``FixtureClient`` in record mode calls ``live.complete`` and so never sends the JSON schema.
    This records the tool payload as the response text in the same file format, so a plain
    ``FixtureClient`` replays it without credentials.
    """

    def complete_json(self, request: ModelRequest, schema: type[BaseModel]):
        path = self._path(request)
        if path.exists() or self.live is None:
            return super().complete_json(request, schema)
        parsed, resp = self.live.complete_json(request, schema)
        if self.record:
            self._write(path, resp)
        self._track(request, resp)
        return parsed, resp

    def _write(self, path: Path, resp: ModelResponse) -> None:
        payload = None
        for block in (resp.raw or {}).get("output", {}).get("message", {}).get("content", []):
            if "toolUse" in block:
                payload = block["toolUse"].get("input")
        text = json.dumps(payload, ensure_ascii=False) if payload is not None else resp.text
        self.directory.mkdir(parents=True, exist_ok=True)
        record = {
            "text": text,
            "model_id": resp.model_id,
            "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens,
            "latency_ms": resp.latency_ms,
            "stop_reason": resp.stop_reason,
        }
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1))


@dataclass
class PipelineResult:
    claims: Artifact[ClaimSet]
    graph: Artifact[ActionGraph]
    validation: list[Diagnostic]
    ledger: Artifact[LedgerResult]
    recipe: Artifact[RecipeOutput]
    keys: dict[str, str] = field(default_factory=dict)
    alignment: Artifact | None = None


def run_text_pipeline(
    ctx: RunContext,
    recording: RecordingInput,
    associations: list[Association] | None = None,
    *,
    wording_pass: bool = False,
    align: bool = True,
    manifest: SourceManifest | None = None,
    frame_index: FrameIndex | None = None,
) -> PipelineResult:
    """Run the text stages. With ``associations=None`` and visual evidence present, alignment
    (retrieval -> verification -> review -> occurrence proposals) runs between extraction and
    resolution and its associations feed resolution and rendering."""
    keys: dict[str, str] = {}

    claims = extract_claims(ctx, recording)
    # pointing words no earlier claim explains: ask the video at that moment (skipped without media)
    seen, pointing_diags = inspect_pointers(
        ctx, recording, claims.payload.claims, manifest=manifest, index=frame_index
    )
    claims.diagnostics = claims.diagnostics + pointing_diags
    if seen:
        recording = recording.model_copy(update={"evidence": [*recording.evidence, *seen]})
    keys["extraction"] = ctx.save(claims)

    alignment = None
    if associations is None and align and any(e.kind == "observation" for e in recording.evidence):
        from andaaz.alignment.run import run_alignment

        alignment = run_alignment(ctx, recording, claims.payload.claims)
        keys["verification"] = ctx.run_key(f"{Stage.verification}.json")
        # rejected links stay in the alignment artifact for audit; downstream sees live ones
        associations = [a for a in alignment.payload.associations
                        if a.status.value in {"supported", "needs_review", "unresolved"} and a.claim_ids]
    associations = list(associations or [])

    graph = resolve_graph(ctx, recording, claims.payload, associations)
    # Preserve raw extraction for audit. Only the downstream copy loses ambiguous amounts.
    guard_quantities(claims.payload, graph.payload)
    validation = validate_graph(recording, claims.payload, graph.payload)
    graph.diagnostics = graph.diagnostics + validation
    keys["resolution"] = ctx.save(graph)

    ledger_payload = replay_ledger(graph.payload)
    ledger = Artifact[LedgerResult](
        envelope=ctx.envelope(Stage.replay, inputs=[graph.envelope.artifact_id]),
        payload=ledger_payload,
        diagnostics=ledger_payload.diagnostics + ledger_payload.conflicts,
    )
    keys["replay"] = ctx.save(ledger)

    plans = preparation_plans(recording, claims.payload, graph.payload)
    recipe = render_recipe(
        ctx, recording, claims.payload, graph.payload, ledger_payload, associations, wording_pass=wording_pass
    )
    from andaaz.editor import run_editor
    from andaaz.visual_steps import resolve_vague_steps

    recipe.payload.diagnostics = recipe.payload.diagnostics + resolve_vague_steps(
        ctx, recording, recipe.payload, manifest=manifest, index=frame_index
    )

    prepare_drafts(plans, claims.payload, recipe.payload)
    recipe.payload.diagnostics = recipe.payload.diagnostics + run_editor(
        ctx, recording, claims.payload, graph.payload, recipe.payload
    )
    check_ingredient_uses(recording, claims.payload, recipe.payload)
    recipe.payload.diagnostics = recipe.payload.diagnostics + [d for d in validation if d.severity == "error"]
    if ctx.model is not None:
        recipe.payload.model_runs = ctx.model.usage()
    recipe.envelope.input_artifact_ids = [
        claims.envelope.artifact_id,
        graph.envelope.artifact_id,
        ledger.envelope.artifact_id,
    ]
    keys["render"] = ctx.save(recipe)
    ctx.store.put_bytes(
        ctx.run_key("recipe.json"), recipe.payload.model_dump_json(indent=1).encode(), "application/json"
    )
    keys["recipe"] = ctx.run_key("recipe.json")
    return PipelineResult(claims, graph, validation, ledger, recipe, keys, alignment)

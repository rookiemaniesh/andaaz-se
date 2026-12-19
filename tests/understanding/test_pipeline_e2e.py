"""End to end, offline, through FixtureClient: halwa-01 renders the section 8 worked output."""

from __future__ import annotations

import json
import re

from andaaz import extraction, resolution
from andaaz.cli import main as cli_main
from andaaz.model import FixtureClient, ModelRequest
from andaaz.pipeline import run_text_pipeline
from andaaz.schemas import ClaimSet, ExecutionStatus, RecipeOutput

from .helpers import load_associations, load_json, load_recording, make_ctx


def _write(directory, request: ModelRequest, payload) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{request.stage}-{request.fingerprint()}.json"
    path.write_text(json.dumps({"text": json.dumps(payload, ensure_ascii=False), "model_id": "fixture"}))


def materialize_halwa_fixtures(directory):
    """Write the hand-authored model outputs as FixtureClient files keyed by request fingerprint."""
    recording = load_recording()
    items, _ = extraction.text_evidence(recording)
    chunks = extraction.chunk_evidence(items, recording)
    assert len(chunks) == 1
    _write(
        directory,
        extraction.build_request(recording, chunks[0], 1),
        load_json("halwa-01", "model_outputs", "extraction.json"),
    )
    # the resolution request depends on the validated claims, so derive them through FixtureClient
    from andaaz.extraction import extract_claims

    claims: ClaimSet = extract_claims(
        make_ctx(directory / "_tmp", FixtureClient(directory)), recording
    ).payload
    _write(
        directory,
        resolution.build_request(recording, claims, load_associations()),
        load_json("halwa-01", "model_outputs", "resolution.json"),
    )


def test_text_pipeline_renders_worked_output(tmp_path):
    fixtures = tmp_path / "responses"
    materialize_halwa_fixtures(fixtures)
    ctx = make_ctx(tmp_path / "store", FixtureClient(fixtures))
    result = run_text_pipeline(ctx, load_recording(), load_associations())

    assert not [d for d in result.validation if d.severity == "error"]
    ledger = result.ledger.payload
    assert not ledger.conflicts
    planned = [a.id for a in result.graph.payload.actions if a.execution_status == ExecutionStatus.planned]
    assert planned and all(a in ledger.skipped_action_ids for a in planned)  # the plan moves no stock
    ghee_opening = next(
        s for s in ledger.states if s.batch_id == "halwa-01:ghee-1" and s.after_action is None
    )
    assert ghee_opening.free.kind == "exact" and ghee_opening.free.value == 100

    r = result.recipe.payload
    texts = [s.beginner_wording for s in r.steps]
    assert texts[0] == "Set aside 100 g of ghee for this batch."
    assert re.match(r"Add 2 spoonfuls of ghee \(spoon size unknown\)", texts[1])
    assert not re.search(r"\d+\s*g\b", texts[1])
    assert texts[2].startswith(
        "Sauté the grated carrots in the pan until the rawness reduces. Keep sugar out at this stage."
    )
    rest = texts[-1]
    assert rest.startswith("Add the rest of the original 100 g of ghee into the pan at the end.")
    assert "plan" not in rest and r.steps[-1].execution_status == "planned"
    assert r.steps[2].beginner_checks[0].startswith("Suggested beginner check (not from the cook)")

    # persisted through LocalStore and reloadable
    from andaaz.schemas import Stage

    assert ctx.load(Stage.render, RecipeOutput).payload == r
    assert set(result.keys) == {"extraction", "resolution", "replay", "render", "recipe"}


def test_cli_runs_offline(tmp_path, capsys):
    fixtures = tmp_path / "responses"
    materialize_halwa_fixtures(fixtures)
    out = tmp_path / "work"
    code = cli_main(
        [
            "run",
            "tests/fixtures/halwa-01/recording.json",
            "--fixtures",
            str(fixtures),
            "--out",
            str(out),
            "--associations",
            "tests/fixtures/halwa-01/model_outputs/associations.json",
        ]
    )
    assert code == 0
    recipe = RecipeOutput.model_validate_json(
        (out / "halwa-01/runs/local/recipe.json").read_text(), context={"trusted_artifact": True}
    )
    assert recipe.steps[0].beginner_wording == "Set aside 100 g of ghee for this batch."
    assert "steps=5" in capsys.readouterr().out

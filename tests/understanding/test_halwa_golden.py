"""Golden test: the plan's opening excerpt renders the section 8 worked output (offline)."""

from __future__ import annotations

import re

import pytest

from andaaz.extraction import extract_claims
from andaaz.render import render_recipe
from andaaz.resolution import resolve_graph
from andaaz.schemas import (
    ExecutionStatus,
    ExprRemainder,
    LedgerResult,
    QuantityRole,
    RecipeOutput,
)

from .helpers import CannedClient, load_associations, load_json, load_recording, make_ctx


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("halwa")
    client = CannedClient({
        "extraction": [load_json("halwa-01", "model_outputs", "extraction.json")],
        "resolution": [load_json("halwa-01", "model_outputs", "resolution.json")],
    })
    ctx = make_ctx(tmp, client)
    recording = load_recording()
    associations = load_associations()
    claims = extract_claims(ctx, recording)
    graph = resolve_graph(ctx, recording, claims.payload, associations)
    planned = [a.id for a in graph.payload.actions if a.execution_status == ExecutionStatus.planned]
    ledger = LedgerResult(recording_id="halwa-01", skipped_action_ids={a: "planned" for a in planned},
                          unresolved_fields=["ghee remaining after first addition: spoon size unknown"])
    recipe = render_recipe(ctx, recording, claims.payload, graph.payload, ledger, associations)
    ctx.save(claims)
    ctx.save(graph)
    ctx.save(recipe)
    return claims, graph, recipe, ctx


def _step(recipe: RecipeOutput, pattern: str):
    hits = [s for s in recipe.steps if re.search(pattern, s.beginner_wording, re.I)]
    assert hits, f"no step matches {pattern!r}: {[s.beginner_wording for s in recipe.steps]}"
    return hits[0]


def test_claims_are_quoted_and_stable(pipeline):
    claims, _, _, _ = pipeline
    ids = [c.id for c in claims.payload.claims]
    assert ids == ["halwa-01:c:S1:1", "halwa-01:c:S2:1", "halwa-01:c:S3:1", "halwa-01:c:S3:2",
                   "halwa-01:c:S4:1", "halwa-01:c:S5:1", "halwa-01:c:S6:1"]
    rec = {e.id: e for e in load_recording().evidence}
    for c in claims.payload.claims:
        for s in c.sources:
            assert rec[s.evidence_id].text[s.char_start:s.char_end] == s.quote
    two = claims.payload.claims[1]
    assert two.quantity.kind == "household_count" and two.quantity.value == 2
    assert claims.payload.questions, "vague amounts and cues raise visual questions"
    assert not [d for d in claims.diagnostics if d.severity == "error"]


def test_graph_encodes_stock_use_and_planned_remainder(pipeline):
    _, graph, _, _ = pipeline
    g = graph.payload
    by_pred = {}
    for a in g.actions:
        by_pred.setdefault(a.predicate, []).append(a)
    take = by_pred["take"][0]
    assert take.movements[0].role == QuantityRole.starting_stock
    assert take.movements[0].amount.kind == "exact" and take.movements[0].amount.value == 100
    first_add, rest_add = by_pred["add"]
    assert first_add.id in take.before_ids and rest_add.id in take.before_ids
    assert first_add.execution_status == ExecutionStatus.observed
    assert set(first_add.movements[0].amount.sources) == {"S2", "V1"}
    assert rest_add.execution_status == ExecutionStatus.planned
    expr = rest_add.movements[0].amount.expr
    assert isinstance(expr, ExprRemainder) and expr.batch_ref == "halwa-01:ghee-1"
    assert expr.before_action == rest_add.id
    assert not [d for d in graph.diagnostics if d.severity == "error"]


def test_worked_output(pipeline):
    _, _, recipe, _ = pipeline
    r = recipe.payload
    texts = [s.beginner_wording for s in r.steps]

    aside = _step(r, r"Set aside 100 g of ghee for this batch")
    assert aside.order == 1

    first = _step(r, r"Add 2 spoonfuls of ghee \(spoon size unknown\)")
    # no status or caveat sentences in step text: the capacity gap is an unresolved field
    assert first.beginner_wording.endswith("(spoon size unknown) into the pan.")
    assert any("capacity unknown" in u for u in first.unresolved)
    assert first.execution_status == "observed" and "reported" in first.execution_basis
    assert not re.search(r"\d+\s*g\b", first.beginner_wording), "no gram conversion of spoonfuls"
    assert first.ingredients[0].quantity.kind == "household_count"
    assert first.ingredients[0].resolution.absolute_measurement == "unresolved"
    assert any("no conversion to grams" in u for u in first.unresolved)
    assert first.replay and first.replay[0].association_id == "halwa-01:as:1"

    saute = _step(r, r"Sauté the grated carrots (in the pan )?until the rawness reduces")
    assert saute.beginner_wording.startswith(
        "Sauté the grated carrots in the pan until the rawness reduces. Keep sugar out at this stage.")
    assert saute.stop_condition is not None and saute.stop_condition.status == "desired"
    assert saute.beginner_checks == [
        "Suggested beginner check (not from the cook): notice whether the raw carrot smell has faded."]
    assert any("did not specify a precise time or colour" in u for u in saute.unresolved)
    assert {w.evidence_id for w in saute.original_wording} == {"S3", "S4"}

    rest = _step(r, r"Add the rest of the original 100 g of ghee into the pan at the end")
    assert rest.execution_status == "planned" and "plan" not in rest.beginner_wording
    assert rest.order == max(s.order for s in r.steps)
    assert rest.ingredients[0].provenance == "derived"
    assert any(i.field == "execution_status" and i.subject_id in rest.action_ids for i in r.open_issues)

    # ordering: set aside -> first ghee -> sauté -> milk -> rest of ghee
    assert texts.index(aside.beginner_wording) < texts.index(first.beginner_wording) \
        < texts.index(saute.beginner_wording) < texts.index(rest.beginner_wording)
    milk = _step(r, r"Pour the white liquid \(unnamed in narration\)")
    assert milk.replay == [] and "No verified clip for this step." in milk.unavailable_reasons

    ghee = next(i for i in r.ingredients if i.name == "ghee")
    assert ghee.display == "100 g" and ghee.provenance == "spoken"
    assert set(r.source_index) >= {"S1", "S6", "V1", "G1"}
    assert any("white liquid" in i.description for i in r.open_issues)


def test_recipe_round_trips_through_store(pipeline):
    _, _, recipe, ctx = pipeline
    from andaaz.schemas import Stage

    loaded = ctx.load(Stage.render, RecipeOutput)
    assert loaded.payload == recipe.payload

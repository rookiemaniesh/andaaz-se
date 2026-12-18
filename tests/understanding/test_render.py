"""Renderer: quantity display, wording verification, clips from supported associations only."""

from __future__ import annotations

from decimal import Decimal

import pytest

from andaaz.render import format_quantity, render_recipe, wording_ok
from andaaz.schemas import (
    Action,
    ActionGraph,
    Association,
    ClaimSet,
    Entity,
    Movement,
    QApprox,
    QCondition,
    QExact,
    QHouseholdCount,
    QInterval,
    QQualitative,
    QRelative,
    QUnknown,
    RecordingInput,
)

from .helpers import CannedClient, make_ctx


def test_format_quantity():
    labels, totals = {"g1": "ghee"}, {"g1": "100 g"}
    rel = lambda expr: QRelative.model_validate({"kind": "relative", "expr": expr})  # noqa: E731
    cases = [
        (QExact(value=Decimal("100"), unit="g"), "100 g"),
        (QExact(value=Decimal("0.50"), unit="kg"), "0.5 kg"),
        (QApprox(value=Decimal(2), unit="cup", qualifier="lagbhag"), "about 2 cups (lagbhag)"),
        (QInterval(low=Decimal(2), high=Decimal(3), unit="spoonful"), "2–3 spoonfuls"),
        (QHouseholdCount(value=Decimal("1.75"), unit="glass"), "1.75 glasses"),
        (QHouseholdCount(value=Decimal(1), unit="katori"), "1 katori"),
        (QHouseholdCount(value=Decimal(2), unit="pinch"), "2 pinches"),
        (QQualitative(phrase="thoda sa"), "“thoda sa”"),
        (QCondition(condition="the carrots are submerged"), "until the carrots are submerged"),
        (QUnknown(), "amount not stated"),
        (rel({"op": "remainder", "batch_ref": "g1"}), "the rest of the 100 g of ghee"),
        (
            rel(
                {
                    "op": "scale",
                    "factor": 0.5,
                    "operand": {"op": "ref", "batch_ref": "g1", "version": "original"},
                }
            ),
            "half of the 100 g of ghee",
        ),
        (
            rel(
                {
                    "op": "scale",
                    "factor": 0.5,
                    "operand": {"op": "ref", "batch_ref": "g1", "version": "before_action"},
                }
            ),
            "half of what remains of the ghee",
        ),
    ]
    for q, expected in cases:
        assert format_quantity(q, labels, totals) == expected


@pytest.mark.parametrize(
    ("candidate", "ok"),
    [
        ("Put in [[Q1]] of ghee. Leave the sugar out at this stage.", True),
        ("Put in [[Q1]] of ghee. Leave the sugar out for now.", False),  # stage scope lost
        ("Add [[Q1]] of ghee for 5 minutes. Keep sugar out at this stage.", False),  # new digits/time
        ("Add [[Q1]] of ghee. Add sugar at this stage.", False),  # negation lost
        ("Add ghee. Keep sugar out at this stage.", False),  # placeholder lost
        ("Add two [[Q1]] of ghee. Keep sugar out at this stage.", False),  # number word added
        ("Add [[Q1]] of ghee on medium heat. Keep sugar out at this stage.", False),  # heat added
    ],
)
def test_wording_verification(candidate, ok):
    template = "Add [[Q1]] of ghee. Keep sugar out at this stage."
    assert wording_ok(template, candidate)[0] is ok


def _small_case():
    rec = RecordingInput.model_validate(
        {
            "recording_id": "r-01",
            "evidence": [
                {"kind": "speech", "id": "S1", "start_ms": 0, "end_ms": 2000, "text": "100 gram ghee daala"},
                {
                    "kind": "observation",
                    "id": "V1",
                    "start_ms": 2100,
                    "end_ms": 5000,
                    "action_hint": "transfer",
                },
            ],
        }
    )
    claims = ClaimSet.model_validate(
        {
            "claims": [
                {
                    "id": "r-01:c:S1:1",
                    "sources": [{"evidence_id": "S1", "quote": "100 gram ghee daala"}],
                    "original_text": "100 gram ghee daala",
                    "translation_en": "Added 100 g of ghee",
                    "context": "current_batch",
                    "kind": "action_mention",
                    "modality": "reported_completed",
                    "predicate": "add",
                }
            ]
        }
    )
    graph = ActionGraph(
        recording_id="r-01",
        entities=[Entity(id="r-01:ghee-1", kind="ingredient_batch", label="ghee")],
        actions=[
            Action(
                id="r-01:act:S1:add",
                predicate="add",
                claim_ids=["r-01:c:S1:1"],
                evidence_ids=["S1", "V1"],
                execution_status="reported_completed",
                execution_basis=["reported"],
                display_order=0,
                movements=[
                    Movement(
                        id="r-01:act:S1:add:m1",
                        batch_ref="r-01:ghee-1",
                        role="use",
                        amount=QExact(value=Decimal(100), unit="g", sources=["S1"]),
                    )
                ],
            )
        ],
    )
    return rec, claims, graph


def test_clips_only_from_supported_associations(tmp_path):
    rec, claims, graph = _small_case()
    pending = Association(
        association_id="as1",
        claim_ids=["r-01:c:S1:1"],
        observation_ids=["V1"],
        relation="demonstrates_transfer",
        status="needs_review",
    )
    ctx = make_ctx(tmp_path, None, "r-01")
    step = render_recipe(ctx, rec, claims, graph, None, [pending]).payload.steps[0]
    assert step.replay == [] and any("needs_review" in r for r in step.unavailable_reasons)
    ok = pending.model_copy(update={"status": "supported", "visual_interval_ms": (2100, 5000)})
    step = render_recipe(ctx, rec, claims, graph, None, [ok]).payload.steps[0]
    assert [(c.start_ms, c.end_ms, c.kind) for c in step.replay] == [(2100, 5000, "demonstration")]
    assert step.original_wording[0].translation_en == "Added 100 g of ghee"


def test_wording_pass_accepts_safe_and_rejects_unsafe_rewrites(tmp_path):
    rec, claims, graph = _small_case()
    sid = "r-01:step:1"
    good = {"steps": [{"step_id": sid, "text": "Put [[Q1]] of ghee in. The cook said she did this."}]}
    bad = {"steps": [{"step_id": sid, "text": "Put [[Q1]] of ghee in and fry for 2 minutes."}]}
    ctx = make_ctx(tmp_path, CannedClient({"render": [good, bad]}), "r-01")
    accepted = render_recipe(ctx, rec, claims, graph, None, [], wording_pass=True)
    assert accepted.payload.steps[0].beginner_wording == "Put 100 g of ghee in. The cook said she did this."
    rejected = render_recipe(ctx, rec, claims, graph, None, [], wording_pass=True)
    assert rejected.payload.steps[0].beginner_wording == "Add 100 g of ghee. The cook reported doing this."
    assert [d.code for d in rejected.diagnostics] == ["render.wording_rejected"]
    req = ctx.model.requests[0]
    assert req.role == "fast" and "100 g" not in req.user_text  # protected values never reach the model

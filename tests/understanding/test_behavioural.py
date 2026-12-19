"""Behavioural minimal pairs (plan section 10) at the parsing and validation level, with fake outputs.

Each pair changes one thing in the speech and checks that code preserves exactly the difference the
words carry: identity ("daala" vs "aur daala"), negation scope ("mat" vs "abhi mat"), invariance to
prices and to the order in which stock is disclosed, and qualifiers ("lagbhag", "agar").
"""

from __future__ import annotations

from andaaz.extraction import extract_claims
from andaaz.render import format_quantity, render_recipe
from andaaz.resolution import RGraph, build_graph
from andaaz.schemas import ExecutionStatus, QuantityRole

from .helpers import CannedClient, make_ctx, speech_recording


def x(local_id, ev, quote, **kw):
    base = {
        "local_id": local_id,
        "quotes": [{"evidence_id": ev, "quote": quote}],
        "context": "current_batch",
        "kind": "action_mention",
        "modality": "reported_completed",
        "predicate": "add",
        "arguments": [{"role": "ingredient", "text": "ghee", "normalized": "ghee"}],
    }
    base.update(kw)
    return base


def pipeline(tmp_path, lines, extraction, resolution):
    rec = speech_recording(*lines)
    client = CannedClient({"extraction": [extraction]})
    ctx = make_ctx(tmp_path, client, rec.recording_id)
    claims = extract_claims(ctx, rec).payload
    graph, diags = build_graph(rec, claims, [], RGraph.model_validate(resolution))
    recipe = render_recipe(ctx, rec, claims, graph, None, []).payload
    return claims, graph, recipe, [d.code for d in diags]


def cid(ev, n=1):
    return f"t-01:c:{ev}:{n}"


GHEE = {"local_id": "e1", "kind": "ingredient_batch", "label": "ghee"}


def mv(claim_id=None, role="use", basis="claim"):
    amount = (
        {"basis": basis, "claim_id": claim_id} if claim_id else {"basis": "unknown", "reason": "not stated"}
    )
    return {"batch_local_id": "e1", "role": role, "amount": amount}


# ---- "daala" vs "aur daala" -----------------------------------------------------------------


def test_aur_daala_keeps_a_second_addition(tmp_path):
    thirty = {"kind": "exact", "phrase": "30 gram", "value": 30, "unit": "g"}
    lines_a = ["30 gram ghee daala", "ghee daala"]
    lines_b = ["30 gram ghee daala", "aur ghee daala"]
    ext = {
        "claims": [x("c1", "S1", "30 gram ghee daala", quantity=thirty), x("c2", "S2", "ghee daala")]
    }  # the model trims "aur" in both cases
    one = {
        "entities": [GHEE],
        "occurrences": [
            {
                "local_id": "o1",
                "predicate": "add",
                "claim_ids": [cid("S1"), cid("S2")],
                "execution_status": "reported_completed",
                "movements": [mv(cid("S1"))],
            }
        ],
    }
    two = {
        "entities": [GHEE],
        "occurrences": [
            {
                "local_id": "o1",
                "predicate": "add",
                "claim_ids": [cid("S1")],
                "execution_status": "reported_completed",
                "movements": [mv(cid("S1"))],
            },
            {
                "local_id": "o2",
                "predicate": "add",
                "claim_ids": [cid("S2")],
                "execution_status": "reported_completed",
                "movements": [mv()],
            },
        ],
    }
    claims_a, graph_a, _, _ = pipeline(tmp_path / "a", lines_a, ext, one)
    claims_b, graph_b, recipe_b, _ = pipeline(tmp_path / "b", lines_b, ext, two)

    assert claims_a.claims[1].original_text == "ghee daala"
    assert claims_b.claims[1].original_text == "aur ghee daala"  # "aur" survives into Pass 2 input

    uses_a = [m for a in graph_a.actions for m in a.movements]
    uses_b = [m for a in graph_b.actions for m in a.movements]
    assert len(uses_a) == 1 and uses_a[0].amount.value == 30
    assert len(uses_b) == 2 and uses_b[1].amount.kind == "unknown"  # never a second invented 30 g
    notes = next(i for i in recipe_b.ingredients if i.name == "ghee").notes
    assert notes == ["use: 30 g (reported)", "use: amount unknown (not stated) (reported)"]


def test_equal_separate_pours_are_not_merged(tmp_path):
    thirty = {"kind": "exact", "phrase": "30 gram", "value": 30, "unit": "g"}
    ext = {
        "claims": [
            x("c1", "S1", "30 gram ghee daala", quantity=thirty),
            x("c2", "S2", "phir 30 gram ghee daala", quantity=thirty),
        ]
    }
    res = {
        "entities": [GHEE],
        "occurrences": [
            {
                "local_id": f"o{i}",
                "predicate": "add",
                "claim_ids": [cid(f"S{i}")],
                "execution_status": "reported_completed",
                "movements": [mv(cid(f"S{i}"))],
            }
            for i in (1, 2)
        ],
    }
    _, graph, _, _ = pipeline(tmp_path, ["30 gram ghee daala", "phir 30 gram ghee daala"], ext, res)
    assert [m.amount.value for a in graph.actions for m in a.movements] == [30, 30]


# ---- "mat daalna" vs "abhi mat daalna" -------------------------------------------------------


def _prohibition_case(tmp_path, line: str, temporal: str | None):
    sugar = [{"role": "ingredient", "text": "cheeni", "normalized": "sugar"}]
    ext = {
        "claims": [
            x(
                "c1",
                "S1",
                "Gajar bhuno",
                predicate="sauté",
                modality="announced",
                kind="instruction",
                arguments=[{"role": "ingredient", "text": "Gajar", "normalized": "carrots"}],
            ),
            x(
                "c2",
                "S2",
                "mat daalna",
                kind="prohibition",
                modality="prohibited",
                arguments=sugar,
                scope={"negated": True, "negation_scope": "adding sugar", "temporal": temporal},
            ),
        ]
    }
    res = {
        "entities": [{"local_id": "e2", "kind": "ingredient_batch", "label": "carrots"}],
        "occurrences": [
            {
                "local_id": "o1",
                "predicate": "sauté",
                "claim_ids": [cid("S1")],
                "execution_status": "planned",
                "input_local_ids": ["e2"],
            }
        ],
    }
    return pipeline(tmp_path, ["Gajar bhuno", line], ext, res)


def test_abhi_changes_negation_scope(tmp_path):
    claims_a, _, recipe_a, _ = _prohibition_case(tmp_path / "a", "Cheeni mat daalna", None)
    claims_b, _, recipe_b, _ = _prohibition_case(tmp_path / "b", "Cheeni abhi mat daalna", "now")

    assert claims_a.claims[1].sources[0].quote == "mat daalna"
    assert claims_b.claims[1].sources[0].quote == "abhi mat daalna"  # trimmed "abhi" restored

    # without "abhi": a standing prohibition of its own
    standing = [s for s in recipe_a.steps if s.status == "prohibited"]
    assert [s.beginner_wording for s in standing] == ["Do not add sugar."]
    # with "abhi": scoped to the current stage, attached to the step in progress
    assert not [s for s in recipe_b.steps if s.status == "prohibited"]
    saute = recipe_b.steps[0]
    assert saute.beginner_wording.startswith("Sauté the carrots. Keep sugar out at this stage.")
    assert "Do not" not in saute.beginner_wording


# ---- prices do not change amounts -----------------------------------------------------------


def _carrot_case(tmp_path, lines, with_price: bool):
    two_kg = {"kind": "exact", "phrase": "Do kilo", "value": 2, "unit": "kg"}
    claims = [
        x(
            "c1",
            "S1",
            "Do kilo gajar li",
            kind="inventory",
            predicate="take",
            quantity=two_kg,
            quantity_role="declared_total",
            arguments=[{"role": "ingredient", "text": "gajar", "normalized": "carrots"}],
        )
    ]
    occs = [
        {
            "local_id": "o1",
            "predicate": "take",
            "claim_ids": [cid("S1")],
            "execution_status": "reported_completed",
            "movements": [
                {
                    "batch_local_id": "e1",
                    "role": "starting_stock",
                    "amount": {"basis": "claim", "claim_id": cid("S1")},
                }
            ],
        }
    ]
    if with_price:
        claims.append(
            x(
                "c2",
                "S2",
                "chalis rupaye kilo",
                kind="measurement",
                predicate=None,
                quantity_role="other",
                quantity={"kind": "exact", "phrase": "chalis rupaye kilo", "value": 40, "unit": "rupees/kg"},
            )
        )
        # a confused proposal that treats the price as more carrots
        occs[0]["claim_ids"].append(cid("S2"))
        occs[0]["movements"].append(
            {"batch_local_id": "e1", "role": "refill", "amount": {"basis": "claim", "claim_id": cid("S2")}}
        )
    res = {
        "entities": [{"local_id": "e1", "kind": "ingredient_batch", "label": "carrots"}],
        "occurrences": occs,
    }
    return pipeline(tmp_path, lines, {"claims": claims}, res)


def test_market_price_does_not_change_amounts(tmp_path):
    _, graph_a, recipe_a, _ = _carrot_case(tmp_path / "a", ["Do kilo gajar li"], False)
    _, graph_b, recipe_b, codes = _carrot_case(
        tmp_path / "b", ["Do kilo gajar li", "chalis rupaye kilo"], True
    )
    movements = lambda g: [(m.role, m.amount.value, m.amount.unit) for a in g.actions for m in a.movements]  # noqa: E731
    assert movements(graph_a) == movements(graph_b) == [(QuantityRole.starting_stock, 2, "kg")]
    assert "resolution.not_an_amount" in codes
    assert [(i.name, i.display) for i in recipe_a.ingredients] == [
        (i.name, i.display) for i in recipe_b.ingredients
    ]


# ---- disclosure order of opening stock ------------------------------------------------------


def _stock_order_case(tmp_path, stock_first: bool):
    lines = ["Maine sau gram ghee liya", "30 gram ghee daala"]
    if not stock_first:
        lines.reverse()
    s_stock, s_use = ("S1", "S2") if stock_first else ("S2", "S1")
    ext = {
        "claims": [
            x(
                "c1",
                s_stock,
                "sau gram ghee liya",
                kind="inventory",
                predicate="take",
                quantity_role="declared_total",
                quantity={"kind": "exact", "phrase": "sau gram", "value": 100, "unit": "g"},
            ),
            x(
                "c2",
                s_use,
                "30 gram ghee daala",
                quantity={"kind": "exact", "phrase": "30 gram", "value": 30, "unit": "g"},
            ),
        ]
    }
    res = {
        "entities": [GHEE],
        "occurrences": [
            {
                "local_id": "o1",
                "predicate": "take",
                "claim_ids": [cid(s_stock)],
                "execution_status": "reported_completed",
                "movements": [mv(cid(s_stock), role="starting_stock")],
            },
            {
                "local_id": "o2",
                "predicate": "add",
                "claim_ids": [cid(s_use)],
                "execution_status": "reported_completed",
                "movements": [mv(cid(s_use))],
            },
        ],
    }
    return pipeline(tmp_path, lines, ext, res)


def test_disclosure_order_does_not_change_stock_relations(tmp_path):
    results = [_stock_order_case(tmp_path / str(i), first) for i, first in enumerate((True, False))]
    shapes = []
    for _, graph, recipe, _ in results:
        take = next(a for a in graph.actions if a.predicate == "take")
        add = next(a for a in graph.actions if a.predicate == "add")
        assert add.id in take.before_ids
        shapes.append(
            ([s.beginner_wording for s in recipe.steps], [(i.name, i.display) for i in recipe.ingredients])
        )
    assert shapes[0] == shapes[1]
    assert shapes[0][0][0] == "Set aside 100 g of ghee for this batch."


# ---- qualifiers -----------------------------------------------------------------------------


def test_lagbhag_and_agar_are_preserved(tmp_path):
    ext = {
        "claims": [
            x(
                "c1",
                "S1",
                "lagbhag do chamach ghee daalo",
                modality="conditional",
                quantity={
                    "kind": "approximate",
                    "phrase": "lagbhag do chamach",
                    "value": 2,
                    "unit": "spoonful",
                    "qualifier": "lagbhag",
                },
                scope={"condition": "if many guests are coming"},
            ),
        ]
    }
    res = {
        "entities": [GHEE],
        "occurrences": [
            {
                "local_id": "o1",
                "predicate": "add",
                "claim_ids": [cid("S1")],
                "execution_status": "reported_completed",
                "movements": [mv(cid("S1"))],
            }
        ],
    }
    claims, graph, recipe, codes = pipeline(
        tmp_path, ["agar mehmaan zyada hon toh lagbhag do chamach ghee daalo"], ext, res
    )
    q = claims.claims[0].quantity
    assert q.kind == "household_count" and q.qualifier == "lagbhag" and q.value == 2
    assert format_quantity(q) == "about 2 spoonfuls (spoon size unknown), “lagbhag”"
    assert graph.actions[0].execution_status == ExecutionStatus.conditional  # not a completed addition
    step = recipe.steps[0]
    assert step.status == "conditional" and "Only if many guests are coming." in step.beginner_wording

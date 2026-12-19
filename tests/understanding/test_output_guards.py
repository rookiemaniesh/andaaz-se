"""Regression tests for the deterministic output guards (papaya defects, Nova failure modes).

1. a vessel or tool never becomes the batch of a movement, nor the object of "Add";
2. a spoken amount reaches its movement, hedges ("के जैसा", "lagbhag") kept as approximate;
3. every ingredient a performed action names is an ingredient line, at least quantity-unresolved;
4. beginner wording uses imperative base forms and passes the template grammar check;
5. restated actions and repeated standing prohibitions collapse; backwards order is repaired.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from andaaz.render import base_form, base_phrase, grammar_issues, noun_phrase, prohibition_sentence
from andaaz.schemas import Claim, ExecutionStatus

from .test_behavioural import cid, pipeline, x

PAN = {"local_id": "p1", "kind": "container", "label": "pan"}
SPOON = {"local_id": "t1", "kind": "tool", "label": "spoon"}
MILK = {"local_id": "e1", "kind": "ingredient_batch", "label": "milk"}


def milk_claim(quote, **kw):
    return x("c1", "S1", quote, arguments=[{"role": "ingredient", "text": "दूध", "normalized": "milk"}], **kw)


def wordings(recipe):
    return [s.beginner_wording for s in recipe.steps]


# ---- 1. vessels are places, not ingredients --------------------------------------------------


def test_movement_on_a_pan_is_rerouted_to_the_claimed_ingredient(tmp_path):
    _, graph, recipe, codes = pipeline(
        tmp_path,
        ["दूध डाल दिया"],
        {"claims": [milk_claim("दूध डाल दिया")]},
        {
            "entities": [PAN],  # the model forgot the milk and moved the pan
            "occurrences": [
                {
                    "local_id": "o1",
                    "predicate": "add",
                    "claim_ids": [cid("S1")],
                    "execution_status": "reported_completed",
                    "input_local_ids": ["p1"],
                    "movements": [
                        {
                            "batch_local_id": "p1",
                            "role": "use",
                            "amount": {"basis": "unknown", "reason": "not stated"},
                        }
                    ],
                }
            ],
        },
    )
    [act] = graph.actions
    labels = {e.id: e.label for e in graph.entities}
    assert [labels[m.batch_ref] for m in act.movements] == ["milk"]
    assert "resolution.vessel_batch_rerouted" in codes
    assert act.destination_id and labels[act.destination_id] == "pan"
    assert wordings(recipe)[0].startswith("Add the milk into the pan.")
    assert "pan" not in {i.name for i in recipe.ingredients}


def test_movement_on_a_tool_without_any_ingredient_is_dropped(tmp_path):
    _, graph, recipe, codes = pipeline(
        tmp_path,
        ["chamach se daala"],
        {"claims": [x("c1", "S1", "chamach se daala", arguments=[{"role": "tool", "text": "chamach"}])]},
        {
            "entities": [SPOON],
            "occurrences": [
                {
                    "local_id": "o1",
                    "predicate": "add",
                    "claim_ids": [cid("S1")],
                    "execution_status": "reported_completed",
                    "input_local_ids": ["t1"],
                    "movements": [
                        {
                            "batch_local_id": "t1",
                            "role": "use",
                            "amount": {"basis": "unknown", "reason": "not stated"},
                        }
                    ],
                }
            ],
        },
    )
    assert graph.actions[0].movements == [] and "resolution.vessel_batch_dropped" in codes
    text = wordings(recipe)[0]
    assert not text.startswith(("Add the spoon", "Add spoon")) and not grammar_issues(text)


# ---- 2. spoken amounts are carried, hedges kept ----------------------------------------------


@pytest.mark.parametrize("quote", ["दूध डाल रही हूँ 1/2 कप के जैसा", "doodh daala lagbhag aadha cup"])
def test_hedged_spoken_amount_reaches_the_movement_as_approximate(tmp_path, quote):
    half = {"kind": "exact", "phrase": quote.split(" ", 3)[-1], "value": 0.5, "unit": "cup"}
    if "lagbhag" in quote:
        half["phrase"] = "aadha cup"
    claims, graph, recipe, _ = pipeline(
        tmp_path,
        [quote],
        {"claims": [milk_claim(quote, quantity=half)]},
        {
            "entities": [MILK],
            "occurrences": [
                {
                    "local_id": "o1",
                    "predicate": "add",
                    "claim_ids": [cid("S1")],
                    "execution_status": "reported_completed",
                    "movements": [
                        {
                            "batch_local_id": "e1",
                            "role": "use",
                            "amount": {"basis": "unknown", "reason": "not stated"},
                        }
                    ],
                }
            ],
        },
    )
    assert claims.claims[0].quantity.kind == "approximate"
    [m] = graph.actions[0].movements
    assert m.amount.kind == "approximate" and m.amount.value == Decimal("0.5") and m.amount.unit == "cup"
    assert m.amount.qualifier in {"about", "lagbhag"}
    assert wordings(recipe)[0].startswith(f"Add {m.amount.qualifier} 0.5 cups of milk")


def test_stated_amount_without_any_proposed_movement_becomes_one(tmp_path):
    _, graph, _, codes = pipeline(
        tmp_path,
        ["2 cup doodh daala"],
        {
            "claims": [
                milk_claim(
                    "2 cup doodh daala",
                    quantity={"kind": "exact", "phrase": "2 cup", "value": 2, "unit": "cup"},
                )
            ]
        },
        {
            "entities": [MILK],
            "occurrences": [
                {
                    "local_id": "o1",
                    "predicate": "add",
                    "claim_ids": [cid("S1")],
                    "execution_status": "reported_completed",
                }
            ],
        },
    )
    [m] = graph.actions[0].movements
    assert m.amount.kind == "exact" and m.amount.value == 2 and "resolution.movement_from_claim" in codes


# ---- 3. named ingredients are never lost -----------------------------------------------------


def test_ingredient_named_by_a_performed_action_gets_a_line(tmp_path):
    _, graph, recipe, codes = pipeline(
        tmp_path,
        ["thoda ghee daal diya"],
        {"claims": [x("c1", "S1", "thoda ghee daal diya")]},
        {
            "entities": [],
            "occurrences": [
                {
                    "local_id": "o1",
                    "predicate": "add",
                    "claim_ids": [cid("S1")],
                    "execution_status": "reported_completed",
                }
            ],
        },
    )
    assert "resolution.ingredient_entity_added" in codes
    [line] = recipe.ingredients
    assert line.name == "ghee" and line.total.kind == "unknown"


def test_prohibited_or_pronoun_ingredients_get_no_line(tmp_path):
    water = [{"role": "ingredient", "text": "पानी", "normalized": "water"}]
    _, _, recipe, _ = pipeline(
        tmp_path,
        ["ye sab daal diya", "पानी नहीं देना है"],
        {
            "claims": [
                x(
                    "c1",
                    "S1",
                    "ye sab daal diya",
                    arguments=[{"role": "ingredient", "text": "ye sab", "normalized": "everything"}],
                ),
                x(
                    "c2",
                    "S2",
                    "पानी नहीं देना है",
                    kind="prohibition",
                    modality="prohibited",
                    arguments=water,
                    scope={"negated": True, "negation_scope": "adding water"},
                ),
            ]
        },
        {
            "entities": [
                {"local_id": "w", "kind": "ingredient_batch", "label": "water", "claim_ids": [cid("S2")]}
            ],
            "occurrences": [
                {
                    "local_id": "o1",
                    "predicate": "add",
                    "claim_ids": [cid("S1")],
                    "execution_status": "reported_completed",
                }
            ],
        },
    )
    assert [i.name for i in recipe.ingredients] == []
    assert "Do not add water." in wordings(recipe)


# ---- 4. wording ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("word", "base"),
    [
        ("adding", "add"),
        ("stirring", "stir"),
        ("making", "make"),
        ("using", "use"),
        ("frying", "fry"),
        ("pouring", "pour"),
        ("grinding", "grind"),
        ("added", "add"),
        ("bring", "bring"),
        ("add", "add"),
    ],
)
def test_base_form(word, base):
    assert base_form(word) == base


def test_negation_scope_gerund_becomes_imperative():
    c = Claim.model_validate(
        {
            "id": "t-01:c:S1:1",
            "sources": [{"evidence_id": "S1", "quote": "पानी नहीं देना है", "char_start": 0, "char_end": 17}],
            "original_text": "पानी नहीं देना है",
            "context": "current_batch",
            "kind": "prohibition",
            "modality": "prohibited",
            "predicate": "adding",
            "scope": {"negated": True, "negation_scope": "adding water"},
        }
    )
    assert prohibition_sentence(c) == "Do not add water."
    assert base_phrase("stirring the halwa") == "stir the halwa"


@pytest.mark.parametrize(
    ("text", "issue"),
    [
        ("Do not adding water.", "negated gerund"),
        ("Cook until until soft.", "repeated word"),
        ("Add pan.", "vessel as ingredient"),
        ("Add the kadhai into the pan.", "vessel as ingredient"),
        ("Add.", "verb without object"),
        ("Add the everything.", "article before pronoun"),
    ],
)
def test_grammar_check_catches_template_slips(text, issue):
    assert issue in grammar_issues(text)


@pytest.mark.parametrize(
    "text",
    [
        "Do not add water.",
        "Add the milk into the pan.",
        "Roast the carrot in the pan.",
        "Add 2 spoonfuls of ghee (spoon size unknown).",
        "Add everything.",
    ],
)
def test_grammar_check_passes_clean_wording(text):
    assert grammar_issues(text) == []


def test_noun_phrase_keeps_own_determiners():
    assert (
        noun_phrase("sugar") == "the sugar"
        and noun_phrase("everything in the jar") == "everything in the jar"
    )


# ---- 5. one step per physical occurrence ------------------------------------------------------


def test_restated_action_and_repeated_prohibition_collapse(tmp_path):
    cardamom = [{"role": "ingredient", "text": "इलायची", "normalized": "cardamom"}]
    water = [{"role": "ingredient", "text": "पानी", "normalized": "water"}]
    no_water = {
        "kind": "prohibition",
        "modality": "prohibited",
        "arguments": water,
        "scope": {"negated": True, "negation_scope": "adding water"},
    }
    _, graph, recipe, codes = pipeline(
        tmp_path,
        ["इलायची डाल रही हूँ", "पानी नहीं देना है", "इलायची डाली हूँ", "पानी नहीं देना है"],
        {
            "claims": [
                x("c1", "S1", "इलायची डाल रही हूँ", arguments=cardamom),
                x("c2", "S2", "पानी नहीं देना है", **no_water),
                x("c3", "S3", "इलायची डाली हूँ", arguments=cardamom),
                x("c4", "S4", "पानी नहीं देना है", **no_water),
            ]
        },
        {
            "entities": [{"local_id": "e1", "kind": "ingredient_batch", "label": "cardamom"}],
            "occurrences": [
                {
                    "local_id": f"o{n}",
                    "predicate": "add",
                    "claim_ids": [cid(ev)],
                    "input_local_ids": ["e1"],
                    "execution_status": "reported_completed",
                }
                for n, ev in ((1, "S1"), (2, "S3"))
            ],
        },
    )
    assert len(graph.actions) == 1 and "resolution.repeat_merged" in codes
    texts = wordings(recipe)
    assert texts.count("Do not add water.") == 1 and len(texts) == 2


def test_aur_still_keeps_a_second_addition(tmp_path):
    cardamom = [{"role": "ingredient", "text": "इलायची", "normalized": "cardamom"}]
    _, graph, _, _ = pipeline(
        tmp_path,
        ["इलायची डाली", "और इलायची डाली"],
        {
            "claims": [
                x("c1", "S1", "इलायची डाली", arguments=cardamom),
                x("c2", "S2", "इलायची डाली", arguments=cardamom),
            ]
        },
        {
            "entities": [{"local_id": "e1", "kind": "ingredient_batch", "label": "cardamom"}],
            "occurrences": [
                {
                    "local_id": f"o{n}",
                    "predicate": "add",
                    "claim_ids": [cid(ev)],
                    "input_local_ids": ["e1"],
                    "execution_status": "reported_completed",
                }
                for n, ev in ((1, "S1"), (2, "S2"))
            ],
        },
    )
    assert len(graph.actions) == 2


def test_backwards_order_is_reversed_and_later_refusal_calls_off_a_plan(tmp_path):
    sugar = [{"role": "ingredient", "text": "चीनी", "normalized": "sugar"}]
    _, graph, recipe, codes = pipeline(
        tmp_path,
        ["ghee daala", "चीनी डालेंगे", "doodh daala", "चीनी मैं नहीं एड कर रही हूँ"],
        {
            "claims": [
                x("c1", "S1", "ghee daala"),
                x("c2", "S2", "चीनी डालेंगे", modality="announced", arguments=sugar),
                milk_claim("doodh daala") | {"quotes": [{"evidence_id": "S3", "quote": "doodh daala"}]},
                x(
                    "c4",
                    "S4",
                    "चीनी मैं नहीं एड कर रही हूँ",
                    kind="prohibition",
                    modality="prohibited",
                    arguments=sugar,
                ),
            ]
        },
        {
            "entities": [],
            "occurrences": [  # Nova's slip: each lists its predecessor as a successor
                {
                    "local_id": "a",
                    "predicate": "add",
                    "claim_ids": [cid("S1")],
                    "execution_status": "reported_completed",
                },
                {
                    "local_id": "b",
                    "predicate": "add",
                    "claim_ids": [cid("S2")],
                    "execution_status": "planned",
                },
                {
                    "local_id": "c",
                    "predicate": "add",
                    "claim_ids": [cid("S3")],
                    "execution_status": "reported_completed",
                    "before_local_ids": ["a"],
                },
            ],
        },
    )
    by_pred = {a.claim_ids[0].split(":")[2]: a for a in graph.actions}
    assert "resolution.order_reversed" in codes
    assert by_pred["S3"].id in by_pred["S1"].before_ids
    assert by_pred["S2"].execution_status == ExecutionStatus.negated and "resolution.plan_called_off" in codes
    assert "sugar" not in {i.name for i in recipe.ingredients}
    assert any(t.startswith("Do not add the sugar") for t in wordings(recipe))

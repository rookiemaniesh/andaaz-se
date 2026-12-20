"""Offline evidence checks across unrelated ingredients and sentence boundaries."""

import pytest

from andaaz.consistency import check_ingredient_uses, guard_quantities
from andaaz.schemas import (
    Action,
    ActionGraph,
    Argument,
    Claim,
    ClaimSet,
    IngredientLine,
    IngredientUse,
    Movement,
    OriginalWording,
    QQualitative,
    QUnknown,
    RecipeOutput,
    RecipeStep,
    SourceSpan,
)
from tests.understanding.helpers import speech_recording


def claim(verb="add", **kwargs):
    return Claim(
        id="c",
        predicate=verb,
        original_text="example",
        context="current_batch",
        sources=[SourceSpan(evidence_id="S2")],
        kind="action_mention",
        modality="reported_completed",
        **kwargs,
    )


def recipe(text):
    step = RecipeStep(
        id="s",
        order=1,
        beginner_wording=text,
        original_wording=[OriginalWording(evidence_id="S2", text="add it")],
    )
    return RecipeOutput(recording_id="r", steps=[step])


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("अब इसमें हम तिल", "डाल देंगे", "sesame"),
        ("Then the cumin", "sprinkle it in", "cumin"),
        ("Then the black pepper", "add it", "black pepper"),
        ("Do not use coconut", "add it", None),
        ("Discard the rice", "add it", None),
        ("Remove the peel and now the ginger", "add it", "ginger"),
        ("We have rice", "add the milk", None),
        ("अब बादाम", "मत डालना", None),
        ("now the onion", "stir well", None),
    ],
)
def test_adjacent_speech(left, right, expected):
    result = recipe("Add it.")
    check_ingredient_uses(speech_recording(left, right), ClaimSet(claims=[claim()]), result)
    assert [i.name for i in result.ingredients] == ([expected] if expected else [])
    if expected:
        assert result.steps[0].ingredients[0].evidence_ids == ["S1", "S2"]
        assert result.steps[0].beginner_wording == f"Add the {expected}."


def test_mixture_and_unplaced_ingredient():
    result = recipe("Add 0.5 cups of yogurt.")
    for name in ["yogurt", "mint", "onion"]:
        result.ingredients.append(
            IngredientLine(batch_id=name, name=name, total=QUnknown(), display="", provenance="spoken")
        )
    result.steps[0].ingredients = [
        IngredientUse(batch_id="yogurt", name="yogurt", quantity=QUnknown(), display="", provenance="spoken")
    ]
    c = claim(arguments=[Argument(role="mixture", text="mint yogurt", normalized="mint yogurt")])
    check_ingredient_uses(speech_recording("prepare", "add mint yogurt"), ClaimSet(claims=[c]), result)
    assert result.steps[0].beginner_wording == "Add 0.5 cups of yogurt mixed with the mint."
    assert [u.name for u in result.steps[0].ingredients] == ["yogurt", "mint"]
    assert [issue.subject_id for issue in result.open_issues] == ["onion"]


@pytest.mark.parametrize(("start", "keep"), [(4, False), (21, True)])
def test_negative_measure_only_blocks_overlapping_quote(start, keep):
    amount = QQualitative(phrase="a pinch", sources=["S2"])
    positive = claim("season", quantity=amount)
    positive.sources = [SourceSpan(evidence_id="S2", char_start=start, char_end=38)]
    negative = claim(quantity=amount)
    negative.id = "refusal"
    negative.kind = "prohibition"
    negative.sources = [SourceSpan(evidence_id="S2", char_start=0, char_end=20)]
    m = Movement(id="m", role="use", amount=amount, batch_ref="pepper")
    action = Action(id="a", predicate="season", execution_status="observed", claim_ids=["c"], movements=[m])
    graph = ActionGraph(recording_id="r", actions=[action])
    guard_quantities(ClaimSet(claims=[positive, negative]), graph)
    assert (positive.quantity is not None) == keep
    assert (m.amount.kind == "qualitative") == keep
    assert negative.quantity == amount

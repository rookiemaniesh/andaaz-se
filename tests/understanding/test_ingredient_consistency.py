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


@pytest.mark.parametrize(
    ("phrase", "kind", "unit"),
    [
        ("1/2 कप के जैसा", "approximate", "cup"),
        ("लगभग आधा कप", "approximate", "cup"),
        ("About half a cup", "approximate", "cup"),
        ("around 300 ml", "approximate", "ml"),
        ("2 tbsp", "exact", "tbsp"),
        ("एक चम्मच के करीब", "household_count", "spoon"),
        ("दो से तीन चम्मच", "interval", "spoon"),
        ("इतना सा", "qualitative", None),
        ("one cup and two spoons", "qualitative", None),
        ("a little", "qualitative", None),
    ],
)
def test_recover_quoted_measure(phrase, kind, unit):
    amount = QQualitative(phrase=phrase, sources=["S2"])
    c = claim(quantity=amount)
    c.original_text = phrase
    m = Movement(id="m", role="use", amount=amount, batch_ref="stock")
    graph = ActionGraph(
        recording_id="r",
        actions=[
            Action(id="a", predicate="pour", execution_status="observed", claim_ids=["c"], movements=[m])
        ],
    )
    guard_quantities(ClaimSet(claims=[c]), graph)
    assert c.quantity.kind == kind
    assert getattr(c.quantity, "unit", None) == unit
    assert c.quantity == m.amount
    if unit == "cup":
        assert c.quantity.value == 0.5


def test_never_invent_a_measure_or_recover_a_prohibition():
    c = claim(quantity=QQualitative(phrase="2 cups", sources=["S2"]))
    c.original_text = "a little"
    guard_quantities(ClaimSet(claims=[c]), ActionGraph(recording_id="r"))
    assert c.quantity.kind == "qualitative"
    c.original_text = "do not add 2 cups"
    c.kind = "prohibition"
    guard_quantities(ClaimSet(claims=[c]), ActionGraph(recording_id="r"))
    assert c.quantity.kind == "qualitative"


@pytest.mark.parametrize(
    ("name", "gap", "expected"),
    [
        ("ये तिल है।", 500, "Add the sesame."),
        ("This is rice.", 500, "Add the rice."),
        ("This is not rice.", 500, None),
        ("This is rice or sesame.", 500, None),
        ("This is rice.", 4000, None),
    ],
)
def test_following_name(name, gap, expected):
    result = recipe("Add the ingredient (not named).")
    result.ingredients = [
        IngredientLine(batch_id=n, name=n, total=QUnknown(), display="", provenance="spoken")
        for n in ("rice", "sesame")
    ]
    recording = speech_recording("prepare", "add it", name, gap_ms=gap)
    recording.evidence[-1].speaker = "second"
    check_ingredient_uses(recording, ClaimSet(claims=[claim()]), result)
    step = result.steps[0]
    assert step.beginner_wording == (expected or "Check which ingredient the cook adds here.")
    if expected:
        assert step.ingredients[0].evidence_ids == ["S2", "S3"]


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("Mix the mint and yogurt", "Mix the mint with the yogurt. Add the mixture."),
        ("I have the mint yogurt", "Add the mint yogurt."),
        ("Do not mix yet", "Add the mint yogurt."),
    ],
)
def test_preparation_requires_an_explicit_cue(spoken, expected):
    result = recipe("Add the mint yogurt.")
    result.steps[0].original_wording[0].text = spoken
    result.ingredients = [
        IngredientLine(batch_id=n, name=n, total=QUnknown(), display="", provenance="spoken")
        for n in ("mint", "yogurt")
    ]
    c = claim(arguments=[Argument(role="mixture", text="mint yogurt", normalized="mint yogurt")])
    check_ingredient_uses(speech_recording("prepare", spoken), ClaimSet(claims=[c]), result)
    assert result.steps[0].beginner_wording == expected


def test_measured_mixture_marks_recovered_amount_actionable():
    result = recipe("Add the lemon water.")
    step = result.steps[0]
    step.original_wording[0].text = "Mix the lemon with about 250 ml water."
    result.ingredients = [
        IngredientLine(batch_id=n, name=n, total=QUnknown(), display="", provenance="spoken")
        for n in ("lemon", "water")
    ]
    c = claim(arguments=[Argument(role="mixture", text="lemon water", normalized="lemon water")])
    measure = claim(
        arguments=[Argument(role="ingredient", text="water", normalized="water")],
        quantity=QQualitative(phrase="about 250 ml", sources=["S2"]),
    )
    measure.id = "measure"
    measure.original_text = step.original_wording[0].text
    claims = ClaimSet(claims=[c, measure])
    guard_quantities(claims, ActionGraph(recording_id="r"))
    check_ingredient_uses(speech_recording("prepare", measure.original_text), claims, result)
    water = next(u for u in step.ingredients if u.name == "water")
    assert water.resolution.instructional_status == "actionable"
    assert water.resolution.absolute_measurement == "resolved"
    assert step.field_evidence["quantity:water"] == ["S2"]


@pytest.mark.parametrize(
    "cue, recover", [("Dissolve it", True), ("Do not dissolve it", False), ("Set it aside", False)]
)
def test_preparation_inside_mixture_span(cue, recover):
    result = recipe("Add the salt water.")
    step = result.steps[0]
    step.original_wording.append(OriginalWording(evidence_id="S4", text="Add salt water"))
    result.steps.append(
        RecipeStep(
            id="other",
            order=2,
            beginner_wording="Add the ingredient (not named).",
            original_wording=[OriginalWording(evidence_id="S3", text=cue)],
        )
    )
    result.ingredients = [
        IngredientLine(batch_id=n, name=n, total=QUnknown(), display="", provenance="spoken")
        for n in ("salt", "water")
    ]
    c = claim(arguments=[Argument(role="mixture", text="salt water", normalized="salt water")])
    check_ingredient_uses(
        speech_recording("prepare", "add it", cue, "Add salt water"), ClaimSet(claims=[c]), result
    )
    assert step.beginner_wording.startswith("Dissolve") == recover
    assert any(w.evidence_id == "S3" for w in step.original_wording) == recover
    assert result.steps[1].beginner_wording.startswith("Check")


def test_invalid_editor_use_cannot_survive_without_its_line():
    result = recipe("Add the also.")
    result.ingredients = [
        IngredientLine(batch_id="b", name="also", total=QUnknown(), display="", provenance="spoken")
    ]
    step = result.steps[0]
    step.ingredients = [
        IngredientUse(batch_id="b", name="also", quantity=QUnknown(), display="", provenance="spoken")
    ]
    step.field_evidence["quantity:b"] = ["S2"]
    check_ingredient_uses(speech_recording("prepare", "also"), ClaimSet(claims=[]), result)
    assert not result.ingredients and not step.ingredients
    assert "quantity:b" not in step.field_evidence
    assert step.unresolved and step.beginner_wording.startswith("Check")


@pytest.mark.parametrize(("text", "keep"), [("it", False), ("cumin", True)])
def test_measure_after_refusal_needs_an_owner(text, keep):
    negative = claim()
    negative.id = "refusal"
    negative.kind = "prohibition"
    negative.sources = [SourceSpan(evidence_id="S2", char_start=0, char_end=12)]
    amount = QQualitative(phrase="one pinch", sources=["S2"])
    positive = claim(
        "toast", quantity=amount, arguments=[Argument(role="ingredient", text=text, normalized="cumin")]
    )
    positive.sources = [SourceSpan(evidence_id="S2", char_start=13, char_end=35)]
    movement = Movement(id="m", role="use", amount=amount, batch_ref="cumin")
    graph = ActionGraph(
        recording_id="r",
        actions=[
            Action(
                id="a", predicate="toast", execution_status="observed", claim_ids=["c"], movements=[movement]
            )
        ],
    )
    guard_quantities(ClaimSet(claims=[positive, negative]), graph)
    assert (positive.quantity is not None) == keep
    assert (movement.amount.kind != "unknown") == keep


def test_linked_preparation_is_reused_before_transfer():
    result = recipe("Add the salt and water.")
    result.steps[0].original_wording[0].text = "Dissolve it and add the salt water."
    result.steps.append(
        RecipeStep(
            id="prep",
            order=2,
            beginner_wording="Dissolve the mixture.",
            action_ids=["p"],
            original_wording=[OriginalWording(evidence_id="S2", text="Dissolve it and add the salt water.")],
        )
    )
    result.ingredients = [
        IngredientLine(batch_id=n, name=n, total=QUnknown(), display="", provenance="spoken")
        for n in ("salt", "water")
    ]
    c = claim(arguments=[Argument(role="mixture", text="salt water", normalized="salt water")])
    check_ingredient_uses(
        speech_recording("prepare", "Dissolve it and add the salt water."), ClaimSet(claims=[c]), result
    )
    assert [s.beginner_wording for s in result.steps] == [
        "Dissolve the salt in the water.",
        "Add the mixture.",
    ]
    assert result.steps[0].action_ids == ["p"]
    assert [s.order for s in result.steps] == [1, 2]


def test_container_transfer_uses_supported_description_without_ingredient_line():
    result = recipe("Transfer the pan contents to the pot.")
    result.steps[0].ingredients = [
        IngredientUse(batch_id="b", name="pan contents", quantity=QUnknown(), display="", provenance="spoken")
    ]
    c = claim(
        arguments=[Argument(role="portion", text="contents of the bowl", normalized="contents of the bowl")]
    )
    check_ingredient_uses(
        speech_recording("prepare", "transfer the contents of the bowl"), ClaimSet(claims=[c]), result
    )
    assert not result.ingredients and not result.steps[0].ingredients
    assert result.steps[0].beginner_wording == "Transfer the contents of the bowl to the pot."


@pytest.mark.parametrize(
    ("cue", "expected"),
    [
        ("I dissolved it.", True),
        ("इसे अच्छे से घोल लें।", True),
        ("Do not dissolve it.", False),
        ("Should we dissolve it?", False),
        ("Dissolve sugar in water.", False),
        ("Mix the onion and oil.", False),
        ("If you want, dissolve it.", False),
        ("Set it aside.", False),
    ],
)
def test_graph_preparation_requires_affirmative_compatible_evidence(cue, expected):
    from andaaz.consistency import preparation_plans
    from andaaz.schemas import QExact

    rec = speech_recording("one cup milk", cue, "add the saffron milk")
    measure = claim(
        arguments=[Argument(role="ingredient", text="milk", normalized="milk")],
        quantity=QExact(value=1, unit="cup", sources=["S1"]),
    )
    measure.id = "m"
    measure.sources = [SourceSpan(evidence_id="S1")]
    mix = claim(arguments=[Argument(role="mixture", text="saffron milk", normalized="saffron milk")])
    mix.id = "x"
    mix.sources = [SourceSpan(evidence_id="S3")]
    spice = claim(arguments=[Argument(role="ingredient", text="saffron", normalized="saffron")])
    spice.id = "spice"
    spice.sources = [SourceSpan(evidence_id="S1")]
    cs = ClaimSet(claims=[measure, claim(), mix, spice])
    graph = ActionGraph(
        recording_id="r",
        actions=[Action(id="a", predicate="add", claim_ids=["m", "c", "x"], execution_status="observed")],
    )
    assert bool(preparation_plans(rec, cs, graph)) == expected
    rec.evidence[1].speaker = "second"
    assert not preparation_plans(rec, cs, graph)

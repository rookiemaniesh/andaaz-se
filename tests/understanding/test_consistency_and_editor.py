"""Short synthetic regressions for self-consistency extraction, video-time ordering, the verified
editor pass and ingredient-line amounts."""

from decimal import Decimal
from itertools import permutations
from types import SimpleNamespace

from andaaz.editor import dedupe_prohibitions, run_editor
from andaaz.extraction import XQuantity, _Built, convert_quantity, vote_claims
from andaaz.render import _said_amount, _time_order
from andaaz.schemas import (
    Action,
    ActionGraph,
    Argument,
    Claim,
    ClaimContext,
    ClaimKind,
    ClaimSet,
    Entity,
    IngredientLine,
    Modality,
    Movement,
    QHouseholdCount,
    QUnknown,
    RecipeOutput,
    RecipeStep,
    SourceSpan,
)
from tests.understanding.helpers import CannedClient, make_ctx, speech_recording


def _claim(
    cid,
    span,
    predicate,
    args,
    kind=ClaimKind.action_mention,
    modality=Modality.reported_completed,
    text="synthetic",
    quantity=None,
):
    return Claim(
        id=cid,
        sources=[SourceSpan(evidence_id=span)],
        original_text=text,
        context=ClaimContext.current_batch,
        kind=kind,
        modality=modality,
        predicate=predicate,
        arguments=[Argument(role=r, text=t, normalized=n) for r, t, n in args],
        quantity=quantity,
    )


def _built(c: Claim) -> _Built:
    return _Built(claim=c, local_id=c.id, corrects_local=None, sort_key=(c.sources[0].evidence_id,))


# ---- self-consistency voting ----------------------------------------------------------------------


def test_two_readings_out_of_three_keep_a_claim_and_vote_its_object():
    # "grind the seed": one reading attaches the wrong object; the other two say papaya
    papaya = _claim("a", "S3", "grind", [("ingredient", "papita", "papaya")])
    seed = _claim("b", "S3", "grind", [("ingredient", "beej", "seed")])
    kept, _ = vote_claims([[_built(seed)], [_built(papaya)], [_built(papaya.model_copy(deep=True))]])
    assert len(kept) == 1
    assert [a.normalized for a in kept[0].claim.arguments] == ["papaya"]


def test_a_claim_from_one_reading_is_dropped_unless_it_carries_a_number_rule_or_option():
    lone = _claim("a", "S1", "dissolve", [("mixture", "mixture", "mixture")])
    rule = _claim(
        "b",
        "S2",
        "add",
        [("ingredient", "chini", "sugar")],
        kind=ClaimKind.prohibition,
        modality=Modality.prohibited,
    )
    sugar = _claim(
        "c",
        "S4",
        "add",
        [("ingredient", "chini", "sugar")],
        kind=ClaimKind.instruction,
        modality=Modality.optional,
    )
    kept, diags = vote_claims([[_built(lone), _built(rule), _built(sugar)], [], []])
    assert {b.claim.id for b in kept} == {"b", "c"}  # optional sugar survives on one reading
    assert any(d.code == "extraction.vote_dropped" for d in diags)


def test_a_load_is_not_a_kitchen_measure():
    q, codes, _ = convert_quantity(
        XQuantity(kind="household_count", phrase="ek load", value=Decimal(1), unit="load"), ["S1"], "ek load"
    )
    assert q.kind == "qualitative" and "extraction.unit_not_a_measure" in codes
    q, _, _ = convert_quantity(
        XQuantity(kind="household_count", phrase="ek chammach", value=Decimal(1), unit="spoonful"),
        ["S1"],
        "ek chammach",
    )
    assert q.kind == "household_count"


# ---- video-time ordering ---------------------------------------------------------------------------


def test_steps_follow_video_time_and_coating_follows_shaping():
    ev = {f"S{i}": SimpleNamespace(start_ms=i * 1000) for i in range(1, 5)}
    claims = {
        "c1": _claim("c1", "S1", "grate", [("ingredient", "nariyal", "coconut")]),
        "c2": _claim("c2", "S2", "coat", [("ingredient", "nariyal", "coconut")]),
        "c3": _claim("c3", "S3", "shape", [("other", "laddoo", "balls")]),
        "c4": _claim("c4", "S4", "melt", [("ingredient", "gud", "jaggery")]),
    }
    acts = [  # the model's own display order is reversed; time must win
        Action(
            id=f"a{i}",
            predicate=claims[f"c{i}"].predicate,
            claim_ids=[f"c{i}"],
            execution_status="reported_completed",
            display_order=10 - i,
        )
        for i in (1, 2, 3, 4)
    ]
    order = [a.id for a in _time_order(acts, claims, ev)]
    assert order == ["a1", "a3", "a2", "a4"]


# ---- editor ----------------------------------------------------------------------------------------


def _editor_case(
    tmp_path,
    texts,
    step_claims,
    editor_reply,
    extra_claims=(),
    ingredients=("papaya",),
    statuses=None,
    raw_terms=None,
):
    rec = speech_recording(*[f"line {i}" for i in range(1, 8)])
    claims = [c for cs in step_claims for c in cs] + list(extra_claims)
    actions, steps = [], []
    for i, (text, cs) in enumerate(zip(texts, step_claims, strict=True), 1):
        status = (statuses or {}).get(i, "required")
        if status != "prohibited":
            actions.append(
                Action(
                    id=f"a{i}",
                    predicate="x",
                    claim_ids=[c.id for c in cs],
                    execution_status="reported_completed",
                )
            )
        steps.append(
            RecipeStep(
                id=f"t-01:step:{i}",
                order=i,
                beginner_wording=text,
                status=status,
                action_ids=[f"a{i}"] if status != "prohibited" else [],
                original_wording=[{"evidence_id": c.sources[0].evidence_id, "text": "x"} for c in cs],
            )
        )
    recipe = RecipeOutput(
        recording_id="t-01",
        steps=steps,
        ingredients=[
            IngredientLine(
                batch_id=f"b{i}",
                name=n,
                raw_terms=(raw_terms or {}).get(n, []),
                total=QUnknown(),
                display="?",
                provenance="spoken",
            )
            for i, n in enumerate(ingredients)
        ],
    )
    graph = ActionGraph(
        recording_id="t-01",
        actions=actions,
        entities=[Entity(id="b0", kind="ingredient_batch", label=ingredients[0])],
    )
    client = CannedClient({"render": [editor_reply]} if editor_reply is not None else {})
    diags = run_editor(make_ctx(tmp_path, client, "t-01"), rec, ClaimSet(claims=claims), graph, recipe)
    return recipe, {d.code: d for d in diags}, diags


def test_editor_fixes_the_verb_and_drops_a_repeated_rule(tmp_path):
    scoop = _claim("c1", "S1", "remove", [("ingredient", "beej", "seeds")], text="beej nikaal do")
    no1 = _claim("c2", "S2", "add", [("ingredient", "chini", "sugar")], kind=ClaimKind.prohibition)
    no2 = _claim("c3", "S5", "add", [("ingredient", "chini", "sugar")], kind=ClaimKind.prohibition)
    reply = {
        "steps": [
            {"text": "Scoop out the seeds and the soft middle.", "sources": ["D1"]},
            {"text": "Do not add sugar.", "sources": ["D2"]},
        ]
    }
    recipe, codes, _ = _editor_case(
        tmp_path,
        ["Peel the seeds and the soft middle.", "Do not add the sugar.", "Do not add the sugar."],
        [[scoop], [no1], [no2]],
        reply,
        statuses={2: "prohibited", 3: "prohibited"},
    )
    assert [s.beginner_wording for s in recipe.steps] == [
        "Scoop out the seeds and the soft middle.",
        "Do not add sugar.",
    ]
    assert "editor.duplicate_prohibition" in codes and recipe.steps[1].status == "prohibited"


def test_editor_never_drops_a_protected_amount_ghee_step_survives(tmp_path):
    ghee = _claim("c1", "S2", "add", [("ingredient", "ghee", "ghee")])
    melt = _claim("c2", "S1", "add", [("ingredient", "gud", "jaggery")])
    reply = {
        "steps": [{"text": "Add the jaggery.", "sources": ["D1"]}],
        "dropped": [{"id": "D2", "reason": "x"}],
    }
    recipe, codes, _ = _editor_case(
        tmp_path,
        ["Add the jaggery.", "Add about 1 spoonful of ghee (spoon size unknown)."],
        [[melt], [ghee]],
        reply,
        ingredients=("jaggery", "ghee"),
    )
    texts = [s.beginner_wording for s in recipe.steps]
    assert texts == ["Add the jaggery.", "Add about 1 spoonful of ghee (spoon size unknown)."]
    assert "editor.fallback" in codes


def test_editor_adds_the_jaggery_melt_only_when_a_claim_says_it(tmp_path):
    add = _claim("c1", "S1", "add", [("ingredient", "gud", "jaggery")])
    melted = _claim(
        "c9", "S2", "melt", [("ingredient", "gud", "jaggery")], text="gud pighla", kind=ClaimKind.outcome
    )
    shape = _claim("c2", "S3", "shape", [("other", "laddoo", "balls")])
    reply = {
        "steps": [
            {"text": "Add the jaggery.", "sources": ["D1"]},
            {"text": "Melt the jaggery.", "sources": ["c9"]},
            {"text": "Fry the cashews.", "sources": ["c9"]},  # unsupported: rejected
            {"text": "Shape the mixture into balls.", "sources": ["D2"]},
        ]
    }
    recipe, codes, diags = _editor_case(
        tmp_path,
        ["Add the jaggery.", "Shape the mixture into balls."],
        [[add], [shape]],
        reply,
        extra_claims=[melted],
        ingredients=("jaggery", "coconut"),
    )
    assert [s.beginner_wording for s in recipe.steps] == [
        "Add the jaggery.",
        "Melt the jaggery.",
        "Shape the mixture into balls.",
    ]
    assert recipe.steps[1].field_evidence["editor_claim"] == ["S2"]
    assert any(d.code == "editor.step_rejected" and "cashews" in d.message for d in diags)


def test_editor_rejects_new_amounts_ingredients_and_lost_prohibitions(tmp_path):
    a = _claim("c1", "S1", "grind", [("ingredient", "papita", "papaya")])
    b = _claim("c2", "S2", "add", [("ingredient", "paani", "water")], kind=ClaimKind.prohibition)
    reply = {
        "steps": [
            {"text": "Grind 2 cups of papaya with sugar.", "sources": ["D1"]},
            {"text": "Add water.", "sources": ["D2"]},
        ]
    }
    recipe, codes, _ = _editor_case(
        tmp_path, ["Grind the papaya.", "Do not add water."], [[a], [b]], reply, statuses={2: "prohibited"}
    )
    assert [s.beginner_wording for s in recipe.steps] == ["Grind the papaya.", "Do not add water."]
    assert "editor.step_rejected" in codes


def test_without_a_model_the_drafts_stand_and_rules_are_deduplicated(tmp_path):
    c = _claim("c1", "S1", "add", [("ingredient", "chini", "sugar")], kind=ClaimKind.prohibition)
    recipe, codes, _ = _editor_case(
        tmp_path,
        ["Do not add sugar.", "Do not add the sugar."],
        [[c], [c.model_copy(update={"id": "c2"})]],
        None,
        statuses={1: "prohibited", 2: "prohibited"},
    )
    assert [s.beginner_wording for s in recipe.steps] == ["Do not add sugar."]
    assert "editor.failed" in codes


def test_dedupe_ignores_rules_with_amounts():
    d = [
        SimpleNamespace(did="D1", masked="Do not add [[Q1]] sugar.", negated=True, holders={"[[Q1]]": "2"}),
        SimpleNamespace(did="D2", masked="Do not add [[Q2]] sugar.", negated=True, holders={"[[Q2]]": "3"}),
    ]
    keep, gone = dedupe_prohibitions(d)
    assert len(keep) == 2 and not gone


# ---- ingredient-line amounts -----------------------------------------------------------------------


def test_the_spoken_amount_reaches_the_ingredient_line():
    q = QHouseholdCount(value=Decimal(1), unit="spoonful", qualifier="about", sources=["S1"])
    ghee = _claim("c1", "S1", "add", [("ingredient", "ghee", "ghee")], quantity=q)
    other = _claim("c2", "S2", "add", [("ingredient", "gud", "jaggery")])
    assert _said_amount(["ghee"], [ghee, other], set()) == q
    assert _said_amount(["jaggery"], [ghee, other], set()) is None


def test_editor_may_swap_neighbours_but_not_coat_before_shaping(tmp_path):
    cs = [_claim(f"c{i}", f"S{i}", "x", [("ingredient", "nariyal", "coconut")]) for i in range(1, 5)]
    reply = {
        "steps": [
            {"text": "Crush the coconut.", "sources": ["D2"]},
            {"text": "Add the coconut.", "sources": ["D1"]},
            {"text": "Roll the balls in the coconut.", "sources": ["D4"]},
            {"text": "Shape the mixture into balls.", "sources": ["D3"]},
        ]
    }
    recipe, codes, _ = _editor_case(
        tmp_path,
        [
            "Add the coconut.",
            "Crush the coconut.",
            "Shape the mixture into balls.",
            "Roll the balls in the coconut.",
        ],
        [[c] for c in cs],
        reply,
        ingredients=("coconut",),
    )
    assert [s.beginner_wording for s in recipe.steps] == [
        "Crush the coconut.",
        "Add the coconut.",
        "Shape the mixture into balls.",
        "Roll the balls in the coconut.",
    ]
    assert "editor.reordered" in codes


def test_where_something_sits_is_not_an_ingredient_name():
    from andaaz.curation import is_participle

    assert is_participle("stuck in jar") and is_participle("left in the pan")
    assert not is_participle("rice flour") and not is_participle("custard powder milk")


def test_a_place_phrase_is_not_a_step_object():
    from andaaz.render import _tidy_objects

    assert _tidy_objects(["the stuck in jar", "the sugar"]) == ["the sugar"]


# ---- round 4: neighbours, pronouns, melting, empty amounts -------------------------------------------


def test_neighbouring_same_verb_steps_merge_with_the_editor_off(tmp_path):
    cs = [_claim(f"c{i}", f"S{i}", "cook", [("mixture", "mixture", "mixture")]) for i in range(1, 6)]
    recipe, codes, _ = _editor_case(
        tmp_path,
        [
            "Cook the mixture.",
            "Cook down the mixture.",
            "Cook the mixture until it thickens.",
            "Add the coconut.",
            "Add the coconut.",
        ],
        [[c] for c in cs],
        None,
        ingredients=("coconut",),
    )
    assert [s.beginner_wording for s in recipe.steps] == [
        "Cook down the mixture.",
        "Cook the mixture until it thickens.",
        "Add the coconut.",
        "Add the coconut.",
    ]
    assert set(recipe.steps[0].action_ids) == {"a1", "a2"} and "editor.adjacent_merged" in codes


def test_melt_it_reads_as_the_cited_ingredient(tmp_path):
    add = _claim("c1", "S1", "add", [("ingredient", "gud", "jaggery"), ("ingredient", "nariyal", "coconut")])
    reply = {"steps": [{"text": "Add the coconut to the jaggery and melt it.", "sources": ["D1"]}]}
    recipe, codes, _ = _editor_case(
        tmp_path, ["Add the coconut and the jaggery."], [[add]], reply, ingredients=("coconut", "jaggery")
    )
    assert recipe.steps[0].beginner_wording == "Add the coconut to the jaggery and melt the jaggery."
    assert "editor.pronoun_resolved" in codes


def test_a_melt_step_comes_from_the_cooks_words_only(tmp_path):
    add = _claim("c1", "S1", "add", [("ingredient", "gud", "jaggery")])
    melted = _claim("c9", "S2", "cook", [], text="गुड़ पिघल गया", kind=ClaimKind.outcome)
    shape = _claim("c2", "S3", "shape", [("other", "laddoo", "balls")])
    texts = ["Add the jaggery.", "Shape the mixture into balls."]
    recipe, codes, _ = _editor_case(
        tmp_path,
        texts,
        [[add], [shape]],
        None,
        extra_claims=[melted],
        ingredients=("jaggery", "coconut"),
        raw_terms={"jaggery": ["गुड़"]},
    )
    assert [s.beginner_wording for s in recipe.steps] == [
        "Add the jaggery.",
        "Melt the jaggery.",
        "Shape the mixture into balls.",
    ]
    assert recipe.steps[1].field_evidence["editor_claim"] == ["S2"]
    recipe, codes, _ = _editor_case(
        tmp_path, texts, [[add], [shape]], None, ingredients=("jaggery", "coconut")
    )
    assert "Melt the jaggery." not in [s.beginner_wording for s in recipe.steps]


def test_resolution_prefers_the_reading_that_places_more_real_claims():
    from andaaz.resolution import RGraph, ROccurrence, choose_reading

    def occ(lid, *cids):
        return ROccurrence(
            local_id=lid, predicate="x", claim_ids=list(cids), execution_status="reported_completed"
        )

    greedy = RGraph(occurrences=[occ("o1", "c1"), occ("o2", "c2", "ghost")])
    other = RGraph(occurrences=[occ("o1", "c1"), occ("o2", "c2"), occ("o3", "c3")])
    graph, agreed, total = choose_reading([greedy, other], {"c1", "c2", "c3"})
    assert graph is other and (agreed, total) == (2, 3)
    assert choose_reading([greedy, greedy.model_copy()], {"c1", "c2"})[0] is greedy  # tie: the greedy one


def test_a_bracketed_note_stays_on_its_word(tmp_path):
    c = _claim("c1", "S1", "add", [("ingredient", "chini", "sugar")])
    reply = {"steps": [{"text": "Add [[Q1]] of sugar.", "sources": ["D1"]}]}
    recipe, codes, _ = _editor_case(
        tmp_path, ["Add the sugar (“हल्का सा”; amount not specified)."], [[c]], reply, ingredients=("sugar",)
    )
    assert recipe.steps[0].beginner_wording == "Add the sugar (“हल्का सा”; amount not specified)."


def test_removed_parts_stay_out_of_graph_and_speech_ingredients():
    from andaaz.curation import curate
    from andaaz.render import _spoken_ingredients
    from andaaz.schemas import Entity

    for parent, part in [("mango", "mango pit"), ("apple", "apple peel"), ("melon", "melon seeds")]:
        entities = [Entity(id=k, label=v, kind="ingredient_batch") for k, v in [("a", parent), ("b", part)]]
        action = Action(id="rm", predicate="remove", execution_status="observed", input_entity_ids=["a", "b"])
        out = curate([action], entities, set(), lambda *args: None)
        assert [e.label for e in out if e.kind == "ingredient_batch"] == [parent]
        claim = _claim("c", "S1", "remove", [("ingredient", parent, parent), ("ingredient", part, part)])
        assert [name for name, _ in _spoken_ingredients([claim], set())] == [parent]


def test_discard_only_works_without_a_known_part_name():
    from andaaz.curation import curate
    from andaaz.render import _spoken_ingredients
    from andaaz.schemas import Entity

    item = Entity(id="liquid", label="soaking liquid", kind="portion")
    action = Action(id="rm", predicate="discard", execution_status="observed", input_entity_ids=[item.id])
    claim = _claim("c", "S1", "discard", [("ingredient", "भिगोने का पानी", item.label)])
    assert curate([action], [item], set(), print)[0].kind == "material_version"
    assert _spoken_ingredients([claim], set()) == []


def test_use_before_removal_and_explicit_reuse_survive():
    from andaaz.curation import curate
    from andaaz.render import _spoken_ingredients
    from andaaz.resolution import _no_reuse_after_removal
    from andaaz.schemas import Entity

    for name, verbs in [("bay leaf", ["add", "remove"]), ("seeds", ["remove", "add"])]:
        entity = Entity(id="food", label=name, kind="ingredient_batch")
        claims = {v: _claim(v, "S1", v, [("ingredient", name, name)]) for v in verbs}
        actions = [
            Action(id=v, predicate=v, execution_status="observed", input_entity_ids=["food"], claim_ids=[v])
            for v in verbs
        ]
        _no_reuse_after_removal(actions, {"food": entity}, verbs.index, print, claims)
        assert actions[1].input_entity_ids == ["food"]
        assert curate(actions, [entity], set(), print)[0].kind == "ingredient_batch"
        assert _spoken_ingredients(list(claims.values()), set()) == [(name, claims["add"])]


def test_a_removed_part_is_not_ground_later(tmp_path):
    cs = [_claim(f"c{i}", f"S{i}", "x", [("ingredient", "papita", "papaya")]) for i in (1, 2)]
    recipe, codes, _ = _editor_case(
        tmp_path,
        ["Scoop out the seeds and the soft middle of the papaya.", "Grind the papaya seed."],
        [[c] for c in cs],
        None,
    )
    assert recipe.steps[1].beginner_wording == "Grind the papaya."


def test_a_count_of_loads_is_no_amount():
    from andaaz.resolution import harden_graph

    act = Action(
        id="a1",
        predicate="add",
        execution_status="observed",
        movements=[
            Movement(
                id="m1", batch_ref="b", amount=QHouseholdCount(value=Decimal(1), unit="load"), role="use"
            )
        ],
    )
    harden_graph(
        "t-01", [act], [Entity(id="b", kind="ingredient_batch", label="papaya")], {}, {}, lambda *a, **k: None
    )
    assert act.movements[0].amount.kind == "unknown"


def test_a_late_melt_claim_still_melts_before_first_use_and_joins_it(tmp_path):
    grate = _claim("c1", "S1", "grate", [("ingredient", "nariyal", "coconut")])
    mix = _claim("c2", "S2", "add", [("ingredient", "nariyal", "coconut"), ("destination", "gud", "jaggery")])
    shape = _claim("c3", "S3", "shape", [("other", "laddoo", "balls")])
    melted = _claim("c9", "S7", "melt", [("ingredient", "gud", "jaggery")], text="गुड़ पिघल गया")  # said last
    recipe, codes, _ = _editor_case(
        tmp_path,
        [
            "Grate the coconut.",
            "Add the coconut to the jaggery and stir until it becomes firm.",
            "Shape the mixture into balls.",
        ],
        [[grate], [mix], [shape]],
        None,
        extra_claims=[melted],
        ingredients=("coconut", "jaggery"),
    )
    assert [s.beginner_wording for s in recipe.steps] == [
        "Grate the coconut.",
        "Melt the jaggery, then add the coconut to the jaggery and stir until it becomes firm.",
        "Shape the mixture into balls.",
    ]
    assert "S7" in recipe.steps[1].field_evidence["editor_claim"]


def test_optional_reads_first_and_vague_steps_are_named_or_dropped(tmp_path):
    from andaaz.editor import optional_first

    assert optional_first("Add the rice flour (“थोड़ा सा”; amount not specified) (optional).") == (
        "Optionally, add the rice flour (“थोड़ा सा”; amount not specified)."
    )
    cs = [_claim(f"c{i}", f"S{i}", "x", [("ingredient", "papita", "papaya")]) for i in range(1, 8)]
    recipe, _, _ = _editor_case(
        tmp_path,
        [
            "Put everything.",
            "Grind the papaya.",
            "Crush the cardamom powder.",
            "Add the contents of the jar.",
            "Add the cardamom powder.",
            "Add the milk to the papaya.",
            "Cook the mixture.",
        ],
        [[c] for c in cs],
        None,
        ingredients=("papaya", "milk", "cardamom powder"),
    )
    assert [s.beginner_wording for s in recipe.steps] == [
        "Grind the papaya.",
        "Crush the cardamom.",
        "Transfer the ground papaya to the pan.",
        "Add the crushed cardamom.",
        "Add the milk to the mixture.",
        "Cook the mixture.",
    ]


def test_the_editor_cannot_invent_a_stop_condition(tmp_path):
    c = _claim("c1", "S1", "add", [("ingredient", "nariyal", "coconut"), ("destination", "gud", "jaggery")])
    reply = {"steps": [{"text": "Add the coconut to the jaggery and cook until melted.", "sources": ["D1"]}]}
    recipe, codes, _ = _editor_case(
        tmp_path, ["Add the coconut to the jaggery."], [[c]], reply, ingredients=("coconut", "jaggery")
    )
    assert recipe.steps[0].beginner_wording == "Add the coconut to the jaggery."
    assert "editor.condition_removed" in codes


def test_melted_as_an_adjective_still_gets_the_melt_step(tmp_path):
    mix = _claim("c1", "S2", "add", [("ingredient", "nariyal", "coconut"), ("destination", "gud", "jaggery")])
    melted = _claim("c9", "S1", "melt", [("ingredient", "gud", "jaggery")], text="गुड़ पिघला")
    recipe, _, _ = _editor_case(
        tmp_path,
        ["Add the coconut to the melted jaggery."],
        [[mix]],
        None,
        extra_claims=[melted],
        ingredients=("coconut", "jaggery"),
    )
    assert [s.beginner_wording for s in recipe.steps] == [
        "Melt the jaggery, then add the coconut to the melted jaggery."
    ]


def test_a_melt_claim_from_one_reading_is_kept():
    melt = _claim("m", "S3", "melt", [("ingredient", "gud", "jaggery")], text="गुड़ पिघल गया")
    kept, _ = vote_claims([[_built(melt)], [], []])
    assert [b.claim.id for b in kept] == ["m"]


def test_an_unnamed_step_is_named_from_the_video(monkeypatch):
    import andaaz.video.ingest as ingest
    import andaaz.video.inspect as inspect
    from andaaz.schemas import FrameSupport, ObservationEvidence
    from andaaz.visual_steps import resolve_vague_steps

    def seen(desc, cands):
        return ObservationEvidence(
            id=f"O-{len(desc)}",
            start_ms=4000,
            end_ms=5000,
            origin="inspection",
            material_description=desc,
            ingredient_candidates=cands,
            phase="transfer",
            visibility="clear",
            support=[FrameSupport(frame_id="F004500", pts_ms=4500, claim="pouring")],
        )

    answers = iter([[seen("white powder", ["cardamom powder"])], [seen("yellow chunks", ["mango"])]])
    monkeypatch.setattr(inspect, "inspect_interval", lambda *a, **k: next(answers))
    monkeypatch.setattr(ingest, "source_path", lambda *a, **k: "/dev/null")
    rec = speech_recording("a", "b", "c")
    recipe = RecipeOutput(
        recording_id="t-01",
        ingredients=[
            IngredientLine(
                batch_id="b", name="cardamom powder", total=QUnknown(), display="", provenance="spoken"
            )
        ],
        steps=[
            RecipeStep(
                id="t-01:step:1",
                order=1,
                beginner_wording="Add the ingredient (not named).",
                original_wording=[{"evidence_id": "S2", "text": "x"}],
            ),
            RecipeStep(
                id="t-01:step:2",
                order=2,
                beginner_wording="Add the yellow chunks (unnamed in narration).",
                original_wording=[{"evidence_id": "S3", "text": "x"}],
            ),
        ],
    )
    ctx = SimpleNamespace(offline=False, model=object())
    diags = resolve_vague_steps(
        ctx, rec, recipe, manifest=SimpleNamespace(duration_ms=60000), index=SimpleNamespace(frames=[1])
    )
    assert recipe.steps[0].beginner_wording == "Add the cardamom powder."  # spoken and seen
    assert recipe.steps[0].milestones[0].frame_id == "F004500"
    # "mango" was never said: described, not named
    assert recipe.steps[1].beginner_wording == "Add the yellow chunks (not named by the cook)."
    assert diags[-1].message.startswith("asked 2, named 1, appearance 1, unresolved 0")


# ---- round 6: spoken names for looks, folded additions, steady step counts ------------------------------


def _frame_answers(monkeypatch, *answers):
    import andaaz.video.ingest as ingest
    import andaaz.video.inspect as inspect
    from andaaz.schemas import FrameSupport, ObservationEvidence

    obs = [
        [
            ObservationEvidence(
                id=f"O-{n}",
                start_ms=4000,
                end_ms=5000,
                origin="inspection",
                material_description=desc,
                ingredient_candidates=cands,
                phase="transfer",
                visibility="clear",
                support=[FrameSupport(frame_id="F004500", pts_ms=4500, claim="pouring")],
            )
        ]
        for n, (desc, cands) in enumerate(answers)
    ]
    it = iter(obs)
    monkeypatch.setattr(inspect, "inspect_interval", lambda *a, **k: next(it))
    monkeypatch.setattr(ingest, "source_path", lambda *a, **k: "/dev/null")


def _look_case(
    monkeypatch,
    ingredients,
    others,
    answer,
    vague="Put the yellow fruit (unnamed in narration) into the jar.",
):
    """``others``: (wording, evidence id) of the steps around the unnamed one, which cites S5."""
    from andaaz.visual_steps import resolve_vague_steps

    _frame_answers(monkeypatch, answer)
    rec = speech_recording(*[f"line {i}" for i in range(1, 31)])
    steps = [
        RecipeStep(
            id=f"t-01:step:{i}",
            order=i,
            beginner_wording=w,
            original_wording=[{"evidence_id": ev, "text": "x"}],
        )
        for i, (w, ev) in enumerate([*others, (vague, "S5")], 1)
    ]
    recipe = RecipeOutput(
        recording_id="t-01",
        steps=steps,
        ingredients=[
            IngredientLine(batch_id=n, name=n, total=QUnknown(), display="", provenance="spoken")
            for n in ingredients
        ],
    )
    diags = resolve_vague_steps(
        SimpleNamespace(offline=False, model=object()),
        rec,
        recipe,
        manifest=SimpleNamespace(duration_ms=120000),
        index=SimpleNamespace(frames=[1]),
    )
    return recipe.steps[-1], diags


def test_a_look_that_fits_the_one_ingredient_handled_here_gets_the_spoken_name(monkeypatch):
    step, diags = _look_case(
        monkeypatch, ["papaya", "milk"], [("Take the papaya.", "S4")], ("yellow fruit, likely a mango", [])
    )
    assert step.beginner_wording == "Put the papaya into the jar."  # said by the cook, seen in the frame
    assert step.field_evidence["object"] == ["O-0"] and step.milestones[0].label == "Seen: the papaya"
    assert diags[-1].message.startswith("asked 1, named 1, appearance 0")


def test_a_look_stays_a_look_when_it_is_ambiguous_far_away_or_does_not_fit(monkeypatch):
    look = "Put the yellow fruit (not named by the cook) into the jar."
    both = [("Take the papaya.", "S4"), ("Take the mango.", "S6")]
    step, _ = _look_case(monkeypatch, ["papaya", "mango"], both, ("yellow fruit", []))
    assert step.beginner_wording == look  # two fruits fit: no guess
    step, _ = _look_case(monkeypatch, ["papaya"], [("Take the papaya.", "S25")], ("yellow fruit", []))
    assert step.beginner_wording == look  # the papaya is handled a minute later
    step, _ = _look_case(monkeypatch, ["papaya", "milk"], [("Take the papaya.", "S4")], ("white powder", []))
    assert "papaya" not in step.beginner_wording  # a white powder is not the papaya


def test_an_addition_between_two_cooks_folds_into_one_step(tmp_path):
    cs = [_claim(f"c{i}", f"S{i}", "cook", [("mixture", "mixture", "mixture")]) for i in range(1, 4)]
    recipe, codes, _ = _editor_case(
        tmp_path,
        [
            "Cook the mixture.",
            "Add the rice flour (“थोड़ा सा”; amount not specified).",
            "Cook down the mixture.",
        ],
        [[c] for c in cs],
        None,
        ingredients=("rice flour",),
    )
    assert [s.beginner_wording for s in recipe.steps] == [
        "Add the rice flour (“थोड़ा सा”; amount not specified) and keep cooking down the mixture."
    ]
    assert set(recipe.steps[0].action_ids) == {"a1", "a2", "a3"} and "editor.addition_folded" in codes
    assert {w.evidence_id for w in recipe.steps[0].original_wording} == {"S1", "S2", "S3"}  # still the cook's


def test_no_fold_across_a_rule_a_new_stop_condition_or_another_pan(tmp_path):
    def run(texts, statuses=None, ingredients=("rice flour", "sugar")):
        cs = [_claim(f"c{i}", f"S{i}", "cook", [("mixture", "mixture", "mixture")]) for i in range(1, 4)]
        recipe, codes, _ = _editor_case(
            tmp_path, texts, [[c] for c in cs], None, ingredients=ingredients, statuses=statuses
        )
        return [s.beginner_wording for s in recipe.steps], codes

    got, codes = run(["Cook the mixture.", "Do not add the sugar.", "Cook the mixture."], {2: "prohibited"})
    assert len(got) == 3 and "editor.addition_folded" not in codes  # a prohibition in between
    got, codes = run(["Cook the mixture.", "Add the rice flour.", "Cook the mixture until it thickens."])
    assert len(got) == 3 and "editor.addition_folded" not in codes  # a new stop condition
    got, codes = run(["Cook the mixture.", "Add the rice flour to the other pan.", "Cook the mixture."])
    assert len(got) == 3 and "editor.addition_folded" not in codes  # a change of pan
    got, codes = run(["Cook the mixture.", "Add the rice flour (optional).", "Cook the mixture."])
    assert len(got) == 3 and "editor.addition_folded" not in codes  # an optional addition stays visible
    got, codes = run(["Cook the mixture.", "Add the rice flour.", "Stir the mixture."])
    assert len(got) == 3  # a different verb is a different step


def _papaya_with_camera_steps(tmp_path, extra: dict[int, str]):
    """The recorded papaya recipe with camera-only steps (no cited speech) slipped in before the given
    positions: the run-to-run noise of live readings, replayed deterministically."""
    from tests.understanding.helpers import load_json

    recipe = RecipeOutput.model_validate(
        load_json("papaya-01", "recipe.json"), context={"trusted_artifact": True}
    )
    steps = []
    for i, s in enumerate(recipe.steps):
        if i in extra:
            steps.append(RecipeStep(id="x", order=0, beginner_wording=extra[i]))
        steps.append(s)
    for n, s in enumerate(steps, 1):
        s.id, s.order = f"papaya-01:step:{n}", n
    recipe.steps = steps
    graph = ActionGraph(recording_id="papaya-01", actions=[])
    diags = run_editor(
        make_ctx(tmp_path, None, "papaya-01"),
        speech_recording(recording_id="papaya-01"),
        ClaimSet(claims=[]),
        graph,
        recipe,
    )
    return [s.beginner_wording for s in recipe.steps], {d.code for d in diags}


def test_camera_only_steps_do_not_change_the_papaya_step_count(tmp_path):
    base, _ = _papaya_with_camera_steps(tmp_path, {})
    assert len(base) == 13 and base[0] == "Take the papaya."
    noise = {
        2: "Stir the yellow mixture.",
        5: "Add the white powder.",
        8: "Scrape the pan.",
        10: "Stir the mixture.",
    }
    for k in range(1, 5):
        got, codes = _papaya_with_camera_steps(tmp_path, dict(list(noise.items())[:k]))
        assert got == base and "editor.camera_only_dropped" in codes  # 13, 14, 15, 16 drafts → always 13


def test_a_camera_only_step_stays_when_joined_to_a_claim_or_when_nothing_is_spoken(tmp_path):
    said = _claim("c1", "S1", "add", [("ingredient", "chini", "sugar")])
    seen = RecipeStep(id="t-01:step:2", order=2, beginner_wording="Stir the mixture.")
    recipe, codes, _ = _editor_case(tmp_path, ["Add the sugar."], [[said]], None, ingredients=("sugar",))
    assert [s.beginner_wording for s in recipe.steps] == ["Add the sugar."]
    # only the camera: kept, a recipe made of nothing else would be empty
    recipe.steps = [seen]
    diags = run_editor(
        make_ctx(tmp_path, None, "t-01"),
        speech_recording("x"),
        ClaimSet(claims=[]),
        ActionGraph(recording_id="t-01"),
        recipe,
    )
    assert [s.beginner_wording for s in recipe.steps] == ["Stir the mixture."]
    assert not [d for d in diags if d.code == "editor.camera_only_dropped"]
    # an accepted edit that joins the camera step to a spoken claim keeps it
    reply = {"steps": [{"text": "Add the sugar and stir the mixture.", "sources": ["D1", "D2"]}]}
    recipe, codes, _ = _editor_case(
        tmp_path, ["Add the sugar.", "Stir the mixture."], [[said], []], reply, ingredients=("sugar",)
    )
    assert [s.beginner_wording for s in recipe.steps] == ["Add the sugar and stir the mixture."]


def test_readings_that_differ_only_by_a_camera_only_step_settle_on_the_spoken_one():
    from andaaz.resolution import RGraph, ROccurrence, choose_reading

    def occ(lid, *cids):
        return ROccurrence(local_id=lid, predicate="x", claim_ids=list(cids), execution_status="observed")

    plain = RGraph(occurrences=[occ("o1", "c1"), occ("o2", "c2")])
    noisy = RGraph(occurrences=[occ("o1", "c1"), occ("v1"), occ("o2", "c2"), occ("v2")])
    for readings in ([noisy, plain], [plain, noisy]):
        assert choose_reading(readings, {"c1", "c2"})[0] is plain


def test_identity_votes_are_independent_of_order_and_do_not_change_input():
    for labels, expected in [(("salt", "pepper", "mint"), []), (("salt", "mint", "mint"), ["mint"])]:
        samples = [
            [_built(_claim(str(i), "S1", "add", [("ingredient", "word", name)]))]
            for i, name in enumerate(labels)
        ]
        for order in permutations(samples):
            kept, _ = vote_claims(list(order))
            assert len(kept) == 1
            action = kept[0].claim
            assert action.predicate == "add"
            assert [a.normalized for a in action.arguments] == expected
            if not expected:
                assert sorted(action.uncertainty.competing_meanings) == sorted(labels)
        assert tuple(s[0].claim.arguments[0].normalized for s in samples) == labels


def test_two_actions_on_one_food_survive_reversed_mentions():
    def action(verb):
        return _built(_claim(verb, "S1", verb, [("ingredient", "mint", "mint")]))

    kept, _ = vote_claims([[action("chop"), action("add")], [action("add"), action("chop")], []])
    assert sorted(b.claim.predicate for b in kept) == ["add", "chop"]


def test_grammatical_fragments_cannot_become_ingredients_or_aliases():
    from andaaz.referring import ingredient_name
    from andaaz.resolution import _claim_ingredients

    for text in ("भी", "also", "it", "इतना सा", "bhi"):
        c = _claim("c", "S1", "add", [("ingredient", text, "milk")])
        assert ingredient_name(c.arguments[0]) is None
        assert _claim_ingredients(c) == []
    for text in ("कोकम", "moringa", "black garlic"):
        assert ingredient_name(Argument(role="ingredient", text=text)) == text


def test_preparation_requires_same_food_and_earlier_speech():
    from andaaz.editor import _ground_actions, _Item

    use = _Item("Add the onion.", [], [_claim("use", "S2", "add", [("ingredient", "onion", "onion")])], True)
    for food, time, reorder in [("onion", 1, True), ("garlic", 1, False), ("onion", 3, False)]:
        prep = _Item(
            f"Slice the {food}.", [], [_claim("prep", "S1", "slice", [("ingredient", food, food)])], True
        )
        result = _ground_actions([use, prep], {"prep": time, "use": 2})
        assert (result[0] is prep) == reorder


def test_description_alone_cannot_support_an_unnamed_addition():
    from andaaz.editor import _ground_actions, _Item

    outcome = _claim("end", "S2", None, [], kind=ClaimKind.outcome)
    add = _claim("add", "S1", "add", [])
    items = [_Item("Add the ingredient (not named).", [], [c], False) for c in (add, outcome)]
    assert _ground_actions(items, {"end": 2, "add": 1}) == [items[0]]


def test_editor_preserves_preparation_across_merge_and_drop(tmp_path):
    prep = _claim("prep", "S1", "roast", [("ingredient", "cumin", "cumin")])
    grind = _claim("grind", "S2", "grind", [("ingredient", "cumin", "cumin")])
    drafts = ["Roast the cumin.", "Grind the cumin."]
    for reply in [
        {"steps": [{"text": "Grind the cumin.", "sources": ["D1", "D2"]}]},
        {
            "steps": [{"text": "Grind the cumin.", "sources": ["D2"]}],
            "dropped": [{"id": "D1", "reason": "duplicate"}],
        },
    ]:
        recipe, _, _ = _editor_case(tmp_path, drafts, [[prep], [grind]], reply, ingredients=("cumin",))
        assert [s.beginner_wording for s in recipe.steps] == drafts
    combined = "Toast and grind the cumin."
    recipe, _, _ = _editor_case(
        tmp_path,
        drafts,
        [[prep], [grind]],
        {"steps": [{"text": combined, "sources": ["D1", "D2"]}]},
        ingredients=("cumin",),
    )
    assert len(recipe.steps) == 1 and "grind" in recipe.steps[0].beginner_wording


def test_editor_preserves_reduction(tmp_path):
    dry = _claim("dry", "S1", "dry", [])
    cook = _claim("cook", "S2", "cook", [])
    recipe, _, _ = _editor_case(
        tmp_path,
        ["Cook down the mixture.", "Cook the mixture."],
        [[dry], [cook]],
        {"steps": [{"text": "Cook the mixture.", "sources": ["D1", "D2"]}]},
    )
    assert [s.beginner_wording for s in recipe.steps] == ["Cook down the mixture."]


def test_complementary_reading_is_only_a_hint():
    from andaaz.extraction import _preparation_candidates

    samples = [
        [_built(_claim(str(i), "S1", verb, [], text="Add it and whisk the mixture."))]
        for i, verb in enumerate(["add", "add", "mix"])
    ]
    for order in permutations(samples):
        kept, _ = vote_claims(list(order))
        assert [b.claim.predicate for b in kept] == ["add"]
        assert _preparation_candidates(order, kept) == {"S1": "mix"}
    samples[-1][0].claim.original_text = "Do not whisk it."
    assert not _preparation_candidates(samples, kept)


def test_editor_respects_transfer_identity_direction_and_polarity(tmp_path):
    for start, changed in [
        ("Add the salt.", "Add the sugar."),
        ("Add the salt.", "Add the salt and sugar."),
        ("Add the salt.", "Do not add the salt."),
        ("Pour the milk into the red bowl.", "Pour the milk into the red pan."),
    ]:
        food = "salt" if "salt" in start else "milk"
        c = _claim("a", "S1", start.split()[0].lower(), [("ingredient", food, food)])
        result, _, _ = _editor_case(
            tmp_path,
            [start],
            [[c]],
            {"steps": [{"text": changed, "sources": ["D1"]}]},
            ingredients=("salt", "sugar", "milk"),
        )
        assert result.steps[0].beginner_wording == start
    transfers = [_claim(str(i), f"S{i}", "pour", [("ingredient", "milk", "milk")]) for i in (1, 2)]
    drafts = ["Pour the milk into the bowl.", "Pour the milk into the pot."]
    result, _, _ = _editor_case(
        tmp_path,
        drafts,
        [[c] for c in transfers],
        {"steps": [{"text": drafts[1], "sources": ["D1", "D2"]}]},
        ingredients=("milk",),
    )
    assert [s.beginner_wording for s in result.steps] == drafts


def test_editor_cannot_drop_implied_transfer_to_named_vessel(tmp_path):
    add = _claim("add", "S1", "put", [("ingredient", "rice", "rice"), ("destination", "bowl", "bowl")])
    recipe, _, _ = _editor_case(
        tmp_path,
        ["Put the rice into the bowl."],
        [[add]],
        {"steps": [], "dropped": [{"id": "D1", "reason": "implied"}]},
        ingredients=("rice",),
    )
    assert [s.beginner_wording for s in recipe.steps] == ["Put the rice into the bowl."]

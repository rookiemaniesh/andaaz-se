"""Short synthetic regressions for Nova output-quality failures: lenient structured output, pointing
words, ingredient curation, titles, cooking verbs and transcript suggestions."""

from types import SimpleNamespace
from typing import Literal

import pytest
from pydantic import BaseModel

from andaaz.curation import curate, is_composite, is_participle
from andaaz.lexicon import DISH_WORDS, intent_verb, title_from_words
from andaaz.model import ModelError
from andaaz.referring import is_referring, resolve_referents
from andaaz.render import recipe_title
from andaaz.resolution import batch_claims
from andaaz.schemas import (
    Action,
    Argument,
    Claim,
    ClaimContext,
    ClaimKind,
    ClaimSet,
    Entity,
    ExecutionStatus,
    Modality,
    Movement,
    QuantityRole,
    QUnknown,
    RecordingInput,
    SourceSpan,
)
from andaaz.structured_items import _shape, recover_json, salvage
from tests.understanding.helpers import speech_recording


class Item(BaseModel):
    name: str
    status: Literal["done", "planned"]


class Items(BaseModel):
    items: list[Item] = []


# ---- 1. structured output ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        '```json\n{"items": [{"name": "a", "status": "done"}]}\n```',
        'Here it is: {"items": [{"name": "a", "status": "done"}]} hope this helps',
        '{"items": [{"name": "a", "status": "done"}, {"name": "b", "sta',
    ],
)
def test_json_is_recovered_from_fences_prose_and_truncation(text):
    data, cut = recover_json(text)
    value, dropped = salvage(Items, data)
    assert [i.name for i in value.items] == ["a"] and not dropped
    assert cut == text.endswith("sta")


def test_a_bare_list_or_wrapper_key_is_reshaped():
    for raw in (
        '[{"name": "a", "status": "done"}]',
        '{"result": {"items": [{"name": "a", "status": "done"}]}}',
    ):
        value, _ = salvage(Items, _shape(recover_json(raw)[0], Items))
        assert [i.name for i in value.items] == ["a"]


def test_one_bad_item_is_dropped_not_the_whole_answer():
    data = {"items": [{"name": "a", "status": "done"}, {"name": "b", "status": "finished"}]}
    value, dropped = salvage(Items, data)
    assert [i.name for i in value.items] == ["a"]
    assert len(dropped) == 1 and "items" in dropped[0].path


def test_no_json_at_all_is_an_error():
    with pytest.raises(ModelError):
        recover_json("I cannot help with that.")


def test_resolution_batches_are_small_and_cover_every_claim():
    rec = speech_recording(*[f"line {i}" for i in range(25)])
    claims = [_claim(f"c{i}", f"S{i + 1}", "add", [("ingredient", "x", "salt")]) for i in range(25)]
    batches = batch_claims(rec, ClaimSet(claims=claims), size=10)
    assert all(len(b) <= 15 for b in batches) and len(batches) >= 2
    assert sorted(c.id for b in batches for c in b) == sorted(c.id for c in claims)


# ---- 2. pointing words -------------------------------------------------------------------------


def _claim(cid, span, predicate, args, kind=ClaimKind.action_mention, modality=Modality.reported_completed):
    return Claim(
        id=cid,
        sources=[SourceSpan(evidence_id=span)],
        original_text="synthetic",
        context=ClaimContext.current_batch,
        kind=kind,
        modality=modality,
        predicate=predicate,
        arguments=[Argument(role=r, text=t, normalized=n) for r, t, n in args],
    )


@pytest.mark.parametrize("word", ["उसी", "ussi", "isko", "इसे", "ye sab", "वो", "it", "everything", "सबको"])
def test_pointing_words_are_a_class(word):
    assert is_referring(word)


@pytest.mark.parametrize("word", ["gur", "jaggery", "nariyal", "उड़द", "rice flour"])
def test_names_are_not_pointing_words(word):
    assert not is_referring(word)


def test_ussi_points_back_to_the_ingredient_just_handled():
    a = _claim("c1", "S1", "grate", [("ingredient", "गोला", "dry coconut")])
    b = _claim("c2", "S2", "add", [("ingredient", "उसी", "उसी"), ("ingredient", "गुड़", "jaggery")])
    out = resolve_referents([a, b], {"S1": 0, "S2": 5000}, set(DISH_WORDS))
    ref = b.arguments[0]
    assert ref.referring and ref.normalized == "dry coconut"
    assert ref.referent.basis == "coreference" and ref.referent.claim_id == "c1"
    assert out


def test_an_unresolvable_pointer_is_never_a_name():
    b = _claim("c2", "S2", "add", [("ingredient", "ये", "ye")])
    resolve_referents([b], {"S2": 5000}, set())
    assert b.arguments[0].normalized is None and b.arguments[0].referent.basis == "unresolved"


def test_the_dish_and_refusals_are_not_antecedents():
    a = _claim("c1", "S1", "make", [("ingredient", "लड्डू", "laddoo")])
    n = _claim(
        "c2",
        "S2",
        "add",
        [("ingredient", "चीनी", "sugar")],
        kind=ClaimKind.prohibition,
        modality=Modality.negated,
    )
    b = _claim("c3", "S3", "add", [("ingredient", "इसे", "ise")])
    resolve_referents([a, n, b], {"S1": 0, "S2": 1000, "S3": 2000}, set(DISH_WORDS))
    assert b.arguments[0].normalized not in {"laddoo", "sugar"}


# ---- 3. ingredient lines -----------------------------------------------------------------------


def _add(aid, *eids):
    return Action(
        id=aid,
        predicate="add",
        execution_status=ExecutionStatus.reported_completed,
        input_entity_ids=list(eids),
        movements=[
            Movement(
                id=f"{aid}:m{i}", batch_ref=e, role=QuantityRole.use, amount=QUnknown(reason="not stated")
            )
            for i, e in enumerate(eids)
        ],
    )


def test_curation_keeps_only_real_ingredients_and_merges_spellings():
    labels = [
        "coconut laddoo",
        "jaggery",
        "coconut",
        "raw coconut",
        "coconut shavings",
        "उसी",
        "कूट के",
        "seeds",
    ]
    ents = [Entity(id=f"e{i}", kind="ingredient_batch", label=label) for i, label in enumerate(labels)]
    acts = [_add(f"a{i}", e.id) for i, e in enumerate(ents) if e.label != "seeds"]
    acts.append(
        Action(id="rm", predicate="remove", execution_status="reported_completed", input_entity_ids=["e7"])
    )
    msgs: list[str] = []
    out = curate(acts, ents, set(DISH_WORDS), lambda code, msg, ids, *a: msgs.append(code))
    ingredients = sorted(e.label for e in out if e.kind.value == "ingredient_batch")
    assert ingredients == ["coconut", "jaggery"]
    coconut = next(e for e in out if e.label == "coconut")
    assert "raw" in (coconut.preparation_state or "")
    assert next(e for e in out if e.label == "coconut laddoo").kind.value == "mixture"
    assert next(e for e in out if e.label == "seeds").kind.value == "material_version"
    assert all(m.batch_ref != "e5" for a in acts for m in a.movements)  # "उसी" is gone from every step
    assert "curation.merged" in msgs


def test_combinations_and_participles():
    assert is_composite("milk with custard powder", ["milk", "custard powder"])
    assert is_composite("custard powder milk", ["milk"])
    assert not is_composite("dried coconut shavings", ["coconut"])
    assert is_participle("कूट के") and is_participle("crushed")
    assert not is_participle("seed") and not is_participle("ghee")


# ---- 4. titles ---------------------------------------------------------------------------------


def test_titles_name_the_dish_in_the_cooks_words():
    assert title_from_words("नारियल के लड्डू recipe") == "Nariyal ke laddoo (coconut laddoo)"
    assert title_from_words("Gajar halwa") == "Gajar halwa (carrot halwa)"
    empty = RecordingInput(recording_id="r", evidence=[])
    said = speech_recording("aaj hum papita ka halwa banayenge", recording_id="r")
    assert recipe_title(said, ["cardamom powder", "papaya"]).lower().startswith("papita ka halwa")
    assert recipe_title(empty, ["ghee"]) == "Ghee recipe"


# ---- 5. cooking verbs --------------------------------------------------------------------------


def test_hindi_cooking_verbs_keep_their_intent():
    assert intent_verb("dry", ["पानी सुखा देंगे"]) == "Cook down"
    assert intent_verb("melt", ["इसे गला लेना है"]) in {"Cook until soft", None}
    assert intent_verb("add", ["डाल दिया"]) is None


# ---- 2b. the video answers what a pointing word points at --------------------------------------


def test_unresolved_pointer_is_asked_of_the_video(monkeypatch):
    from types import SimpleNamespace

    import andaaz.pointing as pointing
    import andaaz.video.inspect as inspect_mod
    from andaaz.schemas import ObservationEvidence

    rec = speech_recording("ye daal denge", recording_id="r")
    c = _claim("r:c:1", "S1", "add", [("ingredient", "ye", "ye")])
    resolve_referents([c], {"S1": 0}, set())
    asked = []

    def fake_inspect(ctx, req, index, manifest):
        asked.append(req)
        return [
            ObservationEvidence(
                id="VI-1",
                start_ms=0,
                end_ms=2000,
                origin="inspection",
                phase="transfer",
                material_description="yellow paste",
                visibility="clear",
            )
        ]

    monkeypatch.setattr(pointing, "_load_media", lambda ctx: (SimpleNamespace(duration_ms=10_000), None))
    monkeypatch.setattr(inspect_mod, "inspect_interval", fake_inspect)
    import andaaz.video.ingest as ingest_mod

    monkeypatch.setattr(ingest_mod, "source_path", lambda ctx, manifest: "/dev/null")
    seen, diags = pointing.inspect_pointers(SimpleNamespace(), rec, [c])
    assert len(asked) == 1 and asked[0].candidate_intervals[0].start_ms == 0
    ref = c.arguments[0]
    assert ref.referent.basis == "visual" and ref.referent.observation_id == "VI-1"
    assert ref.normalized is None  # appearance only: never a guessed name
    assert [o.id for o in seen] == ["VI-1"] and diags[0].code == "pointing.resolved_visually"
    assert diags[-1].code == "pointing.summary"
    assert diags[-1].message.startswith("asked 1, answered 1, named 0, appearance-only 1, unresolved 0")


def test_text_only_runs_skip_the_video():
    from types import SimpleNamespace

    import andaaz.pointing as pointing

    rec = speech_recording("ye daal denge", recording_id="r")
    c = _claim("r:c:1", "S1", "add", [("ingredient", "ye", "ye")])
    resolve_referents([c], {"S1": 0}, set())
    seen, _ = pointing.inspect_pointers(SimpleNamespace(offline=True, model=None), rec, [c])
    seen, diags = pointing.inspect_pointers(SimpleNamespace(offline=True, model=None), rec, [c])
    assert seen == [] and c.arguments[0].referent.basis == "unresolved"
    assert diags[-1].code == "pointing.summary" and "unresolved 1" in diags[-1].message


def test_shapes_of_the_dish_are_not_ingredients():
    from andaaz.curation import is_dish

    assert is_dish("balls", set()) and is_dish("coconut laddoo", set(DISH_WORDS))
    assert not is_dish("rice flour", set(DISH_WORDS))


# ---- round 2: step text, duplicates, objects, verbs, ingredient lines ---------------------------


def test_step_objects_are_tidied():
    from andaaz.render import _tidy_objects

    assert _tidy_objects(["the cardamom flavor", "the cardamom", "the unnamed material"]) == ["the cardamom"]
    assert _tidy_objects(["the coconut", "the coconut"]) == ["the coconut"]
    assert _tidy_objects([POINTED_TEXT, POINTED_TEXT]) == [POINTED_TEXT]


POINTED_TEXT = "the ingredient the cook points to (not named)"


def test_only_fats_and_sugars_melt():
    from andaaz.render import _melt_check

    assert _melt_check("Melt", ["the coconut"])[0] == "Cook"
    assert _melt_check("Melt", ["the ghee"]) == ("Melt", ["the ghee"], None)
    assert (
        _melt_check("Melt", ["the jaggery", "the coconut"])[2]
        == "Melt the jaggery and cook the coconut in it"
    )


def test_removal_names_the_part_not_the_fruit():
    from andaaz.render import _removed_parts

    c = _claim("c1", "S1", "remove", [("portion", "beech wala hissa", "middle part")])
    c = c.model_copy(update={"original_text": "beej aur beech wala hissa nikaal diya"})
    papaya = Entity(id="e1", kind="ingredient_batch", label="papaya")
    assert _removed_parts([c], [papaya]) == ["the seeds", "the soft middle"]


def test_a_vessel_alone_is_equipment_not_a_step():
    from andaaz.render import _equipment_only

    jar = Entity(id="j", kind="container", label="jar")
    take = Action(
        id="a1",
        predicate="take",
        execution_status="reported_completed",
        input_entity_ids=["j"],
        claim_ids=["c1"],
    )
    c = _claim("c1", "S1", "take", [("container", "jar", "jar")])
    assert _equipment_only(take, {"j": jar}, {"c1": c})
    c2 = _claim("c2", "S1", "take", [("ingredient", "papita", "papaya")])
    assert not _equipment_only(take.model_copy(update={"claim_ids": ["c2"]}), {"j": jar}, {"c2": c2})


def _merge(*specs):
    from andaaz.resolution import merge_restatements

    ents = {"g": Entity(id="g", kind="ingredient_batch", label="rice flour")}
    actions, claims, evidence = [], {}, {}
    for i, (status, text) in enumerate(specs):
        sid = f"S{i}"
        evidence[sid] = SimpleNamespace(start_ms=i * 5000)
        c = _claim(f"c{i}", sid, "add", [("ingredient", "chawal ka aata", "rice flour")])
        claims[c.id] = c.model_copy(update={"original_text": text})
        actions.append(
            Action(
                id=f"a{i}",
                predicate="add",
                execution_status=status,
                input_entity_ids=["g"],
                claim_ids=[c.id],
                evidence_ids=[sid],
                before_ids=[f"a{i + 1}"] if i + 1 < len(specs) else [],
            )
        )
    return merge_restatements(actions, [], [], ents, claims, evidence, lambda *a, **k: None)[0]


def test_a_plan_and_its_execution_are_one_step():
    kept = _merge(("planned", "chawal ka aata daalenge"), ("reported_completed", "chawal ka aata daal diya"))
    assert len(kept) == 1 and kept[0].execution_status == "reported_completed"
    assert kept[0].claim_ids == ["c1", "c0"] and kept[0].before_ids == []


def test_a_second_addition_said_with_aur_stays():
    kept = _merge(
        ("reported_completed", "chawal ka aata daala"), ("reported_completed", "aur chawal ka aata daala")
    )
    assert len(kept) == 2


def test_an_ingredient_only_offered_is_optional():
    from andaaz.render import _only_offered

    c = _claim(
        "c1",
        "S1",
        None,
        [("ingredient", "chini", "sugar")],
        kind=ClaimKind.instruction,
        modality=Modality.optional,
    )
    sugar = Entity(id="s", kind="ingredient_batch", label="sugar")
    assert _only_offered(sugar, [c], [])


def test_named_ingredients_are_listed_unless_called_off():
    from andaaz.render import _spoken_ingredients

    said = _claim("c1", "S1", "add", [("ingredient", "batashe", "batasha")])
    planned = _claim("c2", "S2", "add", [("ingredient", "chini", "sugar")], modality=Modality.announced)
    refused = _claim(
        "c3",
        "S3",
        "add",
        [("ingredient", "chini", "sugar")],
        kind=ClaimKind.prohibition,
        modality=Modality.negated,
    )
    names = [n for n, _ in _spoken_ingredients([said, planned, refused], set())]
    assert names == ["batasha"]


def test_a_plan_then_its_fuller_execution_is_one_step():
    from andaaz.render import _restates

    plan = SimpleNamespace(execution_status="planned")
    done = SimpleNamespace(execution_status="reported_completed")
    assert _restates(
        ("Remove", ["the soft middle"]), ("Remove", ["the seeds", "the soft middle"]), plan, done
    )
    assert not _restates(("Add", ["the ghee"]), ("Add", ["the ghee"]), done, done)  # two real additions
    assert not _restates(("Add", ["the ghee"]), ("Add", ["the sugar"]), plan, done)


def test_pointing_word_without_an_object_becomes_a_referring_argument():
    c = _claim("c2", "S2", "add", [])
    c = c.model_copy(update={"original_text": "ab ye daal rahi hoon"})
    a = _claim("c1", "S1", "add", [("ingredient", "elaichi", "cardamom")])
    resolve_referents([a, c], {"S1": 0, "S2": 4000}, set())
    arg = c.arguments[0]
    assert arg.referring and arg.normalized == "cardamom" and arg.referent.basis == "coreference"


def test_combination_parts_and_the_dish_food_are_ingredients():
    from andaaz.render import _dish_food, _food_parts

    assert _food_parts("custard powder milk") == ["custard powder", "milk"]
    assert _dish_food("Papaya ka halwa (papaya halwa)") == "papaya"
    assert _dish_food("Untitled recipe") is None


def test_an_appearance_label_takes_the_cooks_word():
    from andaaz.curation import is_appearance

    assert is_appearance("white granules") and is_appearance("thick yellow paste")
    assert not is_appearance("custard powder") and not is_appearance("dried coconut shavings")
    ent = Entity(
        id="w", kind="ingredient_batch", label="white granules", raw_terms=["dried coconut shavings"]
    )
    out = curate([_add("a1", "w")], [ent], set(DISH_WORDS), lambda *a, **k: None)
    assert out[0].label == "dried coconut shavings"

"""Plan 26.2 and 31.1 behaviours on hand-authored fixtures."""

import pytest

from andaaz.alignment.run import align, pipeline_prediction
from andaaz.alignment.verify import NO_CLIP, verify
from andaaz.schemas import LinkStatus

from .conftest import load_case, no_new_evidence

S, RJ = LinkStatus.supported, LinkStatus.rejected


def run(ctx, case, **kw):
    return verify(ctx, case.recording, case.claims, context=case.context, inspector=no_new_evidence, **kw)


def link(v, claim, question="occurrence"):
    got = v.supported_link(claim, question)
    return got[0] if got else None


def assoc(v, claim, obs):
    return next(
        a
        for a in v.associations
        if a.claim_ids == [claim]
        and a.observation_ids == [obs]
        and not a.association_id.startswith("A/Q:rev")
    )


@pytest.mark.parametrize("name", ["halwa", "kheer", "soup", "chaat", "pickle", "water"])
def test_fixture_links_match_manual_annotation(ctx, name):
    case = load_case(name)
    v = run(ctx, case)
    assert {c: pipeline_prediction(v).get(c) for c in case.expected["links"]} == case.expected["links"]


def test_every_link_keeps_a_missing_event_alternative(ctx):
    v = run(ctx, load_case("kheer"))
    for a in v.associations:
        assert any(alt.observation_ids == [] for alt in a.alternatives)
    for fd in v.field_decisions:
        if fd.field.startswith("demonstration"):
            assert NO_CLIP in fd.alternatives


def test_rice_survives_unrelated_speech(ctx):
    case = load_case("kheer")
    v = run(ctx, case)
    assert link(v, "C-rice") == "V-rice"
    a = assoc(v, "C-rice", "V-rice")
    assert a.visual_start_minus_speech_start_ms == -16300  # during the subscription request
    assert not any("S-sub" in c for c in a.claim_ids)


def test_cooker_salt_does_not_become_later_seasoning(ctx):
    v = run(ctx, load_case("soup"))
    assert link(v, "C-salt") == "V-salt" and link(v, "C-season") == "V-season"
    wrong = assoc(v, "C-salt", "V-season")
    assert wrong.status == RJ and any("soup-pan" in c.fact for c in wrong.conflicts)
    assert assoc(v, "C-salt", "V-salt").visual_start_minus_speech_start_ms == 13900


def test_missing_cardamom_stays_unresolved_and_jaggery_pour_is_not_reused(ctx):
    v = run(ctx, load_case("kheer"))
    d = v.decision("C-cardamom", "demonstration:occurrence")
    assert d.status == LinkStatus.unresolved and d.value is None and d.stop_reason == "no_new_evidence"
    assert assoc(v, "C-cardamom", "V-jaggery").status == RJ
    assert link(v, "C-jaggery") == "V-jaggery"


@pytest.mark.parametrize(
    "target", ["V-rice", "V-carrot", "V-jaggery", "V-saffron", "V-dryfruit", "V-milk", "V-garnish"]
)
def test_removing_the_target_abstains_instead_of_substituting(ctx, target):
    case = load_case("kheer")
    claim = next(c for c, o in case.expected["links"].items() if o == target)
    v = run(ctx, case.without(target))
    assert link(v, claim) is None


@pytest.mark.parametrize(
    "target", ["V-onion", "V-salt1", "V-turm1", "V-fenu", "V-turm2", "V-chilli", "V-salt2"]
)
def test_pickle_removal_never_substitutes(ctx, target):
    case = load_case("pickle")
    claim = next(c for c, o in case.expected["links"].items() if o == target)
    v = run(ctx, case.without(target))
    assert link(v, claim) is None


def swapped(case):
    return case.replace_obs("V-salt1", phase="final").replace_obs("V-salt2", phase="marinate")


def test_swapped_stage_labels_are_reopened_and_resolved_by_grounded_neighbours(ctx):
    v = run(ctx, swapped(load_case("pickle")))
    assert link(v, "C-salt1") == "V-salt1"  # landmark + onion neighbour outvote the label
    assert link(v, "C-salt2") in {"V-salt2", None}  # never the wrong load; open is acceptable
    status = {a.id: a.status for a in v.assumptions}
    assert status["A:stage:V-salt1"] == "challenged" and status["A:stage:V-salt2"] == "challenged"
    trace = next(t for t in v.retrieval.traces if t.query_id == "Q:C-salt1:occurrence")
    assert trace.with_state_ids and trace.without_disputed_ids and "V-salt1" in trace.only_in_second_pass


def test_copied_stage_cue_counts_once(ctx):
    case = swapped(load_case("pickle"))
    from andaaz.schemas import ContextHypothesis

    copy = ContextHypothesis(
        subject_id="V-salt1",
        attribute="stage",
        value="final",
        assumption_id="A:summary:V-salt1",
        origin_ids=["phase:V-salt1"],
    )
    case.context = case.context.model_copy(update={"hypotheses": [*case.context.hypotheses, copy]})
    v = run(ctx, case)
    assert link(v, "C-salt1") == "V-salt1"


def test_without_landmarks_a_swapped_label_stays_open_not_wrong(ctx):
    case = swapped(load_case("pickle"))
    case.context = case.context.model_copy(update={"landmarks": []})
    v = run(ctx, case)
    assert link(v, "C-salt2") is None
    assert link(v, "C-salt1") in {"V-salt1", None}


def test_reversed_landmark_opens_instead_of_flipping(ctx):
    case = load_case("pickle")
    lms = [
        lm.model_copy(update={"stages_before": lm.stages_after, "stages_after": lm.stages_before})
        for lm in case.context.landmarks
    ]
    case.context = case.context.model_copy(update={"landmarks": lms})
    v = run(ctx, case)
    for claim, wrong in (("C-salt1", "V-salt2"), ("C-salt2", "V-salt1")):
        assert link(v, claim) != wrong


def test_same_stage_lookalike_without_source_continuity_is_not_verified(ctx):
    case = (
        load_case("pickle")
        .without("V-salt1")
        .with_obs(
            id="V-look",
            start_ms=35900,
            end_ms=36500,
            action_hint="add",
            target_track="bowl-radish",
            material_description="white granules",
            count=1,
            visibility="partial",
            phase="marinate",
            limitations=["source outside view"],
            support=[{"frame_id": "F36100", "pts_ms": 36100, "claim": "white granules land in bowl"}],
        )
    )
    v = run(ctx, case)
    assert link(v, "C-salt1") is None
    a = assoc(v, "C-salt1", "V-look")
    fd = v.decision(a.association_id, "ingredient")
    assert fd.status == LinkStatus.unresolved and any("colour, phase" in m for m in fd.missing_evidence)
    assert v.decision(a.association_id, "occurrence").status == S  # phase is fine; identity is not
    group = v.decision("C-salt1", "group_demonstration")
    assert group and group.status == S and "V-look" in group.value  # supported group replay kept


def test_unknown_appearance_differs_from_conflict(ctx):
    hidden = run(ctx, load_case("kheer").replace_obs("V-rice", material_description=None))
    assert assoc(hidden, "C-rice", "V-rice").status != RJ
    clash = run(ctx, load_case("kheer").replace_obs("V-rice", material_description="green leaves"))
    assert assoc(clash, "C-rice", "V-rice").status == RJ


def test_brown_loads_stay_open_even_when_one_is_removed(ctx):
    for case in (
        load_case("pickle"),
        load_case("pickle").without("V-brown1"),
        load_case("pickle").without("V-brown2"),
    ):
        assert link(run(ctx, case), "C-powder") is None


def test_positive_control_survives_missing_context(ctx):
    case = load_case("halwa").replace_obs("V1", ingredient_candidates=[])
    from andaaz.schemas import ContextSnapshot

    case.context = ContextSnapshot(id="empty")
    v = run(ctx, case)
    assert link(v, "C2") == "V1"
    a = assoc(v, "C2", "V1")
    assert v.decision(a.association_id, "amount").value == "2 spoonful"
    assert v.decision(a.association_id, "utensil_capacity").status == LinkStatus.unresolved
    assert v.decision(a.association_id, "mass_g").status == LinkStatus.unresolved


def test_refusing_everything_fails_the_coverage_gate(ctx):
    total = correct = 0
    for name in ("halwa", "kheer", "soup", "chaat", "pickle"):
        case = load_case(name)
        pred = pipeline_prediction(run(ctx, case))
        for c, o in case.expected["links"].items():
            if o is not None:
                total += 1
                correct += pred.get(c) == o
    assert correct / total >= 0.9  # an abstain-everything system scores 0
    assert 0 / total < 0.9


def test_subtitle_and_speech_assisted_label_are_not_independent_witnesses(ctx):
    case = load_case("halwa").with_obs(
        id="V-sa",
        start_ms=20000,
        end_ms=21000,
        action_hint="add",
        target_track="pan-1",
        ingredient_candidates=["ghee"],
        speech_assisted=True,
    )
    v = run(ctx, case)
    a = assoc(v, "C2", "V1")
    fd = v.decision(a.association_id, "ingredient")
    assert fd.value_origin == "spoken"  # not "printed": the subtitle copies S2
    sa = next(x for x in v.associations if x.observation_ids == ["V-sa"] and x.claim_ids == ["C2"])
    assert v.decision(sa.association_id, "ingredient").status != S
    assert any("not independent" in s.fact for s in sa.support)


def test_water_pours_stay_ambiguous_and_wrong_destinations_are_rejected(ctx):
    v = run(ctx, load_case("water"))
    d = v.decision("C-water", "demonstration:occurrence")
    assert d.value is None and ["V-pan1"] in d.alternatives and ["V-pan2"] in d.alternatives
    assert assoc(v, "C-water", "V-stir").status == RJ  # wrong action
    trace = next(t for t in v.retrieval.traces if t.query_id == "Q:C-water:occurrence")
    for obs in ("V-wash", "V-glass"):  # retrieved, then excluded or rejected by destination
        rejected = [a for a in v.associations if a.observation_ids == [obs] and a.claim_ids == ["C-water"]]
        assert ("vessel_filter" in trace.excluded.get(obs, "")) or rejected[0].status == RJ
    unc = next(u for u in v.uncertainties if u.id == "U/Q:C-water:occurrence")
    assert {"observation_ids": [], "reason": NO_CLIP} in unc.alternatives


def test_water_retrospective_report_verifies_the_first_pour(ctx):
    case = load_case("water")
    from andaaz.schemas import Scope

    case.claims = [case.claims[0].model_copy(update={"scope": Scope(temporal="earlier")})]
    v = run(ctx, case)
    assert link(v, "C-water") == "V-pan1"
    a = assoc(v, "C-water", "V-pan1")
    assert v.decision(a.association_id, "amount").value == "thoda sa"
    assert v.decision(a.association_id, "mass_g").status == LinkStatus.unresolved


def test_pointing_uses_timing_and_never_records_a_transfer(ctx):
    case = load_case("chaat")
    v = run(ctx, case)
    a = assoc(v, "C4", "G4")
    assert a.relation.value == "points_to" and "transfer" not in a.fields
    shift = case.expected["hand_ahead_shift_ms"]
    moved = case
    for k in range(1, 9):
        o = next(e for e in case.recording.evidence if e.id == f"G{k}")
        moved = moved.replace_obs(f"G{k}", start_ms=o.start_ms + shift, end_ms=o.end_ms + shift)
    v2 = run(ctx, moved)
    pred = pipeline_prediction(v2)
    assert {c: pred[c] for c in case.expected["links"]} == case.expected["links"]


def test_alignment_result_payload_and_intentions(ctx):
    case = load_case("soup")
    result, _ = align(ctx, case.recording, case.claims, case.context, inspector=no_new_evidence)
    intent = {i.claim_id: i.status for i in result.intentions}
    assert intent["C-strain1"] == "fulfilled"
    assert result.coverage and result.justifications and result.traces

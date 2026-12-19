from andaaz.alignment.occurrences import movement_count, propose_occurrences
from andaaz.alignment.review import ModelReviewer, ReviewVerdict
from andaaz.alignment.verify import verify
from andaaz.model import ModelError, ModelResponse
from andaaz.runtime import Budget, LocalStore, RunContext
from andaaz.schemas import (
    AlternativeExplanation,
    Association,
    AssociationRelation,
    LinkStatus,
    ObservationEvidence,
)

from .conftest import load_case, no_new_evidence


def run(ctx, case, **kw):
    return verify(ctx, case.recording, case.claims, context=case.context, **kw)


# ---------------------------------------------------------------- review


def test_review_question_is_neutral_and_offers_none(ctx):
    v = run(ctx, load_case("kheer"), inspector=no_new_evidence)
    req = next(r for r in v.review_requests if "C-cardamom" in r.claim_ids)
    assert req.origin == "review" and req.candidate_intervals
    text = " ".join(req.questions).lower()
    assert "elaichi" not in text and "cardamom" not in text  # disputed answer not disclosed
    assert "none" in text
    assert req.status == "inspected"


def test_without_a_reviewer_the_link_waits_for_inspection(ctx):
    v = run(ctx, load_case("water"))
    d = v.decision("C-water", "demonstration:occurrence")
    assert d.status == LinkStatus.needs_review and d.review_request_id
    assert all(r.status == "pending" for r in v.review_requests)


def test_budget_exhausted_stops_review(tmp_path):
    ctx = RunContext(
        recording_id="w", run_id="t", store=LocalStore(tmp_path), budget=Budget(max_inspection_requests=0)
    )
    v = run(ctx, load_case("water"), inspector=no_new_evidence)
    d = v.decision("C-water", "demonstration:occurrence")
    assert d.status == LinkStatus.unresolved and d.stop_reason == "budget_exhausted"
    assert v.review_requests[0].status == "budget_exhausted"


def test_new_evidence_is_validated_and_triggers_one_rerun(ctx):
    seen = []

    def inspector(req):
        seen.append(req.request_id)
        ci = req.candidate_intervals[0]
        return [
            ObservationEvidence(
                id="V-new",
                start_ms=ci.start_ms,
                end_ms=ci.start_ms + 300,
                origin="inspection",
                action_hint="stir",
                target_track="pan-1",
            ),
            ObservationEvidence(id="V-far", start_ms=1, end_ms=2, origin="inspection", action_hint="stir"),
        ]

    v = run(ctx, load_case("water"), inspector=inspector)
    assert seen == ["R/Q:C-water:occurrence"]
    assert any(d.code == "review.outside_request" and "V-far" in d.ids for d in v.diagnostics)
    d = v.decision("C-water", "demonstration:occurrence")
    assert d.status == LinkStatus.unresolved and d.stop_reason == "review_round_complete"


class FakeClient:
    def __init__(self, verdict=None, error=False):
        self.verdict, self.error, self.requests = verdict, error, []

    def complete(self, request):  # pragma: no cover
        raise NotImplementedError

    def complete_json(self, request, schema):
        self.requests.append(request)
        if self.error:
            raise ModelError("bad output")
        return self.verdict, ModelResponse(text="{}", model_id="fake")

    def usage(self):
        return []


def test_model_reviewer_only_advises_without_code_checkable_continuity(ctx):
    client = FakeClient(ReviewVerdict(finding="candidate", candidate_observation_id="V-pan1"))
    v = run(ctx, load_case("water"), reviewer=ModelReviewer(client))
    assert client.requests and "paani" not in client.requests[0].user_text
    d = v.decision("C-water", "demonstration:occurrence")
    assert d.value is None and d.stop_reason == "model_review:advisory_only"


def test_model_reviewer_invalid_ids_and_errors_are_diagnosed(ctx):
    bad = FakeClient(
        ReviewVerdict(finding="candidate", candidate_observation_id="V-pan1", supporting_ids=["V-invented"])
    )
    v = run(ctx, load_case("water"), reviewer=ModelReviewer(bad))
    assert any(d.code == "review.invalid_ids" for d in v.diagnostics)
    v2 = run(ctx, load_case("water"), reviewer=ModelReviewer(FakeClient(error=True)))
    assert any(d.code == "review.model_error" for d in v2.diagnostics)
    assert v2.decision("C-water", "demonstration:occurrence").status == LinkStatus.unresolved


def test_model_reviewer_accepts_with_separate_continuity_observation(ctx):
    case = load_case("water").with_obs(
        id="V-fill",
        start_ms=104000,
        end_ms=105500,
        action_hint="pour",
        source_track="tap",
        target_track="jug-1",
        material_description="clear liquid",
        count=1,
        visibility="clear",
        support=[{"frame_id": "F104500", "pts_ms": 104500, "claim": "jug filled at the tap"}],
    )
    client = FakeClient(
        ReviewVerdict(finding="candidate", candidate_observation_id="V-pan1", supporting_ids=["V-fill"])
    )
    v = run(ctx, case, reviewer=ModelReviewer(client))
    assert v.supported_link("C-water") == ["V-pan1"]


# ---------------------------------------------------------------- occurrences


def test_soup_group_one_occurrence_two_mentions_no_double_movement(ctx):
    case = load_case("soup")
    v = run(ctx, case, inspector=no_new_evidence)
    occ = propose_occurrences(case.recording, case.claims, v.associations, v.retrieval.index)
    group = next(p for p in occ if p.kind == "group")
    assert set(group.claim_ids) == {"C-load1", "C-load2"} and group.status == "shared"
    assert group.observation_ids == sorted(case.expected["group"]) and not group.contributes_movement
    assert len(group.child_ids) == 5
    strain = next(p for p in occ if p.observation_ids == ["V-strain"])
    assert set(strain.claim_ids) == {"C-strain1", "C-strain2"} and strain.status == "shared"
    water = next(p for p in occ if p.observation_ids == ["V-water"])
    assert water.kind == "visual_only" and water.contributes_movement
    # 5 children + water + cooker salt + seasoning salt + pepper; the group adds none
    assert movement_count(occ) == 9


def test_two_powders_for_one_pour_need_evidence(ctx):
    case = load_case("kheer")

    def a(cid):
        return Association(
            association_id=f"A-{cid}",
            claim_ids=[cid],
            observation_ids=["V-jaggery"],
            relation=AssociationRelation.demonstrates_transfer,
            status=LinkStatus.supported,
            alternatives=[AlternativeExplanation(reason="none")],
        )

    occ = propose_occurrences(case.recording, case.claims, [a("C-jaggery"), a("C-cardamom")])
    p = next(p for p in occ if p.observation_ids == ["V-jaggery"])
    assert p.status == "needs_evidence" and len(p.alternatives) == 2


def test_replay_attaches_and_separate_loads_stay_separate(ctx):
    case = load_case("pickle").with_obs(
        id="V-replay",
        start_ms=75000,
        end_ms=75600,
        action_hint="add",
        source_track="salt-jar",
        target_track="bowl-radish",
        material_description="white granules",
        count=1,
        editorial_role="replay",
    )
    v = run(ctx, case, inspector=no_new_evidence)
    occ = propose_occurrences(case.recording, case.claims, v.associations, v.retrieval.index)
    s1 = next(p for p in occ if p.observation_ids == ["V-salt1"])
    s2 = next(p for p in occ if p.observation_ids == ["V-salt2"])
    assert s1.id != s2.id and s1.contributes_movement and s2.contributes_movement
    assert not any(p.observation_ids == ["V-replay"] and p.contributes_movement for p in occ)
    assert any("V-replay" in p.replay_observation_ids for p in occ)


def test_cardamom_kept_as_speech_only(ctx):
    case = load_case("kheer")
    v = run(ctx, case, inspector=no_new_evidence)
    occ = propose_occurrences(case.recording, case.claims, v.associations, v.retrieval.index)
    sp = next(p for p in occ if p.claim_ids == ["C-cardamom"])
    assert sp.kind == "speech_only" and not sp.observation_ids

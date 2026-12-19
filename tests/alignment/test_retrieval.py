from andaaz.alignment.retrieval import RetrievalConfig, retrieve, retrieve_candidates

from .conftest import load_case


def swapped_pickle():
    case = load_case("pickle")
    return case.replace_obs("V-salt1", phase="final").replace_obs("V-salt2", phase="marinate")


def test_every_candidate_records_reasons_and_distant_events_survive():
    case = load_case("kheer")
    cands = retrieve_candidates(case.recording, case.claims, case.context)
    assert cands and all(c.retrieval_reasons for c in cands)
    rice = [c for c in cands if c.claim_ids == ["C-rice"] and c.observation_ids == ["V-rice"]]
    assert rice and rice[0].visual_start_minus_speech_start_ms == -16300
    assert any(r.startswith("appearance_") for r in rice[0].retrieval_reasons)


def test_second_search_surfaces_candidate_hidden_by_wrong_phase():
    case = swapped_pickle()
    res = retrieve(case.recording, case.claims, case.context)
    trace = next(t for t in res.traces if t.query_id == "Q:C-salt1:occurrence")
    assert "V-salt1" not in trace.with_state_ids  # hidden by the swapped label
    assert "V-salt1" in trace.only_in_second_pass
    assert "A:stage:V-salt1" in trace.suppressed_assumption_ids
    assert "V-salt1" in trace.excluded and "stage_filter" in trace.excluded["V-salt1"]
    cand = next(
        c for c in res.candidates if c.query_id == trace.query_id and c.observation_ids == ["V-salt1"]
    )
    assert cand.search_pass == "without_disputed" and "A:stage:V-salt1" in cand.suppressed_assumption_ids


def test_second_search_does_not_run_without_a_filter():
    case = load_case("kheer")
    res = retrieve(case.recording, case.claims, case.context)
    assert all(t.without_disputed_ids is None for t in res.traces if t.question == "occurrence")


def test_pruning_is_logged_and_keeps_diversity():
    case = load_case("water")
    res = retrieve(case.recording, case.claims, case.context, RetrievalConfig(max_candidates=2))
    cands = [c for c in res.candidates if c.query_id == "Q:C-water:occurrence"]
    pruned = [c for c in cands if c.pruned]
    kept = [c for c in cands if not c.pruned]
    assert len(kept) == 2 and pruned and all(c.prune_reason for c in pruned)
    # kept candidates come from different time/vessel buckets
    assert len({c.observation_ids[0] for c in kept}) == 2


def test_reverse_search_keeps_unnamed_visual_transfer():
    case = load_case("soup")
    res = retrieve(case.recording, case.claims, case.context)
    rev = [c for c in res.candidates if c.query_id == "Q:rev:V-water"]
    assert any(c.claim_ids == [] and "visual_only_unpaired" in c.retrieval_reasons for c in rev)


def test_group_candidates_for_summaries():
    case = load_case("soup")
    res = retrieve(case.recording, case.claims, case.context)
    groups = [c.observation_ids for c in res.candidates if c.query_id == "Q:C-load1:group"]
    assert case.expected["group"] in groups

from andaaz.alignment.index import RecordingIndex
from andaaz.alignment.timeline import (
    ChunkSpan,
    SyncAnchor,
    Timeline,
    assess_stream_clock,
    map_chunk_spans,
    pair_features,
)
from andaaz.alignment.verify import verify
from andaaz.schemas import GapEvidence

from .conftest import load_case


def test_pair_features_sign_overlap_gap():
    f = pair_features((57100, 58700), (40800, 41800))
    assert f.signed_start_diff_ms == -16300 and f.overlap_ms == 0 and f.gap_ms == 15300
    assert f.direction == "visual_first"
    g = pair_features((1000, 3000), (2500, 4000))
    assert g.overlap_ms == 500 and g.gap_ms == 0
    lo, hi = g.signed_start_diff_bounds
    assert lo < g.signed_start_diff_ms < hi


def test_kheer_leads_and_lags_without_a_constant_offset(ctx):
    case = load_case("kheer")
    v = verify(ctx, case.recording, case.claims, context=case.context)
    want = case.expected["signed_start_diff_ms"]
    got = {}
    for a in v.associations:
        if a.status.value == "supported" and a.claim_ids and a.claim_ids[0] in want:
            got[a.claim_ids[0]] = a.visual_start_minus_speech_start_ms
            assert a.speech_interval_ms is not None  # disclosure time preserved
    assert got == want
    assert max(want.values()) - min(want.values()) > 15000  # no single narration offset fits


def test_stream_clock_never_from_narrated_additions():
    narrated = [
        SyncAnchor(55600, 36000, "narrated_action"),
        SyncAnchor(57100, 40800, "narrated_action"),
        SyncAnchor(58800, 45300, "narrated_action"),
    ]
    out = assess_stream_clock(narrated)
    assert out.status == "clock_uncertain" and out.rejected_anchors == 3 and out.offset_ms is None
    physical = [SyncAnchor(t, t + 120, "audible_visible_event") for t in (1000, 20000, 40000)]
    assert assess_stream_clock(physical).status == "constant_offset"
    drifting = [
        SyncAnchor(1000, 1000, "audible_visible_event"),
        SyncAnchor(2000, 2300, "audible_visible_event"),
        SyncAnchor(3000, 3900, "audible_visible_event"),
    ]
    assert assess_stream_clock(drifting).status == "clock_uncertain"


def test_chunk_mapping_recovers_source_time_and_dedupes_overlap():
    spans = [
        ChunkSpan("c0", 0, 29000, 31000, "namak daalo"),
        ChunkSpan("c1", 28000, 1000, 3050, "namak daalo"),
        ChunkSpan("c1", 28000, 5000, 6000, "ab mila do"),
    ]
    out = map_chunk_spans(spans)
    assert [(m["start_ms"], m["end_ms"]) for m in out] == [(29000, 31000), (33000, 34000)]
    assert len(out[0]["chunks"]) == 2


def test_cut_makes_cooking_duration_unknown():
    case = load_case("soup")
    rec = case.recording.model_copy(
        update={
            "evidence": [
                *case.recording.evidence,
                GapEvidence(id="cut-1", start_ms=55000, end_ms=55040, gap_kind="cut"),
            ]
        }
    )
    tl = Timeline.build(rec)
    assert not tl.elapsed(52000, 62000).cooking_duration_known
    assert tl.elapsed(43000, 47000).cooking_duration_known
    assert tl.cooking_order("V-salt", "V-strain") == "unknown"
    assert tl.cooking_order("V-tom", "V-salt") == "before"


def test_index_keeps_speech_assisted_labels_apart_and_raw_descriptions():
    case = load_case("halwa").with_obs(
        id="V-sa",
        start_ms=3300,
        end_ms=7200,
        action_hint="add",
        ingredient_candidates=["ghee"],
        speech_assisted=True,
    )
    idx = RecordingIndex(case.recording, case.claims, case.context)
    assert "V1" in idx.by_ingredient_visual["ghee"]
    assert "V-sa" in idx.by_ingredient_speech["ghee"] and "V-sa" not in idx.by_ingredient_visual["ghee"]
    assert idx.raw_descriptions["V1"] == "pale yellow semi-solid"
    assert idx.overlapping(5000, 5001) == ["V1", "V-sa"] or set(idx.overlapping(5000, 5001)) == {"V1", "V-sa"}
    # a subtitle copied from the narration shares the narration's root
    assert idx.roots("T-sub") == {"S2"} == idx.claim_records["C2"].roots


def test_context_snapshots_are_versioned_not_mutated():
    case = load_case("pickle")
    idx = RecordingIndex(case.recording, case.claims, case.context)
    first = idx.context
    snap = idx.revise_context({"A:stage:V-salt1": "challenged"}, "test")
    assert snap.version == first.version + 1 and snap.parent_id == first.id
    assert {a.id: a.status for a in snap.assumptions}["A:stage:V-salt1"] == "challenged"
    assert idx.snapshots[0] is first

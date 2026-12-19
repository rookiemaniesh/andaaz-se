"""Section 29.2 / 31.1 provenance: shared origins, support cycles, invalidation."""

from __future__ import annotations

from engine_builders import declare, grams, graph, use

from andaaz.provenance import (
    build_support_graph,
    independent,
    independent_routes,
    invalidate,
    invalidation_detail,
    roots,
    shared_origins,
    support_diagnostics,
)
from andaaz.replay import replay_ledger
from andaaz.schemas import (
    Assumption,
    Crop,
    DisplayedTextEvidence,
    FieldDecision,
    FrameIndex,
    FrameRef,
    FrameSupport,
    Justification,
    LinkStatus,
    ObservationEvidence,
    RecordingInput,
    SpeechEvidence,
)


def recording() -> RecordingInput:
    return RecordingInput(
        recording_id="prov",
        evidence=[
            SpeechEvidence(id="S4", start_ms=1000, end_ms=3000, text="thoda sa namak daal do"),
            DisplayedTextEvidence(
                id="SUB4",
                start_ms=1100,
                end_ms=2900,
                text="add a little salt",
                text_kind="subtitle",
                derived_from_speech=True,
            ),
            ObservationEvidence(
                id="V1",
                start_ms=5000,
                end_ms=6000,
                support=[FrameSupport(frame_id="F1a", pts_ms=5100, claim="white granules")],
            ),
            ObservationEvidence(
                id="V2",
                start_ms=5000,
                end_ms=6000,
                support=[FrameSupport(frame_id="F1b", pts_ms=5100, claim="bowl rim")],
            ),
            ObservationEvidence(
                id="V3",
                start_ms=9000,
                end_ms=9500,
                support=[FrameSupport(frame_id="F9", pts_ms=9100, claim="salt packet")],
            ),
        ],
    )


FRAMES = FrameIndex(
    recording_id="prov",
    rate_fps=2.0,
    frames=[
        FrameRef(frame_id="F1", pts_ms=5100),
        FrameRef(frame_id="F1a", pts_ms=5100, crop=Crop(parent_frame_id="F1", x=0, y=0, w=0.5, h=0.5)),
        FrameRef(frame_id="F1b", pts_ms=5100, crop=Crop(parent_frame_id="F1", x=0.5, y=0.5, w=0.5, h=0.5)),
        FrameRef(frame_id="F9", pts_ms=9100),
    ],
)

# Translation and model summary copied from the same utterance.
DERIVED = {"TR4": ["S4"], "SUM4": ["TR4"]}


def salt_graph(**overrides):
    js = [
        Justification(id="J_sub", evidence_ids=["SUB4"]),
        Justification(id="J_tr", evidence_ids=["TR4"]),
        Justification(id="J_sum", evidence_ids=["SUM4"]),
        Justification(id="J_obs", evidence_ids=["V3"]),
        Justification(id="J_amt", evidence_ids=["S4"]),
        Justification(id="J_bowl", evidence_ids=["V1"], assumption_ids=["A7"]),
    ]
    fds = [
        FieldDecision(
            subject_id="C18",
            field="requested_ingredient",
            value="salt",
            status=LinkStatus.supported,
            justification_ids=["J_sub", "J_tr", "J_sum"],
        ),
        FieldDecision(
            subject_id="C18",
            field="salt_identity",
            value="salt",
            status=LinkStatus.supported,
            justification_ids=["J_sum", "J_obs"],
        ),
        FieldDecision(
            subject_id="C18",
            field="requested_amount",
            value="thoda sa",
            status=LinkStatus.supported,
            justification_ids=["J_amt"],
        ),
        FieldDecision(
            subject_id="C18",
            field="radish_batch_assignment",
            status=LinkStatus.needs_review,
            justification_ids=["J_bowl"],
        ),
    ]
    assumptions = [
        Assumption(id="A7", proposition="bowl-3 is the radish bowl across the cut", origin="model")
    ]
    kw = {"justifications": js, "field_decisions": fds, "assumptions": assumptions}
    kw.update(overrides)
    return graph(declare("A0", "salt", grams(10), order=0), use("A1", "salt", grams(2), order=1), **kw)


def test_subtitle_translation_and_summary_share_one_root():
    sg = build_support_graph(salt_graph(), recording(), derived_from=DERIVED)
    shared = shared_origins(sg, ["J_sub", "J_tr", "J_sum"])
    assert shared == {"S4": ["J_sub", "J_sum", "J_tr"]}
    assert not independent(sg, "J_sub", "J_sum")
    assert independent_routes(sg, "C18:requested_ingredient") == [["J_sub", "J_sum", "J_tr"]]
    # A separate observation is a distinct route.
    assert independent_routes(sg, "C18:salt_identity") == [["J_obs"], ["J_sum"]]
    diags = support_diagnostics(salt_graph(), recording(), derived_from=DERIVED)
    shared_diags = [d for d in diags if d.code == "SHARED_ORIGIN"]
    assert len(shared_diags) == 1 and "S4" in shared_diags[0].message


def test_two_crops_of_one_frame_are_not_independent():
    sg = build_support_graph(salt_graph(), recording(), frame_index=FRAMES)
    assert roots("V1", sg.parents) == {"frame:F1"}
    assert not independent(sg, "V1", "V2")
    assert independent(sg, "V1", "V3")


def test_circular_justification_is_diagnosed_before_replay():
    cyc = salt_graph(
        justifications=[
            Justification(id="J1", prerequisite_fact_ids=["C18:salt_identity"]),
            Justification(id="J2", evidence_ids=["V3"]),
        ],
        field_decisions=[
            FieldDecision(
                subject_id="C18", field="salt_identity", status=LinkStatus.supported, justification_ids=["J1"]
            ),
        ],
    )
    diags = support_diagnostics(cyc)
    assert [d.code for d in diags if d.code == "SUPPORT_CYCLE"] == ["SUPPORT_CYCLE"]
    ledger = replay_ledger(cyc)
    assert "SUPPORT_CYCLE" in {d.code for d in ledger.diagnostics}
    # The ledger is still built and unrelated stock is untouched.
    assert ledger.states[-1].free.value == 8


def test_invalidation_keeps_independently_supported_facts():
    g = salt_graph()
    detail = invalidation_detail(g, ["SUM4"])
    assert detail.retired_justifications == {"J_sum"}
    # requested_ingredient still has J_sub/J_tr; salt_identity still has J_obs.
    assert detail.reopened_facts == set()
    assert detail.still_supported == {"C18:requested_ingredient", "C18:salt_identity"}
    affected = invalidate(g, ["V3", "SUM4"])
    assert "C18:salt_identity" in affected
    assert "C18:requested_ingredient" not in affected
    assert "C18:requested_amount" not in affected


def test_invalidation_through_assumptions_and_prerequisites():
    g = salt_graph(
        justifications=[
            Justification(id="J_bowl", evidence_ids=["V1"], assumption_ids=["A7"]),
            Justification(id="J_dep", prerequisite_fact_ids=["C18:radish_batch_assignment"]),
        ],
        field_decisions=[
            FieldDecision(
                subject_id="C18",
                field="radish_batch_assignment",
                status=LinkStatus.needs_review,
                justification_ids=["J_bowl"],
            ),
            FieldDecision(
                subject_id="C18", field="salt_debit", status=LinkStatus.supported, justification_ids=["J_dep"]
            ),
        ],
    )
    affected = invalidate(g, ["A7"])
    assert affected == {"A7", "J_bowl", "C18:radish_batch_assignment", "J_dep", "C18:salt_debit"}
    rev = build_support_graph(g).reverse_index()
    assert rev["A7"] == {"J_bowl"}


def test_invalidation_terminates_on_cycles():
    g = salt_graph(
        justifications=[
            Justification(id="J1", prerequisite_fact_ids=["C18:b"]),
            Justification(id="J2", prerequisite_fact_ids=["C18:a"], evidence_ids=["S4"]),
        ],
        field_decisions=[
            FieldDecision(subject_id="C18", field="a", status=LinkStatus.supported, justification_ids=["J1"]),
            FieldDecision(subject_id="C18", field="b", status=LinkStatus.supported, justification_ids=["J2"]),
        ],
    )
    assert invalidate(g, ["S4"]) == {"J2", "C18:b", "J1", "C18:a"}


def test_dangling_support_refs():
    g = salt_graph(
        justifications=[Justification(id="J1", evidence_ids=["NOPE"], assumption_ids=["A99"])],
        field_decisions=[
            FieldDecision(
                subject_id="C18", field="x", status=LinkStatus.supported, justification_ids=["J1", "J404"]
            )
        ],
    )
    diags = support_diagnostics(g, recording())
    dangling = {i for d in diags if d.code == "DANGLING_REF" for i in d.ids}
    assert {"NOPE", "A99", "J404"} <= dangling

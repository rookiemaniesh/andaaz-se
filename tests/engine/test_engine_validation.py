"""Section 8 validation: references, execution status, source support for numbers."""

from __future__ import annotations

from pathlib import Path

from engine_builders import D, act, declare, edge, exact, free, grams, graph, mv, rest_of, spoons, use

from andaaz.evidence import load_recording
from andaaz.quantities import display_quantity
from andaaz.replay import replay_ledger
from andaaz.schemas import Claim, ClaimSet, QApprox, QHouseholdCount, QQualitative, QRelative, SourceSpan
from andaaz.validation import numbers_in_text, validate_graph

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "halwa-01" / "recording.json"


def rec():
    r, d = load_recording(FIXTURE.read_text())
    assert not d
    return r


def claim(cid, src, text, modality="reported_completed", context="current_batch", quote=None, **kw):
    return Claim(
        id=cid,
        sources=[SourceSpan(evidence_id=src, quote=quote)],
        original_text=text,
        context=context,
        kind=kw.pop("kind", "action_mention"),
        modality=modality,
        **kw,
    )


def codes(diags):
    return {d.code for d in diags}


def halwa_claims():
    return [
        claim(
            "C1", "S1", "Ab thoda ghee daalenge", modality="announced", quantity=QQualitative(phrase="thoda")
        ),
        claim(
            "C2",
            "S2",
            "Ye do chamach ghee daal diye",
            quote="do chamach",
            quantity=QHouseholdCount(value=D(2), unit="spoonful", tool_ref="spoon-1", sources=["S2"]),
        ),
        claim(
            "C5",
            "S5",
            "Maine total sau gram ghee liya tha",
            kind="inventory",
            quantity=grams(100, sources=["S5"]),
        ),
        claim("C6", "S6", "Baaki aakhir mein", modality="intended"),
    ]


def halwa_graph(**kw):
    return graph(
        act(
            "A0",
            mv("A0.m", "ghee-1", "declared_total", grams(100, sources=["S5"]), claim_ids=["C5"]),
            claim_ids=["C5"],
            evidence_ids=["S5"],
            order=0,
            predicate="declare",
        ),
        act(
            "A1",
            mv(
                "A1.m",
                "ghee-1",
                "use",
                QHouseholdCount(value=D(2), unit="spoonful", tool_ref="spoon-1", sources=["S2", "V1"]),
            ),
            claim_ids=["C1", "C2"],
            evidence_ids=["S1", "V1", "S2"],
            status="observed",
            order=1,
        ),
        act(
            "A2",
            mv("A2.m", "ghee-1", "use", QRelative(expr=rest_of("ghee-1", "A2").expr)),
            claim_ids=["C6"],
            evidence_ids=["S6"],
            status="planned",
            order=2,
        ),
        **kw,
    )


def test_halwa_worked_example_validates_and_replays():
    diags = validate_graph(rec(), halwa_claims(), halwa_graph())
    assert not [d for d in diags if d.severity == "error"], diags
    ledger = replay_ledger(halwa_graph())
    text = display_quantity(free(ledger, "ghee-1"))
    assert "100 g" in text and "2 spoonfuls" in text and "spoon size unknown" in text
    assert ledger.skipped_action_ids["A2"] == "not executed (planned)"


def test_exact_50_g_sourced_only_to_thoda_is_rejected():
    g = graph(
        act(
            "A1",
            mv("A1.m", "ghee", "use", grams(50, sources=["S1"])),
            evidence_ids=["S1", "V1"],
            status="observed",
        )
    )
    d = validate_graph(rec(), [], g)
    assert "UNSUPPORTED_PRECISION" in codes(d)
    bad_claim = claim("C1", "S1", "Ab thoda ghee daalenge", modality="announced", quantity=grams(50))
    assert "UNSUPPORTED_PRECISION" in codes(validate_graph(rec(), [bad_claim], graph()))


def test_number_with_no_source_is_unsupported():
    g = graph(act("A1", mv("A1.m", "ghee", "use", grams(30)), evidence_ids=["V2"], status="observed"))
    assert "UNSUPPORTED_PRECISION" in codes(validate_graph(rec(), [], g))


def test_numbers_from_speech_observation_and_conversion_are_supported():
    g = graph(
        act("A1", mv("A1.m", "ghee", "declared_total", grams(0.1, "kg", sources=["S5"])), claim_ids=["C5"]),
        act("A2", mv("A2.m", "ghee", "use", spoons(2)), evidence_ids=["V1"], status="observed"),
    )
    c5 = claim("C5", "S5", "Maine total sau gram ghee liya tha", kind="inventory")
    assert "UNSUPPORTED_PRECISION" not in codes(validate_graph(rec(), [c5], g))


def test_hindi_number_words():
    assert D(125) in numbers_in_text("sawa sau gram")
    assert D("1.75") in numbers_in_text("paune do glass doodh")
    assert numbers_in_text("thoda sa paani daal do") == set()
    assert D(250) in numbers_in_text("ढाई सौ ग्राम")


def test_dropped_qualifier_is_flagged():
    r = rec()
    r.evidence.append(r.evidence[0].model_copy(update={"id": "S9", "text": "lagbhag sau gram cheeni"}))
    c = claim("C9", "S9", "lagbhag sau gram cheeni", quantity=grams(100))
    assert "QUALIFIER_DROPPED" in codes(validate_graph(r, [c], graph()))
    ok = claim("C9", "S9", "lagbhag sau gram cheeni", quantity=QApprox(value=D(100), unit="g"))
    assert "QUALIFIER_DROPPED" not in codes(validate_graph(r, [ok], graph()))


def test_intention_is_not_proof_of_execution():
    c1 = claim("C1", "S1", "Ab thoda ghee daalenge", modality="announced")
    g = graph(use("A1", "ghee", QQualitative(phrase="thoda"), claim_ids=["C1"]))
    assert "EXECUTION_UNSUPPORTED" in codes(validate_graph(rec(), [c1], g))
    # The same announcement with a visible transfer is supported.
    g2 = graph(use("A1", "ghee", QQualitative(phrase="thoda"), claim_ids=["C1"], evidence_ids=["V1"]))
    assert "EXECUTION_UNSUPPORTED" not in codes(validate_graph(rec(), [c1], g2))


def test_habitual_statement_and_observed_without_observation():
    habit = claim("C1", "S5", "I usually use 150 g", context="habitual")
    g = graph(use("A1", "ghee", grams(100), claim_ids=["C1"]))
    assert "EXECUTION_UNSUPPORTED" in codes(validate_graph(rec(), [habit], g))
    g2 = graph(use("A1", "ghee", QQualitative(phrase="thoda"), status="observed", evidence_ids=["S1"]))
    assert "EXECUTION_UNSUPPORTED" in codes(validate_graph(rec(), [], g2))


def test_negated_statement_against_footage_is_disputed():
    c = claim("C1", "S4", "Cheeni abhi mat daalna", modality="negated")
    g = graph(
        use(
            "A1",
            "sugar",
            QQualitative(phrase="some"),
            claim_ids=["C1"],
            evidence_ids=["V3"],
            status="observed",
        )
    )
    assert "EXECUTION_DISPUTED" in codes(validate_graph(rec(), [c], g))


def test_reference_integrity():
    g = graph(
        act(
            "A1",
            mv("A1.m", "ghee", "use", spoons(2), claim_ids=["C404"], evidence_ids=["S404"]),
            child_ids=["A404"],
            uncertainty_ids=["U404"],
            evidence_ids=["V1"],
            status="observed",
        ),
        edges=[edge("A1", "X404", "before")],
    )
    d = validate_graph(rec(), ClaimSet(claims=[]), g)
    dangling = {i for x in d if x.code == "DANGLING_REF" for i in x.ids}
    assert {"C404", "S404", "A404", "U404", "X404"} <= dangling
    g2 = graph(act("A1", mv("A1.m", "nobatch", "use", spoons(1)), evidence_ids=["V1"], status="observed"))
    g2 = g2.model_copy(update={"entities": []})
    assert "DANGLING_REF" in codes(validate_graph(rec(), [], g2))


def test_quote_must_come_from_source():
    c = claim("C1", "S2", "x", quote="teen chamach")
    assert "QUOTE_MISMATCH" in codes(validate_graph(rec(), [c], graph()))


def test_duplicate_actions_sharing_a_claim_or_load():
    c2 = claim("C2", "S2", "Ye do chamach ghee daal diye")
    g = graph(
        use("A1", "ghee", spoons(2), claim_ids=["C2"], evidence_ids=["V1"]),
        use("A2", "ghee", spoons(2), claim_ids=["C2"]),
    )
    assert "DUPLICATE_ACTION" in codes(validate_graph(rec(), [c2], g))
    g2 = graph(
        use("A1", "ghee", spoons(2), evidence_ids=["V1"], claim_ids=["C2"]),
        use("A2", "oil", spoons(2), evidence_ids=["V1"], claim_ids=["C2b"]),
    )
    c2b = claim("C2b", "S2", "Ye do chamach ghee daal diye")
    assert "SHARED_LOAD" in codes(validate_graph(rec(), [c2, c2b], g2))
    # Linked as one occurrence: not a duplicate.
    g3 = graph(
        use("A1", "ghee", spoons(2), claim_ids=["C2"], evidence_ids=["V1"]),
        use("A2", "ghee", spoons(2), claim_ids=["C2"]),
        edges=[edge("A1", "A2", "same_occurrence")],
    )
    assert "DUPLICATE_ACTION" not in codes(validate_graph(rec(), [c2], g3))


def test_structural_checks_included():
    g = graph(
        declare("A", "g1", grams(1)),
        declare("B", "g1", grams(1)),
        edges=[edge("A", "B", "supersedes"), edge("B", "A", "supersedes")],
    )
    assert "CORRECTION_CYCLE" in codes(validate_graph(None, None, g))
    assert exact(free(replay_ledger(halwa_graph()), "ghee-1"), 0) is False

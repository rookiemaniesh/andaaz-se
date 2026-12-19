"""Recording loading, named diagnostics and source index (plan section 4)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from andaaz.evidence import EvidenceIndex, load_quantity, load_recording, source_index, validate_model
from andaaz.schemas import ActionGraph, FrameIndex, FrameRef, QUnknown, Severity

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "halwa-01" / "recording.json"


def base():
    return json.loads(FIXTURE.read_text())


def codes(diags):
    return {d.code for d in diags}


def test_fixture_loads_cleanly():
    rec, diags = load_recording(FIXTURE.read_text())
    assert rec is not None and not diags
    assert len(rec.evidence) == 10
    idx = source_index(rec)
    assert idx["S5"].text == "Maine total sau gram ghee liya tha"
    assert idx["G1"].kind == "gap"
    assert list(idx)[0] == "S1"


def _with(item):
    raw = base()
    raw["evidence"].append(item)
    return raw


def speech(eid="X1", **kw):
    return {"kind": "speech", "id": eid, "start_ms": 100, "end_ms": 200, "text": "x", **kw}


def test_invalid_range_is_named_and_item_rejected():
    rec, diags = load_recording(_with(speech(start_ms=300, end_ms=200)))
    assert codes(diags) == {"RANGE_INVALID"}
    assert "X1" not in {e.id for e in rec.evidence}
    assert len(rec.evidence) == 10


def test_negative_time_is_range_invalid():
    _, diags = load_recording(_with(speech(start_ms=-5)))
    assert codes(diags) == {"RANGE_INVALID"}


def test_beyond_duration_is_range_invalid():
    _, diags = load_recording(_with(speech(start_ms=39000, end_ms=41000)))
    assert codes(diags) == {"RANGE_INVALID"}


def test_malformed_numbers_rejected_explicit_unknown_kept():
    q = {"kind": "displayed_text", "id": "T", "start_ms": 0, "end_ms": 10, "text": "100 g ghee"}
    bad = {
        "neg": {"kind": "exact", "value": -5, "unit": "g"},
        "str": {"kind": "exact", "value": "100", "unit": "g"},
        "bool": {"kind": "exact", "value": True, "unit": "g"},
        "nan": {"kind": "exact", "value": float("nan"), "unit": "g"},
        "inf": {"kind": "exact", "value": float("inf"), "unit": "g"},
        "contradictory": {"kind": "interval", "low": 5, "high": 2, "unit": "g"},
    }
    for name, quantity in bad.items():
        rec, diags = load_recording(_with({**q, "id": f"T{name}", "quantity": quantity}))
        assert codes(diags) == {"NUMBER_INVALID"}, name
        assert f"T{name}" not in {e.id for e in rec.evidence}
    _, diags = load_recording(_with({**q, "quantity": {"kind": "exact", "unit": "g"}}))
    assert codes(diags) == {"FIELD_MISSING"}
    _, diags = load_recording(_with({**q, "quantity": {"kind": "exact", "value": 5, "unit": "g", "low": 1}}))
    assert codes(diags) == {"FIELD_UNKNOWN"}
    rec, diags = load_recording(_with({**q, "quantity": {"kind": "unknown", "reason": "not shown"}}))
    assert not diags
    assert isinstance(rec.evidence[-1].quantity, QUnknown)


def test_nan_and_infinity_in_raw_json_text():
    text = FIXTURE.read_text().replace('"count": 2', '"count": NaN')
    rec, diags = load_recording(text)
    assert codes(diags) == {"NUMBER_INVALID"}
    assert "V1" not in {e.id for e in rec.evidence}
    q, d = load_quantity({"kind": "exact", "value": float("inf"), "unit": "g"})
    assert q is None and codes(d) == {"NUMBER_INVALID"}
    q, d = load_quantity({"kind": "unknown"})
    assert isinstance(q, QUnknown) and not d


def test_float_json_parsed_exactly():
    rec, _ = load_recording(
        json.dumps(
            _with(
                {
                    "kind": "displayed_text",
                    "id": "T",
                    "start_ms": 0,
                    "end_ms": 9,
                    "text": "0.1",
                    "quantity": {"kind": "exact", "value": 0.1, "unit": "g"},
                }
            )
        )
    )
    assert str(rec.evidence[-1].quantity.value) == "0.1"


def test_duplicate_ids_identical_vs_conflicting():
    raw = base()
    raw["evidence"].append(copy.deepcopy(raw["evidence"][0]))
    rec, diags = load_recording(raw)
    assert codes(diags) == {"DUPLICATE_ID"} and diags[0].severity == Severity.warning
    assert [e.id for e in rec.evidence].count("S1") == 1
    raw = base()
    clash = copy.deepcopy(raw["evidence"][0])
    clash["text"] = "something else"
    raw["evidence"].append(clash)
    rec, diags = load_recording(raw)
    assert codes(diags) == {"DUPLICATE_ID"} and diags[0].severity == Severity.error
    assert "S1" not in {e.id for e in rec.evidence}


def test_dangling_references():
    raw = base()
    raw["evidence"][1]["measurement"] = {"method": "scale", "calibration_refs": ["NOPE"]}
    _, diags = load_recording(raw)
    assert codes(diags) == {"DANGLING_REF"}
    frames = FrameIndex(
        recording_id="halwa-01", rate_fps=2.0, frames=[FrameRef(frame_id="F3400", pts_ms=3400)]
    )
    _, diags = load_recording(base(), frame_index=frames)
    assert codes(diags) == {"DANGLING_REF"}
    assert {"F4900", "F6100", "F28500", "F29400"} <= {i for d in diags for i in d.ids}


def test_strict_mode_and_top_level_errors():
    rec, diags = load_recording(_with(speech(start_ms=300, end_ms=200)), strict=True)
    assert rec is None and codes(diags) == {"RANGE_INVALID"}
    assert load_recording("{not json")[0] is None
    assert codes(load_recording("{not json")[1]) == {"JSON_INVALID"}
    assert codes(load_recording({"recording_id": "x"})[1]) == {"FIELD_MISSING"}
    assert codes(load_recording({"recording_id": "bad id!", "evidence": []})[1]) == {"SCHEMA_INVALID"}
    rec, diags = load_recording(_with({"kind": "smell", "id": "Z", "start_ms": 0, "end_ms": 1}))
    assert codes(diags) == {"EVIDENCE_KIND_INVALID"}


def test_missing_modality_degrades_gracefully():
    raw = base()
    raw["evidence"] = [e for e in raw["evidence"] if e["kind"] == "speech"]
    rec, diags = load_recording(raw)
    assert rec is not None and not diags


def test_evidence_index_lookups():
    rec, _ = load_recording(base())
    idx = EvidenceIndex(rec)
    assert idx.kind("V1") == "observation"
    assert "count 2 spoonful" in idx.text("V1")
    assert [e.id for e in idx.overlapping(3000, 8000)] == ["S1", "V1", "S2"]
    assert idx.get("nope") is None


def test_validate_model_names_graph_errors():
    g, diags = validate_model(
        ActionGraph,
        {
            "recording_id": "r",
            "actions": [
                {
                    "id": "A1",
                    "predicate": "add",
                    "execution_status": "observed",
                    "movements": [
                        {
                            "id": "M1",
                            "batch_ref": "ghee",
                            "role": "use",
                            "amount": {"kind": "exact", "value": "30", "unit": "g"},
                        }
                    ],
                }
            ],
        },
    )
    assert g is None and codes(diags) == {"NUMBER_INVALID"}

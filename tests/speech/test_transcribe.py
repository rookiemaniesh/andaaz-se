"""Transcribe parsing and section 20.3 diagnostics from recorded output (no AWS)."""

from __future__ import annotations

import json
from pathlib import Path

from andaaz.runtime import LocalStore, RunContext
from andaaz.schemas import Artifact, RecordingInput, SourceManifest, StreamInfo
from andaaz.speech.transcribe import parse_transcript, speech_diagnostics, transcribe

FIX = Path(__file__).parents[1] / "fixtures" / "papaya-01"


def _item(word, start, end, conf=0.95, spk="spk_0", lang="hi-IN"):
    return {"type": "pronunciation", "start_time": f"{start:.3f}", "end_time": f"{end:.3f}",
            "alternatives": [{"content": word, "confidence": str(conf)}], "speaker_label": spk,
            "language_code": lang}


def _punct(p):
    return {"type": "punctuation", "alternatives": [{"content": p, "confidence": "0.0"}]}


def _raw(items):
    return {"results": {"items": items, "language_codes": [{"language_code": "hi-IN"}]}}


def test_parse_recorded_papaya_transcript():
    raw = json.loads((FIX / "transcribe_raw.json").read_text())
    spans = parse_transcript(raw)
    assert len(spans) >= 40
    assert all(s.end_ms > s.start_ms for s in spans)
    assert [s.start_ms for s in spans] == sorted(s.start_ms for s in spans)
    assert len({s.id for s in spans}) == len(spans)
    # Original script preserved (Devanagari), no translation invented.
    assert any("\u0900" <= ch <= "\u097f" for ch in spans[0].text)
    assert all(s.translation_en is None for s in spans)
    for s in spans:
        assert s.words and s.words[0].start_ms == s.start_ms
        assert all(w.confidence is not None and w.language == "hi-IN" for w in s.words)
        assert s.end_ms - s.start_ms <= 12_000 + 2_000


def test_speech_fixture_matches_parser():
    art = Artifact[RecordingInput].model_validate(json.loads((FIX / "speech.json").read_text()),
                                                  context={"trusted_artifact": True})
    spans = [e for e in art.payload.evidence if e.kind == "speech"]
    raw = json.loads((FIX / "transcribe_raw.json").read_text())
    assert [s.id for s in spans] == [s.id for s in parse_transcript(raw)]
    codes = {d.code for d in art.diagnostics}
    assert "asr_low_confidence_negation" in codes  # a doubtful "nahin" is flagged, not resolved


def test_offset_applied_and_splits():
    raw = _raw([_item("ab", 0.0, 0.3), _item("ghee", 0.35, 0.7), _punct("."),
                _item("thoda", 0.8, 1.1), _item("sa", 2.5, 2.7),  # pause > 700 ms splits
                _item("haan", 2.8, 3.0, spk="spk_1")])            # speaker change splits
    spans = parse_transcript(raw, offset_ms=1000)
    assert [s.text for s in spans] == ["ab ghee.", "thoda", "sa", "haan"]
    assert spans[0].start_ms == 1000 and spans[0].id == "S001000"
    assert spans[-1].speaker == "spk_1"


def test_suspects_flagged():
    raw = _raw([_item("do", 0.0, 0.2, conf=0.31), _item("chammach", 0.25, 0.6), _punct("."),
                _item("मत", 1.0, 1.2, conf=0.4), _item("डालना", 1.25, 1.6), _punct("."),
                *[_item("subscribe", 2 + i * 0.3, 2.25 + i * 0.3) for i in range(4)], _punct("."),
                _item("bas", 20.0, 20.3)])
    spans = parse_transcript(raw)
    codes = [d.code for d in speech_diagnostics(spans, duration_ms=21_000)]
    assert "asr_low_confidence_number" in codes
    assert "asr_low_confidence_negation" in codes
    assert "asr_repetition_loop" in codes
    assert "asr_long_gap" in codes
    # Diagnostics carry IDs and codes, never the transcript words.
    for d in speech_diagnostics(spans, duration_ms=21_000):
        assert "subscribe" not in d.message and "मत" not in d.message


def test_missing_audio_yields_gap_not_silence(tmp_path):
    ctx = RunContext("silent", "t1", LocalStore(tmp_path), offline=True)
    m = SourceManifest(recording_id="silent", original_ref="k", content_sha256="0" * 64, duration_ms=5000,
                       has_audio=False, streams=[StreamInfo(index=0, codec_type="video", codec_name="h264")])
    art = transcribe(ctx, m)
    (gap,) = art.payload.evidence
    assert gap.kind == "gap" and gap.gap_kind == "missing_audio" and gap.end_ms == 5000

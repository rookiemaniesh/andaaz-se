"""Amazon Transcribe batch job → sentence/pause-level ``SpeechEvidence`` (section 4, 20.3).

- Uploads ``media/audio.wav`` to a private dev/prod bucket, starts a job with
  IdentifyMultipleLanguages (hi-IN, en-IN) and speaker labels, polls, and parses word items.
- Keeps the script Transcribe returns (Devanagari for hi-IN, Latin for en-IN). No translation.
- Times are recording-relative: audio.wav time + ``audio_offset_ms(manifest)``.
- Flags section 20.3 suspects as diagnostics (IDs and codes only, never transcript text).
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
import wave
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from andaaz.runtime import RunContext
from andaaz.schemas import (
    Artifact,
    AsrAlternative,
    Diagnostic,
    GapEvidence,
    RecordingInput,
    Severity,
    SourceManifest,
    SpeechEvidence,
    Stage,
    Word,
)
from andaaz.video.ingest import AUDIO_KEY, audio_offset_ms

TRANSCRIPT_VERSION = "transcribe-batch.v1"
DEFAULT_LANGUAGES = ("hi-IN", "en-IN")

# Span segmentation
SENTENCE_END = {".", "?", "!", "।", "॥"}
PAUSE_SPLIT_MS = 700
MAX_SPAN_MS = 12_000

# Diagnostics thresholds
LOW_CONF = 0.6
LONG_GAP_MS = 6_000
ACTIVE_RMS_DBFS = -38.0

_NUMBER_WORDS = {
    # Romanized Hindi / English
    "ek", "do", "teen", "char", "chaar", "paanch", "panch", "chhe", "che", "saat", "aath", "nau", "das",
    "bees", "pachas", "sau", "hazaar", "aadha", "adha", "dedh", "dhai", "sawa", "paune", "half",
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "hundred",
    "quarter", "dozen",
    # Devanagari
    "एक", "दो", "तीन", "चार", "पांच", "पाँच", "छह", "छः", "सात", "आठ", "नौ", "दस", "बीस", "पचास",
    "सौ", "हज़ार", "हजार", "आधा", "आधी", "डेढ़", "ढाई", "सवा", "पौने", "पाव",
}
_NEGATION_WORDS = {"nahi", "nahin", "na", "mat", "no", "not", "don't", "never", "bina",
                   "नहीं", "नही", "ना", "न", "मत", "बिना"}
_DIGITS = re.compile(r"[0-9०-९]")


@dataclass
class TranscribeConfig:
    bucket: str
    prefix: str = "transcribe"
    languages: tuple[str, ...] = DEFAULT_LANGUAGES
    max_speakers: int = 2
    vocabulary_names: dict[str, str] | None = None  # language code -> custom vocabulary name
    poll_seconds: float = 10.0
    timeout_seconds: float = 1200.0


# ---------------------------------------------------------------------------
# Live job
# ---------------------------------------------------------------------------


def job_name_for(manifest: SourceManifest) -> str:
    return f"andaaz-{manifest.recording_id}-{manifest.content_sha256[:16]}"[:200]


def run_transcribe_job(session, ctx: RunContext, manifest: SourceManifest,
                       cfg: TranscribeConfig) -> dict[str, Any]:
    """Upload audio, start (or reuse) the job, poll, and return the raw Transcribe JSON."""
    s3 = session.client("s3")
    tr = session.client("transcribe")
    audio_path = Path(ctx.store.local_path(ctx.key(AUDIO_KEY)))
    key = f"{cfg.prefix}/{manifest.recording_id}/{manifest.content_sha256[:16]}/audio.wav"
    s3.upload_file(str(audio_path), cfg.bucket, key, ExtraArgs={"ServerSideEncryption": "AES256"})
    name = job_name_for(manifest)
    out_key = f"{cfg.prefix}/{manifest.recording_id}/{manifest.content_sha256[:16]}/result.json"

    existing = None
    try:
        existing = tr.get_transcription_job(TranscriptionJobName=name)["TranscriptionJob"]
    except tr.exceptions.BadRequestException:
        existing = None
    if existing is None or existing["TranscriptionJobStatus"] == "FAILED":
        if existing is not None:
            name = f"{name}-r{int(time.time())}"
        kwargs: dict[str, Any] = dict(
            TranscriptionJobName=name,
            Media={"MediaFileUri": f"s3://{cfg.bucket}/{key}"},
            MediaFormat="wav",
            IdentifyMultipleLanguages=True,
            LanguageOptions=list(cfg.languages),
            OutputBucketName=cfg.bucket,
            OutputKey=out_key,
            Settings={"ShowSpeakerLabels": True, "MaxSpeakerLabels": cfg.max_speakers},
        )
        if cfg.vocabulary_names:
            kwargs["LanguageIdSettings"] = {lang: {"VocabularyName": v}
                                            for lang, v in cfg.vocabulary_names.items()}
        tr.start_transcription_job(**kwargs)

    deadline = time.monotonic() + cfg.timeout_seconds
    while True:
        job = tr.get_transcription_job(TranscriptionJobName=name)["TranscriptionJob"]
        status = job["TranscriptionJobStatus"]
        if status == "COMPLETED":
            break
        if status == "FAILED":
            raise RuntimeError(f"transcription job {name} failed: {job.get('FailureReason')}")
        if time.monotonic() > deadline:
            raise TimeoutError(f"transcription job {name} still {status}")
        time.sleep(cfg.poll_seconds)
    body = s3.get_object(Bucket=cfg.bucket, Key=out_key)["Body"].read()
    raw = json.loads(body)
    raw["_andaaz_job"] = {"job_name": name, "languages": list(cfg.languages),
                          "identified": job.get("LanguageCodes")}
    return raw


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


@dataclass
class _Tok:
    text: str
    start_ms: int | None
    end_ms: int | None
    confidence: float | None
    speaker: str | None
    language: str | None
    punctuation: bool
    alternatives: list[tuple[str, float | None]]


def _ms(value: Any) -> int | None:
    if value in (None, ""):
        return None
    return int(round(float(value) * 1000))


def _speaker_map(raw: dict[str, Any]) -> dict[str, str]:
    """Map item start times to speaker labels (older outputs keep labels in speaker_labels)."""
    out: dict[str, str] = {}
    for seg in (raw.get("results", {}).get("speaker_labels") or {}).get("segments", []):
        for it in seg.get("items", []):
            out[str(it.get("start_time"))] = it.get("speaker_label")
    return out


def _tokens(raw: dict[str, Any], offset_ms: int) -> list[_Tok]:
    res = raw.get("results", {})
    spk = _speaker_map(raw)
    toks: list[_Tok] = []
    for it in res.get("items", []):
        alts = it.get("alternatives") or [{}]
        best = alts[0]
        conf = best.get("confidence")
        conf_f = float(conf) if conf not in (None, "") else None
        is_p = it.get("type") == "punctuation"
        st, en = _ms(it.get("start_time")), _ms(it.get("end_time"))
        toks.append(_Tok(
            text=best.get("content", ""),
            start_ms=None if st is None else st + offset_ms,
            end_ms=None if en is None else en + offset_ms,
            confidence=conf_f, punctuation=is_p,
            speaker=it.get("speaker_label") or spk.get(str(it.get("start_time"))),
            language=it.get("language_code"),
            alternatives=[(a.get("content", ""), float(a["confidence"]) if a.get("confidence") not in
                           (None, "") else None) for a in alts[1:]],
        ))
    return toks


def _join(words: list[_Tok]) -> str:
    out = ""
    for t in words:
        if t.punctuation or not out:
            out += t.text
        else:
            out += " " + t.text
    return out


def parse_transcript(raw: dict[str, Any], *, offset_ms: int = 0, recording_id: str = "rec",
                     pause_split_ms: int = PAUSE_SPLIT_MS, max_span_ms: int = MAX_SPAN_MS,
                     ) -> list[SpeechEvidence]:
    """Group word items into spans at sentence punctuation, pauses, speaker changes and a max length."""
    toks = _tokens(raw, offset_ms)
    spans: list[list[_Tok]] = []
    cur: list[_Tok] = []
    last_word: _Tok | None = None

    def flush() -> None:
        nonlocal cur
        if any(not t.punctuation for t in cur):
            spans.append(cur)
        cur = []

    for t in toks:
        if t.punctuation:
            if cur:
                cur.append(t)
                if t.text in SENTENCE_END:
                    flush()
            continue
        if last_word is not None and cur and t.start_ms is not None and last_word.end_ms is not None:
            first = next(x for x in cur if not x.punctuation)
            if (t.start_ms - last_word.end_ms >= pause_split_ms
                    or (t.speaker and last_word.speaker and t.speaker != last_word.speaker)
                    or (first.start_ms is not None and t.end_ms - first.start_ms > max_span_ms)):
                flush()
        cur.append(t)
        last_word = t
    flush()

    out: list[SpeechEvidence] = []
    used: Counter[str] = Counter()
    for span in spans:
        words = [t for t in span if not t.punctuation and t.start_ms is not None]
        if not words:
            continue
        start = words[0].start_ms
        end = max(w.end_ms for w in words)
        if end <= start:
            end = start + 1
        langs = Counter(w.language for w in words if w.language)
        speakers = Counter(w.speaker for w in words if w.speaker)
        confs = [w.confidence for w in words if w.confidence is not None]
        sid = f"S{start:06d}"
        used[sid] += 1
        if used[sid] > 1:
            sid = f"{sid}.{used[sid] - 1}"
        alts = []
        for w in words:
            for text, score in w.alternatives:
                alts.append(AsrAlternative(text=f"{w.start_ms}:{text}", score=score))
        out.append(SpeechEvidence(
            id=sid, start_ms=start, end_ms=end, text=_join(span),
            speaker=speakers.most_common(1)[0][0] if speakers else None,
            language=langs.most_common(1)[0][0] if langs else None,
            words=[Word(text=w.text, start_ms=w.start_ms, end_ms=max(w.end_ms, w.start_ms + 1),
                        confidence=w.confidence, language=w.language) for w in words],
            asr_alternatives=alts,
            transcript_version=TRANSCRIPT_VERSION,
            confidence=round(sum(confs) / len(confs), 4) if confs else None,
        ))
    return out


# ---------------------------------------------------------------------------
# Section 20.3 suspects
# ---------------------------------------------------------------------------


def _norm(text: str) -> str:
    """Lower-case and drop punctuation/symbols. Keeps Devanagari vowel signs (category M)."""
    return "".join(ch for ch in text.lower() if not unicodedata.category(ch).startswith(("P", "S"))).strip()


def audio_rms_dbfs(wav_path: Path, start_ms: int, end_ms: int, offset_ms: int = 0) -> float | None:
    """RMS level (dBFS) of a 16-bit mono WAV between recording times (None if unreadable)."""
    try:
        with wave.open(str(wav_path), "rb") as w:
            rate = w.getframerate()
            a = max(0, int((start_ms - offset_ms) * rate / 1000))
            b = max(a, int((end_ms - offset_ms) * rate / 1000))
            w.setpos(min(a, w.getnframes()))
            data = np.frombuffer(w.readframes(b - a), dtype=np.int16)
    except (wave.Error, OSError):
        return None
    if data.size == 0:
        return None
    rms = float(np.sqrt(np.mean((data.astype(np.float64) / 32768.0) ** 2)))
    return 20 * np.log10(max(rms, 1e-9))


def speech_diagnostics(spans: list[SpeechEvidence], *, duration_ms: int | None = None,
                       wav_path: Path | None = None, offset_ms: int = 0) -> list[Diagnostic]:
    diags: list[Diagnostic] = []

    def add(code: str, sev: Severity, msg: str, ids: list[str]) -> None:
        diags.append(Diagnostic(code=code, severity=sev, message=msg, ids=ids, stage=Stage.transcribe))

    # Prolonged repetition: identical consecutive spans or a word n-gram looping within a span.
    for a, b in zip(spans, spans[1:], strict=False):
        if _norm(a.text) and _norm(a.text) == _norm(b.text):
            add("asr_repeated_span", Severity.warning, "consecutive spans have identical text", [a.id, b.id])
    for s in spans:
        toks = [_norm(w.text) for w in s.words]
        for n in (1, 2, 3):
            if len(toks) < 3 * n:
                continue
            for i in range(len(toks) - 3 * n + 1):
                g = toks[i:i + n]
                if g == toks[i + n:i + 2 * n] == toks[i + 2 * n:i + 3 * n] and any(g):
                    add("asr_repetition_loop", Severity.warning,
                        f"a {n}-word sequence repeats 3+ times in a row", [s.id])
                    break
            else:
                continue
            break

    # Long gaps (and whether audio was active inside them).
    edges = [(0, None)] + [(s.end_ms, s.id) for s in spans]
    starts = [(s.start_ms, s.id) for s in spans] + ([(duration_ms, None)] if duration_ms else [])
    for (gap_start, prev_id), (gap_end, next_id) in zip(edges, starts, strict=False):
        if gap_end - gap_start >= LONG_GAP_MS:
            level = audio_rms_dbfs(wav_path, gap_start, gap_end, offset_ms) if wav_path else None
            active = level is not None and level > ACTIVE_RMS_DBFS
            ids = [i for i in (prev_id, next_id) if i]
            add("asr_long_gap_with_audio" if active else "asr_long_gap",
                Severity.warning if active else Severity.info,
                f"no words for {(gap_end - gap_start) / 1000:.1f} s at {gap_start}-{gap_end} ms"
                + (f" while audio is active ({level:.0f} dBFS)" if active else ""), ids)

    # Low-confidence numbers and negations.
    for s in spans:
        for w in s.words:
            t = _norm(w.text)
            kind = ("number" if (t in _NUMBER_WORDS or _DIGITS.search(t)) else
                    "negation" if t in _NEGATION_WORDS else None)
            if kind and w.confidence is not None and w.confidence < LOW_CONF:
                add(f"asr_low_confidence_{kind}", Severity.warning,
                    f"{kind} word at {w.start_ms} ms has confidence {w.confidence:.2f}", [s.id])

    # Very low span confidence and brief language islands (info only: code-switching is normal).
    for s in spans:
        if s.confidence is not None and s.confidence < 0.5:
            add("asr_low_confidence_span", Severity.warning,
                f"mean word confidence {s.confidence:.2f}", [s.id])
    for a, b, c in zip(spans, spans[1:], spans[2:], strict=False):
        if (a.language and a.language == c.language and b.language and b.language != a.language
                and len(b.words) <= 2):
            add("asr_language_island", Severity.info,
                "short span in a different language between two same-language spans", [b.id])
    return diags


# ---------------------------------------------------------------------------
# Stage entry point
# ---------------------------------------------------------------------------


def build_speech_artifact(ctx: RunContext, manifest: SourceManifest, raw: dict[str, Any] | None,
                          *, model_id: str = "amazon-transcribe") -> Artifact[RecordingInput]:
    offset = audio_offset_ms(manifest)
    evidence: list[Any] = []
    diags: list[Diagnostic] = []
    if not manifest.has_audio or raw is None:
        evidence.append(GapEvidence(id="G-audio", start_ms=0, end_ms=manifest.duration_ms,
                                    gap_kind="missing_audio", affects="audio",
                                    note="no audio stream" if not manifest.has_audio else
                                    "transcription unavailable"))
        diags.append(Diagnostic(code="speech_unavailable", severity=Severity.warning,
                                message="no speech evidence; visual discovery continues independently",
                                stage=Stage.transcribe))
    else:
        spans = parse_transcript(raw, offset_ms=offset, recording_id=manifest.recording_id)
        evidence.extend(spans)
        wav = None
        try:
            wav = Path(ctx.store.local_path(ctx.key(AUDIO_KEY)))
            if not wav.exists():
                wav = None
        except Exception:
            wav = None
        diags.extend(speech_diagnostics(spans, duration_ms=manifest.duration_ms, wav_path=wav,
                                        offset_ms=offset))
        job = raw.get("_andaaz_job", {})
        langs = (raw.get("results", {}).get("language_codes")
                 or raw.get("results", {}).get("language_identification") or job.get("identified"))
        diags.append(Diagnostic(code="transcribe_job", severity=Severity.info,
                                message=f"job {job.get('job_name')} languages "
                                        f"{json.dumps(langs, ensure_ascii=False)[:300]}",
                                stage=Stage.transcribe))
    payload = RecordingInput(recording_id=manifest.recording_id, language_hint="hi-en",
                             duration_ms=manifest.duration_ms, media_ref=manifest.working_ref,
                             evidence=evidence)
    art = Artifact[RecordingInput](
        envelope=ctx.envelope(Stage.transcribe, inputs=[f"{manifest.recording_id}:{ctx.run_id}:ingest"],
                              model_id=model_id, prompt_version=TRANSCRIPT_VERSION,
                              hashes={"original": manifest.content_sha256}),
        payload=payload, diagnostics=diags)
    return art


def transcribe(ctx: RunContext, manifest: SourceManifest, *, cfg: TranscribeConfig | None = None,
               session=None, raw: dict[str, Any] | None = None) -> Artifact[RecordingInput]:
    """Speech evidence only. Pass ``raw`` (recorded Transcribe JSON) to run without AWS."""
    if raw is None and manifest.has_audio:
        if ctx.offline:
            raise RuntimeError("offline mode needs a recorded Transcribe result (raw=...)")
        if cfg is None:
            raise ValueError("TranscribeConfig with a bucket is required for a live job")
        if session is None:
            import boto3

            session = boto3.Session()
        raw = run_transcribe_job(session, ctx, manifest, cfg)
        ctx.store.put_bytes(ctx.run_key("transcribe.raw.json"),
                            json.dumps(raw, ensure_ascii=False).encode(), "application/json")
    art = build_speech_artifact(ctx, manifest, raw)
    ctx.save(art)
    return art

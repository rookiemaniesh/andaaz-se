"""Pass 1: extract atomic, source-quoted claims from speech and displayed text (plan section 5).

The model sees evidence as quoted JSON data and returns a slim schema (``XClaimSet``) with
model-local IDs and verbatim quotes. Code then:

1. verifies that every quote is a substring of the cited evidence text and records char offsets;
   a claim with no verifiable quote is dropped with a diagnostic;
2. checks that every number and metric unit the model proposes can be read from the quoted words
   (``andaaz.numwords``); unsupported precision is downgraded to the quoted phrase;
3. assigns stable, namespaced claim IDs (``<recording>:c:<evidence>:<n>``) that do not depend on
   model-local IDs, so reruns of the same output give the same IDs;
4. converts to the shared ``Claim`` / ``VisualQuestion`` contracts.

Long inputs are chunked on semantic boundaries with overlapping context spans; claims are
deduplicated across chunks by stable ID. A chunk whose model call fails becomes ``failed_spans``,
never invented claims.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Literal

from pydantic import Field, field_validator

from andaaz import numwords
from andaaz.model import ModelError, ModelRequest
from andaaz.prompts import load_prompt
from andaaz.referring import can_name_ingredient
from andaaz.runtime import RunContext
from andaaz.schemas import Argument as _Argument
from andaaz.schemas import (
    Artifact,
    ClaimContext,
    ClaimKind,
    ClaimSet,
    ClaimUncertainty,
    Diagnostic,
    DisplayedTextEvidence,
    ExprScale,
    ExprUnresolved,
    Guidance,
    InteractionRole,
    Modality,
    NonNegDec,
    QApprox,
    QCondition,
    QExact,
    QHouseholdCount,
    QInterval,
    QLowerBound,
    QQualitative,
    QRelative,
    QuantityRole,
    QUnknown,
    QUpperBound,
    RecordingInput,
    Scope,
    SensoryCue,
    Severity,
    SourceSpan,
    SpeechEvidence,
    Stage,
    Strict,
    VisualQuestion,
)
from andaaz.schemas import Claim as _Claim

PROMPT_NAME = "extraction"
PROMPT_VERSION = "v4"
MAX_FOCUS_SPANS = 14  # small chunks: Nova drifts from the schema on long answers
CONTEXT_OVERLAP = 3
SILENCE_BOUNDARY_MS = 4000

# Claim kinds that qualify an occurrence rather than mention it.
QUALIFIER_KINDS = {ClaimKind.condition, ClaimKind.prohibition, ClaimKind.outcome}

# Relative-amount encoding shared with Pass 2 (``resolution.bind_relative``).
REMAINDER_NOTE = "remainder:"
REMAINDER_CUE = re.compile(
    r"(?<![\w\u0900-\u097F])(baaki|baki|बाकी|बाक़ी|bacha hua|bachi hui|बचा हुआ|बची हुई|the rest|remaining)"
    r"(?![\w\u0900-\u097F])",
    re.I,
)
REFERENCE_NOTE = "reference:"


# ---------------------------------------------------------------------------
# Model-facing schema (slim, local IDs, verbatim quotes)
# ---------------------------------------------------------------------------


class XQuote(Strict):
    evidence_id: str
    quote: str


ARGUMENT_ROLES = ("ingredient", "tool", "container", "mixture", "destination", "source", "portion", "other")
# roles Nova invents, mapped onto the contract; anything else becomes "other" rather than failing a chunk
ROLE_SYNONYMS = {
    "object": "ingredient",
    "food": "ingredient",
    "item": "ingredient",
    "material": "ingredient",
    "theme": "ingredient",
    "patient": "ingredient",
    "vessel": "container",
    "utensil": "tool",
    "instrument": "tool",
    "target": "destination",
    "location": "destination",
    "goal": "destination",
    "origin": "source",
    "part": "portion",
    "amount": "other",
    "quantity": "other",
}


class XArgument(Strict):
    role: Literal["ingredient", "tool", "container", "mixture", "destination", "source", "portion", "other"]
    text: str
    normalized: str | None = None
    candidates: list[str] = []
    referring: bool = Field(
        False,
        description="true when the words only point at something (ussi, ye, isko, wo, sab, it, this, "
        "everything) instead of naming it; then leave normalized empty",
    )

    @field_validator("role", mode="before")
    @classmethod
    def _known_role(cls, v):
        if isinstance(v, str):
            v = v.strip().lower()
            return v if v in ARGUMENT_ROLES else ROLE_SYNONYMS.get(v, "other")
        return v


class XQuantity(Strict):
    kind: Literal[
        "exact",
        "approximate",
        "interval",
        "lower_bound",
        "upper_bound",
        "household_count",
        "qualitative",
        "condition",
        "relative",
        "unknown",
    ]
    phrase: str
    value: NonNegDec | None = None
    low: NonNegDec | None = None
    high: NonNegDec | None = None
    unit: str | None = None
    qualifier: str | None = None
    fill: Literal["level", "heaped", "partial", "unknown"] | None = None
    relation: Literal["remainder", "fraction_of", "more_than", "same_as", "other"] | None = None
    factor: NonNegDec | None = None
    reference: str | None = None
    condition: str | None = None


class XCue(Strict):
    channel: Literal["sight", "sound", "smell", "taste", "touch", "unknown"]
    phrase: str
    interpretation: str | None = None
    status: Literal["desired", "cook_reported"]
    beginner_check: str | None = None


class XAsrSuggestion(Strict):
    heard: str = Field(description="the words exactly as transcribed (must appear in the quoted span)")
    likely: str = Field(description="what the cook most likely said")
    meaning: str | None = Field(None, description="English meaning of the likely words")


ASR_PREFIX = "Possibly misheard: "
FUNCTION_WORDS = {
    "हूँ",
    "हूं",
    "है",
    "हैं",
    "रही",
    "रहा",
    "रहे",
    "देती",
    "देता",
    "देंगे",
    "दे",
    "दी",
    "दिया",
    "का",
    "के",
    "की",
    "को",
    "कर",
    "करके",
    "उसका",
    "इसका",
    "उसकी",
    "इसकी",
    "उसे",
    "इसे",
    "में",
    "से",
    "तो",
    "भी",
    "ये",
    "वो",
    "यह",
    "वह",
    "और",
    "लेना",
    "लेते",
    "लिया",
}
LOW_ASR_CONFIDENCE = 0.75
LOW_WORD_CONFIDENCE = 0.5


class XClaim(Strict):
    local_id: str
    quotes: list[XQuote]
    translation_en: str | None = None
    context: ClaimContext
    kind: ClaimKind
    modality: Modality
    predicate: str | None = None
    arguments: list[XArgument] = []
    quantity: XQuantity | None = None
    quantity_role: QuantityRole | None = None
    scope: Scope = Scope()
    cue: XCue | None = None
    guidance: Guidance | None = None
    interactions: list[InteractionRole] = []
    corrects: str | None = None
    correction_field: str | None = None
    missing_arguments: list[str] = []
    competing_meanings: list[str] = []
    unsupported_conversions: list[str] = []
    notes: str | None = None
    asr_correction: XAsrSuggestion | None = Field(
        None,
        description="only for spans marked low_confidence: a likely transcription error",
    )


class XVisualQuestion(Strict):
    claim_local_ids: list[str]
    trigger: str
    questions: list[str]
    priority: Literal["recipe_critical", "important", "coverage", "cosmetic"] = "important"


class XClaimSet(Strict):
    claims: list[XClaim]
    visual_questions: list[XVisualQuestion] = []


# ---------------------------------------------------------------------------
# Evidence helpers and chunking
# ---------------------------------------------------------------------------

TextEvidence = SpeechEvidence | DisplayedTextEvidence


def text_evidence(recording: RecordingInput) -> tuple[list[TextEvidence], list[Diagnostic]]:
    """Speech and displayed text in time order, with exact duplicates (overlapping ASR chunks) removed."""
    diags: list[Diagnostic] = []
    seen: dict[tuple[int, int, str], str] = {}
    out: list[TextEvidence] = []
    items = [e for e in recording.evidence if isinstance(e, SpeechEvidence | DisplayedTextEvidence)]
    for ev in sorted(items, key=lambda e: (e.start_ms, e.end_ms, e.id)):
        key = (ev.start_ms, ev.end_ms, ev.text.strip())
        if key in seen:
            diags.append(
                Diagnostic(
                    code="extraction.duplicate_evidence",
                    severity=Severity.info,
                    message="identical span skipped",
                    ids=[ev.id, seen[key]],
                    stage=Stage.extraction,
                )
            )
            continue
        seen[key] = ev.id
        out.append(ev)
    return out, diags


@dataclass
class Chunk:
    index: int
    focus: list[TextEvidence]
    context: list[TextEvidence] = field(default_factory=list)


def chunk_evidence(
    items: list[TextEvidence],
    recording: RecordingInput,
    max_focus: int | None = None,
    overlap: int = CONTEXT_OVERLAP,
) -> list[Chunk]:
    """Split on semantic boundaries: prefer cuts, missing audio and long silences near the size limit."""
    max_focus = max_focus or MAX_FOCUS_SPANS
    if len(items) <= max_focus:
        return [Chunk(0, list(items))]
    cuts = [
        (g.start_ms, g.end_ms)
        for g in recording.evidence
        if getattr(g, "kind", None) == "gap" and g.gap_kind in {"cut", "missing_audio", "unavailable"}
    ]

    def boundary_score(i: int) -> int:
        """Score for breaking *before* items[i]."""
        prev, cur = items[i - 1], items[i]
        score = min(cur.start_ms - prev.end_ms, 60_000)
        if any(prev.end_ms <= s <= cur.start_ms or s <= prev.end_ms < e for s, e in cuts):
            score += 120_000
        if cur.start_ms - prev.end_ms >= SILENCE_BOUNDARY_MS:
            score += 30_000
        return score

    chunks: list[Chunk] = []
    start = 0
    while start < len(items):
        end = min(start + max_focus, len(items))
        if end < len(items):
            lo = start + max(1, (2 * max_focus) // 3)
            end = max(range(lo, end + 1), key=lambda i: (boundary_score(i), i))
        ctx = items[max(0, start - overlap) : start]
        chunks.append(Chunk(len(chunks), items[start:end], ctx))
        start = end
    return chunks


def evidence_block(items: list[TextEvidence], role: str) -> str:
    lines = []
    for ev in items:
        row = {
            "id": ev.id,
            "kind": ev.kind,
            "role": role,
            "start_ms": ev.start_ms,
            "end_ms": ev.end_ms,
            "text": ev.text,
        }
        if isinstance(ev, SpeechEvidence):
            if ev.speaker:
                row["speaker"] = ev.speaker
            if ev.asr_alternatives:
                row["asr_alternatives"] = [a.text for a in ev.asr_alternatives[:3]]
            if ev.translation_en:
                row["translation_en"] = ev.translation_en
            low = [
                w.text for w in ev.words if w.confidence is not None and w.confidence < LOW_WORD_CONFIDENCE
            ]
            if (ev.confidence is not None and ev.confidence < LOW_ASR_CONFIDENCE) or low:
                row["low_confidence"] = low[:6] or True
        else:
            row["text_kind"] = ev.text_kind
            if ev.heading:
                row["heading"] = ev.heading
        lines.append(json.dumps(row, ensure_ascii=False))
    return "\n".join(lines)


def build_request(recording: RecordingInput, chunk: Chunk, n_chunks: int) -> ModelRequest:
    prompt = load_prompt(PROMPT_NAME, PROMPT_VERSION)
    parts = [
        f"Recording: {recording.recording_id} (language hint: {recording.language_hint or 'unknown'}). "
        f"Chunk {chunk.index + 1} of {n_chunks}.",
        'Extract claims only from spans with role "focus". Spans with role "context" are earlier '
        "material for resolving references; do not extract claims from them.",
        "<evidence>",
    ]
    if chunk.context:
        parts.append(evidence_block(chunk.context, "context"))
    parts.append(evidence_block(chunk.focus, "focus"))
    parts.append("</evidence>")
    parts.append("Return the result with the submit_result tool.")
    from andaaz.structured_items import with_schema

    return with_schema(
        ModelRequest(
            stage=Stage.extraction,
            prompt_version=prompt.id,
            system=prompt.text,
            user_text="\n".join(parts),
            role="reason",
            max_tokens=12000,
        ),
        XClaimSet,
    )


# ---------------------------------------------------------------------------
# Quote verification and quantity conversion
# ---------------------------------------------------------------------------


def _norm_with_map(text: str) -> tuple[str, list[int]]:
    """Lowercase, collapse whitespace and drop light punctuation, keeping a map to original offsets."""
    out: list[str] = []
    mapping: list[int] = []
    prev_space = True
    for i, ch in enumerate(text):
        c = ch.lower()
        if c.isspace() or c in ",.;:!?\"'“”‘’()-–—…":
            if not prev_space:
                out.append(" ")
                mapping.append(i)
            prev_space = True
            continue
        out.append(c)
        mapping.append(i)
        prev_space = False
    while out and out[-1] == " ":
        out.pop()
        mapping.pop()
    return "".join(out), mapping


def locate_quote(quote: str, text: str) -> tuple[int, int] | None:
    """Char offsets of ``quote`` in ``text``: exact, then case/space/punctuation-insensitive."""
    q = quote.strip()
    if not q:
        return None
    idx = text.find(q)
    if idx >= 0:
        return idx, idx + len(q)
    nt, mapping = _norm_with_map(text)
    nq, _ = _norm_with_map(q)
    if not nq:
        return None
    j = nt.find(nq)
    if j < 0:
        return None
    start = mapping[j]
    end = mapping[j + len(nq) - 1] + 1
    return start, end


# Words that change scope, identity or certainty. Used only to keep them inside a quoted span when a
# model trims them off; they never decide what a claim means.
SCOPE_WORDS = {
    "aur",
    "abhi",
    "pehle",
    "agar",
    "baaki",
    "baki",
    "waise",
    "vaise",
    "aaj",
    "lagbhag",
    "nahi",
    "nahin",
    "mat",
    "bhi",
    "phir",
    "sirf",
    "aur bhi",
    "और",
    "अभी",
    "पहले",
    "अगर",
    "बाकी",
    "बाक़ी",
    "वैसे",
    "आज",
    "लगभग",
    "नहीं",
    "मत",
    "भी",
    "फिर",
    "सिर्फ",
}
_WORD = re.compile(r"[\w\u0900-\u097F]+")


def extend_to_scope_words(text: str, start: int, end: int) -> tuple[int, int]:
    """Grow [start, end) to include an adjacent scope word on either side (one word each way)."""
    before = list(_WORD.finditer(text[:start]))
    if (
        before
        and before[-1].group(0).lower() in SCOPE_WORDS
        and not text[before[-1].end() : start].strip(" ")
    ):
        start = before[-1].start()
    after = _WORD.search(text, end)
    if after and after.group(0).lower() in SCOPE_WORDS and not text[end : after.start()].strip(" "):
        end = after.end()
    return start, end


# Hedges that make a spoken amount approximate. Checked after the model answers; they never invent a
# number, they only stop a hedged amount from being presented as exact.
HEDGE_WORDS = (
    "lagbhag",
    "लगभग",
    "jaisa",
    "jaise",
    "jaisi",
    "जैसा",
    "जैसे",
    "जैसी",
    "karib",
    "kareeb",
    "करीब",
    "क़रीब",
    "takriban",
    "तकरीबन",
    "around",
    "about",
    "approx",
    "approximately",
    "roughly",
    "almost",
    "करीबन",
    "आसपास",
    "aas paas",
)


def hedge_word(text: str) -> str | None:
    lowered = text.lower()
    for w in HEDGE_WORDS:
        if re.search(rf"(?<![\w\u0900-\u097F]){re.escape(w)}(?![\w\u0900-\u097F])", lowered):
            return w
    return None


def _asr_note(xc: XClaim, quoted: str, spans, recording: RecordingInput, diag) -> list[str]:
    """A suggested correction of the transcript, kept as a visible note with its source span."""
    a = xc.asr_correction
    if a is None or not a.heard.strip() or not a.likely.strip() or a.heard.strip() == a.likely.strip():
        return []
    ids = [s.evidence_id for s in spans]
    span_ev = [e for e in recording.evidence if e.id in ids and isinstance(e, SpeechEvidence)]
    texts = " ".join(e.text for e in span_ev)
    unsure = any(
        (e.confidence is not None and e.confidence < LOW_ASR_CONFIDENCE)
        or any(
            w.confidence is not None and w.confidence < LOW_WORD_CONFIDENCE and w.text in a.heard
            for w in e.words
        )
        for e in span_ev
    )
    heard, likely = (
        unicodedata.normalize("NFC", a.heard.strip()),
        unicodedata.normalize("NFC", a.likely.strip()),
    )
    similar = SequenceMatcher(None, heard, likely).ratio()
    # a mishearing sounds alike but is not a spelling variant or another inflection of the same word
    changed = set(heard.split()) ^ set(likely.split())
    plausible = (
        0.4 <= similar < 0.8
        and not (likely.startswith(heard) or heard.startswith(likely))
        and len(heard) >= 3
        and bool(changed - FUNCTION_WORDS)  # a grammar or pronoun swap is not a mishearing worth asking
    )
    if heard not in unicodedata.normalize("NFC", texts) or not unsure or not plausible:
        diag("extraction.asr_suggestion_dropped", "suggested mishearing does not match the transcript", ids)
        return []
    meaning = f" ({a.meaning.strip()})" if a.meaning and a.meaning.strip() else ""
    return [f"{ASR_PREFIX}“{a.heard.strip()}” → probably “{a.likely.strip()}”{meaning} [{', '.join(ids)}]"]


def _numbers_in(q: XQuantity) -> list[Decimal]:
    vals = [v for v in (q.value, q.low, q.high) if v is not None]
    if q.kind == "relative" and q.factor is not None:
        vals.append(q.factor)
    return vals


KITCHEN_MEASURES = {
    "spoon",
    "spoonful",
    "tablespoon",
    "teaspoon",
    "tbsp",
    "tsp",
    "chamach",
    "chammach",
    "cup",
    "katori",
    "bowl",
    "glass",
    "pinch",
    "chutki",
    "fistful",
    "handful",
    "mutthi",
    "ladle",
    "karchi",
    "piece",
    "tukda",
    "slice",
    "packet",
    "pack",
    "scoop",
    "drop",
    "bunch",
    "clove",
    "pod",
    "stick",
    "can",
    "tin",
    "jar",
    "plate",
    "bottle",
    "mug",
    "vati",
    "small",
    "medium",
    "large",
    "whole",
    "half",
    "leaf",
    "sachet",
}


def _kitchen_measure(unit: str) -> bool:
    """A household count measures something only in a vessel, utensil or piece (Devanagari kept)."""
    if not unit.isascii():
        return True
    words = re.findall(r"[a-z]+", unit.lower())
    return any(w in KITCHEN_MEASURES or w.rstrip("s") in KITCHEN_MEASURES for w in words)


def convert_quantity(q: XQuantity, sources: list[str], quoted: str) -> tuple[object, list[str], list[str]]:
    """Return (Quantity, diagnostic codes, unsupported-conversion notes)."""
    codes: list[str] = []
    notes: list[str] = []
    for v in _numbers_in(q):
        if not numwords.number_supported(v, quoted):
            codes.append("extraction.unsupported_number")
            notes.append(f"number {format(v, 'f')} is not readable from the quoted words")
            return QQualitative(phrase=q.phrase, sources=sources), codes, notes
    if numwords.is_metric_unit(q.unit) and not numwords.metric_unit_supported(quoted):
        codes.append("extraction.unsupported_unit")
        notes.append(f"unit {q.unit!r} is not stated in the quoted words")
        return QQualitative(phrase=q.phrase, sources=sources), codes, notes

    def need(*vals: object) -> bool:
        return all(v is not None for v in vals)

    k = q.kind
    hedge = hedge_word(quoted)
    # a romanised hedge ("lagbhag") is kept as said; a Devanagari one reads "about" in English text
    # (the cook's own words stay in the step's original wording)
    said = q.qualifier or hedge
    english = said if said and said.isascii() else ("about" if said else None)
    if hedge and k == "exact":
        k = "approximate"
        codes.append("extraction.hedged_amount")
    if k in {"approximate", "household_count"} and said:
        q = q.model_copy(update={"qualifier": english})
    metric = numwords.canonical_metric_unit(q.unit)
    if metric is not None and metric != q.unit:
        q = q.model_copy(update={"unit": metric})
    if k in {"exact", "approximate"} and q.unit and not numwords.is_measure_unit(q.unit):
        # "do chamach" is a count of the cook's own utensil, never an exact measure.
        codes.append("extraction.household_unit_normalized")
        qualifier = q.qualifier if k == "approximate" else None
        k = "household_count"
        q = q.model_copy(update={"qualifier": qualifier})
    if k == "exact" and need(q.value, q.unit):
        return QExact(value=q.value, unit=q.unit, sources=sources), codes, notes
    if k == "approximate" and need(q.value, q.unit):
        return QApprox(value=q.value, unit=q.unit, qualifier=q.qualifier, sources=sources), codes, notes
    if k == "interval" and need(q.low, q.high, q.unit):
        if q.high < q.low:
            codes.append("extraction.invalid_interval")
            return QQualitative(phrase=q.phrase, sources=sources), codes, notes
        return QInterval(low=q.low, high=q.high, unit=q.unit, sources=sources), codes, notes
    if k == "lower_bound" and need(q.value, q.unit):
        return QLowerBound(value=q.value, unit=q.unit, sources=sources), codes, notes
    if k == "upper_bound" and need(q.value, q.unit):
        return QUpperBound(value=q.value, unit=q.unit, sources=sources), codes, notes
    if k == "household_count" and need(q.value, q.unit) and not _kitchen_measure(q.unit):
        # "1 load of papaya": a count of something that is not a vessel or piece measures nothing
        codes.append("extraction.unit_not_a_measure")
        notes.append(f"{q.unit!r} is not a kitchen measure; the amount is left unstated")
        return QQualitative(phrase=q.phrase or quoted[:40], sources=sources), codes, notes
    if k == "household_count" and need(q.value, q.unit):
        return (
            QHouseholdCount(value=q.value, unit=q.unit, fill=q.fill, qualifier=q.qualifier, sources=sources),
            codes,
            notes,
        )
    if k == "qualitative":
        return QQualitative(phrase=q.phrase, sources=sources), codes, notes
    if k == "condition":
        return QCondition(condition=q.condition or q.phrase, sources=sources), codes, notes
    if k == "relative":
        ref = q.reference or "unstated reference"
        if q.relation == "remainder":
            expr = ExprUnresolved(note=f"{REMAINDER_NOTE} {ref}")
        elif q.relation == "fraction_of" and q.factor is not None:
            expr = ExprScale(factor=q.factor, operand=ExprUnresolved(note=f"{REFERENCE_NOTE} {ref}"))
        else:
            expr = ExprUnresolved(note=f"{q.relation or 'other'}: {ref}")
        return QRelative(expr=expr, sources=sources), codes, notes
    if k == "unknown":
        return QUnknown(reason=q.phrase, sources=sources), codes, notes
    codes.append("extraction.incomplete_quantity")
    return QQualitative(phrase=q.phrase, sources=sources), codes, notes


# ---------------------------------------------------------------------------
# Visual questions
# ---------------------------------------------------------------------------


def structural_questions(claim: _Claim) -> list[tuple[str, list[str], str]]:
    """Fallback questions derived from claim structure (never from a phrase list)."""
    out: list[tuple[str, list[str], str]] = []
    if claim.context != ClaimContext.current_batch:
        return out
    q = claim.quantity
    phrase = claim.original_text
    vague = {"qualitative", "household_count", "relative", "approximate"}
    if q is not None and q.kind in vague and getattr(q, "verified_capacity", None) is None:
        trig = getattr(q, "phrase", None) or phrase
        out.append(
            (
                trig,
                [
                    "Which vessel or utensil transfers the material, and where does it land?",
                    "How many loads or pours are visible? Is the utensil size or fill level visible?",
                ],
                "important",
            )
        )
    if claim.uncertainty.missing_arguments:
        out.append(
            (
                phrase,
                ["Which source, tool and destination interact at this moment? Which alternatives remain?"],
                "important",
            )
        )
    if claim.cue is not None and claim.cue.channel in {"sight", "unknown"}:
        out.append(
            (
                claim.cue.phrase,
                [
                    "What does the food look like just before the next action? "
                    "Which clear frame or short clip best shows it?"
                ],
                "important",
            )
        )
    if claim.kind == ClaimKind.action_mention and claim.modality in {Modality.announced, Modality.intended}:
        out.append((phrase, ["Is the announced action visibly carried out, and when?"], "coverage"))
    return out


# ---------------------------------------------------------------------------
# Conversion of one chunk
# ---------------------------------------------------------------------------


@dataclass
class _Built:
    claim: _Claim
    local_id: str
    corrects_local: str | None
    sort_key: tuple
    sample: int = 0


def _convert_chunk(
    recording: RecordingInput, chunk: Chunk, out: XClaimSet
) -> tuple[list[_Built], list[XVisualQuestion], list[Diagnostic]]:
    texts = {ev.id: ev for ev in chunk.focus + chunk.context}
    focus_ids = {ev.id for ev in chunk.focus}
    diags: list[Diagnostic] = []
    built: list[_Built] = []

    def diag(code: str, msg: str, ids: list[str], sev: Severity = Severity.warning) -> None:
        diags.append(Diagnostic(code=code, severity=sev, message=msg, ids=ids, stage=Stage.extraction))

    for xc in out.claims:
        spans: list[SourceSpan] = []
        for xq in xc.quotes:
            ev = texts.get(xq.evidence_id)
            if ev is None:
                diag(
                    "extraction.unknown_evidence", "quote cites evidence outside this chunk", [xq.evidence_id]
                )
                continue
            loc = locate_quote(xq.quote, ev.text)
            if loc is None:
                diag(
                    "extraction.quote_not_in_evidence",
                    "quote is not a substring of its evidence",
                    [xq.evidence_id],
                )
                continue
            start, end = extend_to_scope_words(ev.text, *loc)
            if (start, end) != loc:
                diag(
                    "extraction.quote_extended",
                    "quote extended to keep an adjacent scope word",
                    [xq.evidence_id],
                    Severity.info,
                )
            spans.append(
                SourceSpan(evidence_id=ev.id, char_start=start, char_end=end, quote=ev.text[start:end])
            )
        if not spans:
            diag("extraction.unsupported_claim", "claim dropped: no verifiable quote", [xc.local_id])
            continue
        if not any(s.evidence_id in focus_ids for s in spans):
            # Context-only claims belong to the previous chunk; the stable ID dedupes them anyway.
            continue
        # merge spans per evidence, keep time order
        spans.sort(key=lambda s: (texts[s.evidence_id].start_ms, s.char_start or 0))
        sources = list(dict.fromkeys(s.evidence_id for s in spans))
        quoted = " ".join(s.quote or "" for s in spans)
        original = " … ".join(s.quote or "" for s in spans)

        unc_notes = list(xc.unsupported_conversions)
        quantity = None
        if xc.quantity is not None:
            quantity, codes, notes = convert_quantity(xc.quantity, sources, quoted)
            for code in codes:
                if code in {"extraction.household_unit_normalized", "extraction.hedged_amount"}:
                    diag(
                        code, "count of a household utensil typed as household_count", sources, Severity.info
                    )
                else:
                    diag(code, "quantity downgraded to the quoted phrase", sources)
            unc_notes += notes
        elif cue := REMAINDER_CUE.search(quoted):
            # "Baaki aakhir mein": the rest of an earlier amount, even when the model left quantity empty
            quantity = QRelative(
                expr=ExprUnresolved(note=f"{REMAINDER_NOTE} {cue.group(0)}"), sources=sources
            )
            diag(
                "extraction.remainder_cue", "remainder word kept as a relative amount", sources, Severity.info
            )
        cue = None
        if xc.cue is not None:
            cue = SensoryCue(
                channel=xc.cue.channel,
                phrase=xc.cue.phrase,
                interpretation=xc.cue.interpretation,
                status=xc.cue.status,
                reporter="cook",
                beginner_check=xc.cue.beginner_check,
            )
        role = xc.quantity_role
        if xc.context == ClaimContext.habitual and role not in (None, QuantityRole.habit):
            role = QuantityRole.habit
        claim = _Claim(
            id="pending",
            sources=spans,
            original_text=original,
            translation_en=xc.translation_en,
            context=xc.context,
            kind=xc.kind,
            modality=xc.modality,
            predicate=xc.predicate,
            arguments=[
                _Argument(
                    role=a.role,
                    text=a.text,
                    normalized=a.normalized,
                    candidates=a.candidates,
                    referring=a.referring,
                )
                for a in xc.arguments
            ],
            quantity=quantity,
            quantity_role=role,
            scope=xc.scope,
            cue=cue,
            guidance=xc.guidance,
            interactions=xc.interactions,
            correction_field=xc.correction_field,
            uncertainty=ClaimUncertainty(
                missing_arguments=xc.missing_arguments,
                competing_meanings=xc.competing_meanings + _asr_note(xc, quoted, spans, recording, diag),
                unsupported_conversions=unc_notes,
                notes=xc.notes,
            ),
        )
        first = spans[0]
        built.append(
            _Built(
                claim,
                xc.local_id,
                xc.corrects,
                (
                    first.evidence_id,
                    first.char_start or 0,
                    first.char_end or 0,
                    str(xc.kind),
                    xc.predicate or "",
                ),
            )
        )
    return built, list(out.visual_questions), diags


def _assign_ids(recording_id: str, built: list[_Built]) -> None:
    """Stable IDs: ``<recording>:c:<first evidence>:<n>``, n ordered by span then kind."""
    groups: dict[str, list[_Built]] = defaultdict(list)
    for b in built:
        groups[b.sort_key[0]].append(b)
    for ev_id, items in groups.items():
        items.sort(key=lambda b: b.sort_key)
        for n, b in enumerate(items, 1):
            b.claim.id = f"{recording_id}:c:{ev_id}:{n}"


def _content_key(c: _Claim) -> str:
    data = c.model_dump(mode="json", exclude={"id", "corrects"})
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


MAX_PARALLEL = 8


def _diag(code: str, sev: Severity, msg: str, ids: list[str]) -> Diagnostic:
    return Diagnostic(code=code, severity=sev, message=msg, ids=ids, stage=Stage.extraction)


def _run_chunk(
    ctx: RunContext, recording: RecordingInput, chunk: Chunk, n_chunks: int, depth: int = 0, sample: int = 0
):
    """One chunk, salvaging valid claims; a failed or truncated chunk is split in half once.
    ``sample`` > 0 is an independent extra reading for self-consistency voting (never split)."""
    from andaaz.structured_items import complete_items

    ids = [ev.id for ev in chunk.focus]
    request = build_request(recording, chunk, n_chunks)
    if sample:
        request = replace(
            request,
            user_text=request.user_text + f"\n\n(Independent reading {sample + 1}.)",
            temperature=SAMPLE_TEMPERATURE,
        )
        depth = max(depth, 1)
    try:
        res = complete_items(ctx.model, request, XClaimSet)
    except ModelError as exc:
        res, error = None, str(exc)[:200]
    # a chunk of real speech with no claims at all is a silent failure, not an empty passage
    spoken = sum(1 for ev in chunk.focus if isinstance(ev, SpeechEvidence) and len(ev.text.split()) >= 3)
    empty = res is not None and not res.value.claims and spoken >= 3
    if empty:
        error = "no claims from a chunk of speech"
    if res is not None and not empty and not (res.truncated and len(chunk.focus) > 2 and depth == 0):
        d = [
            _diag("extraction.item_dropped", Severity.warning, f"{x.path}: {x.error[:160]}", ids)
            for x in res.dropped
        ]
        if res.repaired:
            d.append(
                _diag("extraction.items_repaired", Severity.info, f"{res.repaired} item(s) repaired", ids)
            )
        return [(chunk, res.value)], d, {res.model_id} if res.model_id else set(), []
    if depth == 0 and len(chunk.focus) > 1:
        half = len(chunk.focus) // 2
        first = Chunk(chunk.index, chunk.focus[:half], chunk.context)
        second = Chunk(
            chunk.index, chunk.focus[half:], (chunk.context + chunk.focus[:half])[-CONTEXT_OVERLAP:]
        )
        note = error if res is None or empty else "truncated"
        parts, d, model_ids, failed = (
            [],
            [
                _diag(
                    "extraction.chunk_split",
                    Severity.info,
                    f"chunk {chunk.index} retried in halves ({note})",
                    ids,
                )
            ],
            set(),
            [],
        )
        for sub in (first, second):
            p, d2, m2, f2 = _run_chunk(ctx, recording, sub, n_chunks, depth + 1)
            parts += p
            d += d2
            model_ids |= m2
            failed += f2
        return parts, d, model_ids, failed
    if empty:  # asked twice, still nothing: keep the empty answer, say so
        return (
            [(chunk, res.value)],
            [_diag("extraction.chunk_empty", Severity.warning, error, ids)],
            set(),
            [],
        )
    msg = "truncated output" if res is not None else error
    return (
        [],
        [_diag("extraction.chunk_failed", Severity.error, f"chunk {chunk.index} failed: {msg}", ids)],
        set(),
        ids,
    )


SAMPLE_TEMPERATURE = 0.4


def extraction_samples() -> int:
    """Independent readings per chunk (``ANDAAZ_EXTRACTION_SAMPLES``, default 3; 1 turns voting off)."""
    try:
        return max(1, min(5, int(os.environ.get("ANDAAZ_EXTRACTION_SAMPLES", "3"))))
    except ValueError:
        return 3


_NUMERIC = {"exact", "approximate", "range", "household_count"}


def _features(b: _Built) -> tuple[set[str], str, str, frozenset]:
    c = b.claim
    objs = frozenset(
        (x.normalized or x.text).strip().lower()
        for x in c.arguments
        if x.role in {"ingredient", "portion", "mixture"} and not x.referring and (x.normalized or x.text)
    )
    return {s.evidence_id for s in c.sources}, c.kind.value, (c.predicate or "").strip().lower(), objs


def _agree(a: _Built, b: _Built) -> bool:
    ea, ka, pa, oa = _features(a)
    eb, kb, pb, ob = _features(b)
    if not (ea & eb) or ka != kb:
        return False
    return pa == pb or (not (pa and pb) and bool(oa & ob))


def _majority(values: list, default):
    counts: dict[str, list] = {}
    for v in values:
        counts.setdefault(json.dumps(v, sort_keys=True, default=str), []).append(v)
    best = max(counts.values(), key=len)
    return best[0] if len(best) > len(values) // 2 else default


_MELT_QUOTE = re.compile(r"पिघ|pighl|pighal|\bmelt|मेल्ट", re.I)


def vote_claims(samples: list[list[_Built]]) -> tuple[list[_Built], list[Diagnostic]]:
    """Keep what independent readings agree on: a claim found by at least 2 of 3 readings (by span
    overlap plus kind and verb or object), with object, quantity and status voted across them. A claim
    from one reading survives only with an exact number or a prohibition the others missed."""
    n = len(samples)
    if n <= 1:
        return (samples[0] if samples else []), []
    need = 2 if n >= 3 else 1
    clusters: list[list[tuple[int, _Built]]] = []
    # Stable representatives even when the model replies arrive in a different order.
    # Keep the low-temperature reading for wording, not as a tie-break for food identity.
    samples = sorted(samples, key=lambda sample: [(b.sample, _content_key(b.claim)) for b in sample])
    for k, built in enumerate(samples):
        for b in built:
            home = next((cl for cl in clusters if all(j != k for j, _ in cl) and _agree(cl[0][1], b)), None)
            if home is None:
                clusters.append([(k, b)])
            else:
                home.append((k, b))
    kept: list[_Built] = []
    diags: list[Diagnostic] = []
    for cl in clusters:
        rep_b = replace(cl[0][1], claim=cl[0][1].claim.model_copy(deep=True))
        c = rep_b.claim
        if len(cl) >= need:
            members = [b.claim for _, b in cl]
            if len(cl) >= 2:
                q = _majority(
                    [m.quantity.model_dump(mode="json") if m.quantity else None for m in members], "keep"
                )
                if q != "keep":
                    src = next(
                        m
                        for m in members
                        if (m.quantity.model_dump(mode="json") if m.quantity else None) == q
                    )
                    c.quantity = src.quantity
                mod = _majority([m.modality.value for m in members], None)
                if mod and mod != c.modality.value:
                    c.modality = next(m.modality for m in members if m.modality.value == mod)
                objs = _majority([sorted(_features(b)[3]) for _, b in cl], None)
                if objs is not None and sorted(_features(rep_b)[3]) != objs:
                    donor = next(b for _, b in cl if sorted(_features(b)[3]) == objs)
                    c.arguments = donor.claim.model_copy(deep=True).arguments

                # Vote on named ingredients separately from verbs, mixtures and portions.
                names = [
                    sorted(
                        (a.normalized or a.text).lower()
                        for a in m.arguments
                        if a.role == "ingredient"
                        and len(a.text.split()) <= 4
                        and can_name_ingredient(a.text)
                        and can_name_ingredient(a.normalized or a.text)
                    )
                    for m in members
                ]
                choices = sorted({name for group in names for name in group})
                agreed = _majority(names, None)
                if agreed and names[0] != agreed:
                    donor = members[names.index(agreed)]
                    c.arguments = [a for a in c.arguments if a.role != "ingredient"]
                    c.arguments.extend(
                        a.model_copy(deep=True) for a in donor.arguments if a.role == "ingredient"
                    )
                elif c.predicate and agreed is None and choices:
                    # A shared verb does not establish which food was used.
                    c.arguments = [a for a in c.arguments if a.role != "ingredient"]
                    c.uncertainty.missing_arguments.append("ingredient")
                    c.uncertainty.competing_meanings.extend(choices)
                    diags.append(
                        _diag(
                            "extraction.identity_unresolved",
                            Severity.warning,
                            "readings disagree on the ingredient",
                            [s.evidence_id for s in c.sources],
                        )
                    )
            kept.append(rep_b)
            continue
        numeric = c.quantity is not None and c.quantity.kind in _NUMERIC
        offered = c.modality in {Modality.optional, Modality.conditional} and any(
            x.role == "ingredient" for x in c.arguments
        )
        melts = bool(_MELT_QUOTE.search(f"{c.original_text} {c.predicate or ''}")) and any(
            x.role in {"ingredient", "mixture"} for x in c.arguments
        )
        if numeric or c.kind == ClaimKind.prohibition or offered or melts:
            kept.append(rep_b)
            diags.append(
                _diag(
                    "extraction.vote_single_kept",
                    Severity.info,
                    "found by one reading only; kept for its number, prohibition or optional ingredient",
                    [s.evidence_id for s in c.sources],
                )
            )
            continue
        diags.append(
            _diag(
                "extraction.vote_dropped",
                Severity.info,
                f"found by {len(cl)} of {n} readings: '{c.original_text[:60]}'",
                [s.evidence_id for s in c.sources],
            )
        )
    return kept, diags


def preparation_verb(text: str) -> str | None:
    """Only affirmative preparation cues. Questions and suggestions need review."""
    if re.search(
        r"[?？]|नहीं|नही |मत |अगर|क्या |"
        r"\b(no|not|never|without|avoid|skip|optional|could|might|should|if|don't)\b",
        text,
        re.I,
    ):
        return None
    if re.search(r"घोल|\bdissolv(?:e[ds]?|ing)\b", text, re.I):
        return "dissolve"
    if re.search(r"मिला|मिक्स|\b(?:mix|whisk|blend)(?:ed|ing|es|s)?\b", text, re.I):
        return "mix"
    return None


def _preparation_candidates(readings, voted):
    """Retain a complementary reading beside a voted action on the same span."""
    actions = {
        (s.evidence_id, b.claim.predicate)
        for b in voted
        for s in b.claim.sources
        if b.claim.kind in {ClaimKind.instruction, ClaimKind.action_mention}
    }
    spans = {sid for sid, _ in actions}
    hints = {
        (s.evidence_id, c.predicate)
        for row in readings
        for b in row
        if (c := b.claim).predicate in {"mix", "dissolve"}
        and c.context == ClaimContext.current_batch
        and c.kind in {ClaimKind.instruction, ClaimKind.action_mention}
        and c.modality
        in {Modality.reported_completed, Modality.observed, Modality.announced, Modality.intended}
        and preparation_verb(c.original_text) == c.predicate
        for s in c.sources
        if s.evidence_id in spans and (s.evidence_id, c.predicate) not in actions
    }
    return {sid: verb for sid, verb in hints if len({v for k, v in hints if k == sid}) == 1}


def extract_claims(ctx: RunContext, recording: RecordingInput) -> Artifact[ClaimSet]:
    if ctx.model is None:
        raise ModelError("extract_claims needs a model client (FixtureClient in offline mode)")
    items, diags = text_evidence(recording)
    chunks = chunk_evidence(items, recording)
    start_ms = {ev.id: ev.start_ms for ev in items}
    all_built: list[tuple[int, _Built]] = []
    raw_questions: list[tuple[int, XVisualQuestion]] = []
    failed: list[str] = []
    model_ids: set[str] = set()

    work = [c for c in chunks if c.focus]
    # clients answering from an ordered queue (tests) declare parallel_safe = False
    workers = min(MAX_PARALLEL, max(1, len(work))) if getattr(ctx.model, "parallel_safe", True) else 1
    n_samples = extraction_samples() if getattr(ctx.model, "parallel_safe", True) else 1
    jobs = [(c, k) for c in work for k in range(n_samples)]
    with ThreadPoolExecutor(
        max_workers=workers if n_samples == 1 else min(MAX_PARALLEL * 2, len(jobs))
    ) as pool:
        results = list(pool.map(lambda j: _run_chunk(ctx, recording, j[0], len(chunks), sample=j[1]), jobs))
    by_chunk: dict[int, list] = {}
    for (chunk, k), res in zip(jobs, results, strict=True):
        by_chunk.setdefault(chunk.index, []).append((k, res))
    candidates = {}
    readings_used: list[int] = []
    for chunk in work:
        readings: list[list[_Built]] = []
        failed_diags: list[Diagnostic] = []
        first_ok = None
        for k, (parts, d, ids, failed_ids) in by_chunk[chunk.index]:
            if failed_ids:
                if k == 0:
                    failed_diags = d  # reported only if no other reading of this chunk succeeds
                continue  # a missing extra reading (e.g. offline fixtures) only weakens the vote
            if first_ok is None:
                diags += d
            model_ids |= ids
            if failed_ids:
                continue
            built_k: list[_Built] = []
            for part, parsed in parts:
                built, questions, d2 = _convert_chunk(recording, part, parsed)
                if first_ok is None or k == first_ok:
                    diags += d2
                    raw_questions += [(chunk.index, q) for q in questions]
                for b in built:
                    b.sample = k
                    if k:
                        b.local_id = f"s{k}.{b.local_id}"
                        b.corrects_local = f"s{k}.{b.corrects_local}" if b.corrects_local else None
                built_k += built
            if first_ok is None:
                first_ok = k
            readings.append(built_k)
        if not readings:
            diags += failed_diags
            failed += by_chunk[chunk.index][0][1][3]
            continue
        readings_used.append(len(readings))
        voted, dv = vote_claims(readings)
        candidates.update(_preparation_candidates(readings, voted))
        diags += dv
        all_built += [(chunk.index, b) for b in voted]
    if n_samples > 1:
        diags.append(
            _diag(
                "extraction.self_consistency",
                Severity.info,
                f"{n_samples} readings per chunk; readings available per chunk: {readings_used}",
                [],
            )
        )

    # Stable IDs and cross-chunk deduplication (same span + same content = same claim).
    builts = [b for _, b in all_built]
    unique: list[tuple[int, _Built]] = []
    seen: set[str] = set()
    for idx, b in all_built:
        key = json.dumps(list(b.sort_key)) + _content_key(b.claim)
        if key in seen:
            diags.append(
                Diagnostic(
                    code="extraction.duplicate_claim",
                    severity=Severity.info,
                    message="identical claim from overlapping chunks merged",
                    ids=[b.local_id],
                    stage=Stage.extraction,
                )
            )
            continue
        seen.add(key)
        unique.append((idx, b))
    builts = [b for _, b in unique]
    _assign_ids(recording.recording_id, builts)
    from andaaz.lexicon import DISH_WORDS
    from andaaz.referring import resolve_referents

    for cid, how in resolve_referents(
        [b.claim for b in builts], start_ms, set(DISH_WORDS) | set(DISH_WORDS.values())
    ):
        diags.append(_diag("extraction.referent", Severity.info, f"referring words: {how}", [cid]))

    local_map: dict[tuple[int, str], str] = {(idx, b.local_id): b.claim.id for idx, b in unique}
    by_id = {b.claim.id: b.claim for b in builts}
    for idx, b in unique:
        if b.corrects_local:
            target = local_map.get((idx, b.corrects_local))
            if target is None or target == b.claim.id:
                diags.append(
                    Diagnostic(
                        code="extraction.correction_target_missing",
                        severity=Severity.warning,
                        message="correction target not found; link dropped",
                        ids=[b.claim.id],
                        stage=Stage.extraction,
                    )
                )
            else:
                b.claim.corrects = target
    # break correction cycles (keep claims, drop the links involved)
    for cid, c in by_id.items():
        path, cur = [cid], c.corrects
        while cur is not None and cur in by_id:
            if cur in path:
                for pid in path[path.index(cur) :]:
                    by_id[pid].corrects = None
                diags.append(
                    Diagnostic(
                        code="extraction.correction_cycle",
                        severity=Severity.error,
                        message="cyclic correction links dropped",
                        ids=path,
                        stage=Stage.extraction,
                    )
                )
                break
            path.append(cur)
            cur = by_id[cur].corrects

    claims = sorted(
        by_id.values(),
        key=lambda c: (start_ms.get(c.sources[0].evidence_id, 0), c.sources[0].char_start or 0, c.id),
    )
    questions = _build_questions(claims, raw_questions, local_map)

    payload = ClaimSet(
        claims=claims, questions=questions, failed_spans=failed, preparation_candidates=candidates
    )
    prompt = load_prompt(PROMPT_NAME, PROMPT_VERSION)
    env = ctx.envelope(
        Stage.extraction, model_id=",".join(sorted(model_ids)) or None, prompt_version=prompt.id
    )
    return Artifact[ClaimSet](envelope=env, payload=payload, diagnostics=diags)


def _build_questions(
    claims: list[_Claim], raw: list[tuple[int, XVisualQuestion]], local_map: dict[tuple[int, str], str]
) -> list[VisualQuestion]:
    out: list[VisualQuestion] = []
    covered: set[str] = set()
    counters: dict[str, int] = defaultdict(int)
    known = {c.id for c in claims}

    def add(claim_ids: list[str], trigger: str, questions: list[str], priority: str) -> None:
        anchor = claim_ids[0]
        counters[anchor] += 1
        out.append(
            VisualQuestion(
                id=f"{anchor}:q{counters[anchor]}",
                claim_ids=claim_ids,
                trigger=trigger,
                questions=questions,
                priority=priority,
            )
        )
        covered.update(claim_ids)

    for idx, xq in raw:
        ids = [cid for lid in xq.claim_local_ids if (cid := local_map.get((idx, lid))) in known]
        qs = [q.strip() for q in xq.questions if q.strip()]
        if ids and qs:
            add(list(dict.fromkeys(ids)), xq.trigger, qs, xq.priority)
    for c in claims:
        if c.id in covered:
            continue
        for trigger, qs, prio in structural_questions(c):
            add([c.id], trigger, qs, prio)
    return out

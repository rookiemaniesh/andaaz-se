"""Load and index immutable recording evidence (plan section 4).

``load_recording`` turns raw JSON into a ``RecordingInput`` plus named diagnostics:

- ``JSON_INVALID``          not parseable JSON
- ``SCHEMA_INVALID``        wrong shape (fallback)
- ``FIELD_MISSING``         a required field is absent
- ``FIELD_UNKNOWN``         an unexpected field (contradictory variants land here too)
- ``EVIDENCE_KIND_INVALID`` unknown evidence ``kind``
- ``NUMBER_INVALID``        boolean, string, NaN/Infinity, negative or contradictory numbers
- ``RANGE_INVALID``         end <= start, negative time, outside the recording duration
- ``DUPLICATE_ID``          warning for identical duplicates (one kept), error for conflicting
                            duplicates (all copies rejected)
- ``DANGLING_REF``          calibration refs, quantity sources or frame refs naming unknown IDs

Invalid evidence items are rejected individually so one bad span does not discard a recording
(a missing modality degrades gracefully). With ``strict=True`` any error returns ``None``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from andaaz.schemas import (
    Diagnostic,
    DisplayedTextEvidence,
    Evidence,
    FrameIndex,
    GapEvidence,
    ObservationEvidence,
    RecordingInput,
    Severity,
    SourceIndexEntry,
    SpeechEvidence,
    Stage,
)

_EVIDENCE = TypeAdapter(Evidence)

_NUMBER_TYPES = {
    "float_type",
    "float_parsing",
    "int_type",
    "int_parsing",
    "int_from_float",
    "finite_number",
    "decimal_type",
    "decimal_parsing",
    "greater_than",
    "greater_than_equal",
    "less_than",
    "less_than_equal",
    "bool_type",
}
_NUMBER_MSGS = (
    "number must be",
    "expected a number",
    "boolean is not a number",
    "must be json numbers",
    "invalid decimal",
    "interval high must be",
)


def _d(code: str, message: str, ids: Iterable[str] = (), severity: Severity = Severity.error) -> Diagnostic:
    return Diagnostic(code=code, severity=severity, message=message, ids=list(ids), stage=Stage.ingest)


def _bad_constant(name: str) -> float:
    # NaN/Infinity are not JSON; keep them so the schema rejects them with NUMBER_INVALID.
    return float(name.replace("Infinity", "inf"))


def parse_json(raw: str | bytes) -> Any:
    """Parse JSON keeping every number exact (floats become Decimal)."""
    return json.loads(raw, parse_float=Decimal, parse_constant=_bad_constant)


def error_code(err: dict[str, Any]) -> str:
    etype = err.get("type", "")
    msg = str(err.get("msg", "")).lower()
    loc = [str(x) for x in err.get("loc", ())]
    last = loc[-1] if loc else ""
    if etype == "missing":
        return "FIELD_MISSING"
    if etype == "extra_forbidden":
        return "FIELD_UNKNOWN"
    if etype.startswith("union_tag"):
        return "EVIDENCE_KIND_INVALID"
    if "end_ms" in msg and "start_ms" in msg:
        return "RANGE_INVALID"
    if last.endswith("_ms") or last == "pts_ms":
        if etype in ("greater_than", "greater_than_equal"):
            return "RANGE_INVALID"
        return "NUMBER_INVALID"
    if etype in _NUMBER_TYPES or any(m in msg for m in _NUMBER_MSGS):
        return "NUMBER_INVALID"
    return "SCHEMA_INVALID"


def diagnostics_from_error(
    exc: ValidationError, ids: Iterable[str] = (), prefix: str = ""
) -> list[Diagnostic]:
    out = []
    for err in exc.errors(include_url=False):
        loc = ".".join(str(x) for x in err.get("loc", ()))
        where = f"{prefix}{'.' if prefix and loc else ''}{loc}"
        out.append(_d(error_code(err), f"{where}: {err.get('msg')}", ids))
    return out


def validate_model[M: BaseModel](
    model: type[M], raw: Any, *, ids: Iterable[str] = ()
) -> tuple[M | None, list[Diagnostic]]:
    """Validate untrusted input against a schema model, returning named diagnostics on failure."""
    if isinstance(raw, str | bytes):
        try:
            raw = parse_json(raw)
        except json.JSONDecodeError as exc:
            return None, [_d("JSON_INVALID", f"invalid JSON: {exc.msg} at line {exc.lineno}", ids)]
    try:
        return model.model_validate(raw), []
    except ValidationError as exc:
        return None, diagnostics_from_error(exc, ids)


def load_quantity(raw: Any) -> tuple[Any, list[Diagnostic]]:
    """Validate one quantity. Malformed numbers are rejected; ``{"kind": "unknown"}`` is kept."""
    from andaaz.quantities import _QUANTITY

    try:
        return _QUANTITY.validate_python(raw), []
    except ValidationError as exc:
        return None, diagnostics_from_error(exc, prefix="quantity")


def _canonical(item: Any) -> str:
    return json.dumps(item, sort_keys=True, default=str)


def load_recording(
    raw: dict | str | bytes,
    *,
    frame_index: FrameIndex | None = None,
    strict: bool = False,
) -> tuple[RecordingInput | None, list[Diagnostic]]:
    """Validate a recording and return it with named diagnostics.

    Bad evidence items are dropped individually (with an error each); the rest are kept.
    Returns ``None`` when the top level is invalid, or on any error when ``strict``.
    """
    diags: list[Diagnostic] = []
    if isinstance(raw, str | bytes):
        try:
            raw = parse_json(raw)
        except json.JSONDecodeError as exc:
            return None, [_d("JSON_INVALID", f"invalid JSON: {exc.msg} at line {exc.lineno}")]
    if not isinstance(raw, dict):
        return None, [_d("SCHEMA_INVALID", "recording must be a JSON object")]
    items = raw.get("evidence")
    if not isinstance(items, list):
        code = "FIELD_MISSING" if items is None else "SCHEMA_INVALID"
        return None, [_d(code, "recording.evidence must be a list")]
    top = {k: v for k, v in raw.items() if k != "evidence"}
    try:
        RecordingInput.model_validate({**top, "evidence": []})
    except ValidationError as exc:
        return None, diagnostics_from_error(exc, prefix="recording")

    # Duplicate IDs, decided on the raw items before validation.
    by_id: dict[str, list[int]] = {}
    for i, item in enumerate(items):
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            by_id.setdefault(item["id"], []).append(i)
    drop: set[int] = set()
    for eid, idxs in by_id.items():
        if len(idxs) < 2:
            continue
        forms = {_canonical(items[i]) for i in idxs}
        if len(forms) == 1:
            diags.append(
                _d(
                    "DUPLICATE_ID",
                    f"evidence {eid} appears {len(idxs)} times identically; kept once",
                    [eid],
                    Severity.warning,
                )
            )
            drop.update(idxs[1:])
        else:
            diags.append(
                _d(
                    "DUPLICATE_ID",
                    f"evidence {eid} has {len(idxs)} conflicting definitions; all rejected",
                    [eid],
                )
            )
            drop.update(idxs)

    valid: list[Any] = []
    for i, item in enumerate(items):
        if i in drop:
            continue
        eid = item.get("id") if isinstance(item, dict) else None
        label = str(eid) if isinstance(eid, str) else f"evidence[{i}]"
        try:
            ev = _EVIDENCE.validate_python(item)
        except ValidationError as exc:
            diags.extend(diagnostics_from_error(exc, [label], prefix=label))
            continue
        valid.append(ev)

    duration = raw.get("duration_ms")
    kept: list[Any] = []
    for ev in valid:
        if isinstance(duration, int) and not isinstance(duration, bool) and ev.end_ms > duration:
            diags.append(
                _d("RANGE_INVALID", f"{ev.id}: end_ms {ev.end_ms} exceeds duration_ms {duration}", [ev.id])
            )
            continue
        kept.append(ev)
    known = {ev.id for ev in kept}
    frames = {f.frame_id for f in frame_index.frames} if frame_index is not None else None
    for ev in kept:
        diags.extend(_item_checks(ev, known, frames))

    recording = RecordingInput.model_validate({**top, "evidence": kept})
    if strict and any(d.severity == Severity.error for d in diags):
        return None, diags
    return recording, diags


def _item_checks(ev: Any, known: set[str], frames: set[str] | None) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    if isinstance(ev, SpeechEvidence):
        for w in ev.words:
            if w.end_ms <= w.start_ms:
                out.append(
                    _d(
                        "RANGE_INVALID",
                        f"{ev.id}: word {w.text!r} has end_ms <= start_ms",
                        [ev.id],
                        Severity.warning,
                    )
                )
    if isinstance(ev, ObservationEvidence):
        for sup in ev.support:
            if not (ev.start_ms <= sup.pts_ms < ev.end_ms):
                out.append(
                    _d(
                        "RANGE_INVALID",
                        f"{ev.id}: support frame {sup.frame_id} at {sup.pts_ms} ms lies "
                        "outside the observation interval",
                        [ev.id, sup.frame_id],
                        Severity.warning,
                    )
                )
            if frames is not None and sup.frame_id not in frames:
                out.append(
                    _d("DANGLING_REF", f"{ev.id}: unknown frame {sup.frame_id}", [ev.id, sup.frame_id])
                )
        if ev.measurement is not None:
            for ref in ev.measurement.calibration_refs:
                if ref not in known:
                    out.append(
                        _d(
                            "DANGLING_REF",
                            f"{ev.id}: calibration ref {ref} is not in the recording",
                            [ev.id, ref],
                        )
                    )
    if isinstance(ev, DisplayedTextEvidence):
        if ev.quantity is not None:
            for ref in ev.quantity.sources:
                if ref not in known:
                    out.append(
                        _d(
                            "DANGLING_REF",
                            f"{ev.id}: quantity source {ref} is not in the recording",
                            [ev.id, ref],
                        )
                    )
        if frames is not None:
            for fr in ev.frame_ids:
                if fr not in frames:
                    out.append(_d("DANGLING_REF", f"{ev.id}: unknown frame {fr}", [ev.id, fr]))
    return out


# ---------------------------------------------------------------------------
# Indexing
# ---------------------------------------------------------------------------


def describe(ev: Any) -> str | None:
    """Short text for an evidence item (the raw text for speech and displayed text)."""
    if isinstance(ev, SpeechEvidence | DisplayedTextEvidence):
        return ev.text
    if isinstance(ev, ObservationEvidence):
        parts = [ev.action_hint, ev.material_description, ev.state_description]
        if ev.count is not None:
            parts.append(f"count {ev.count}{' ' + ev.count_unit if ev.count_unit else ''}")
        return "; ".join(p for p in parts if p) or None
    if isinstance(ev, GapEvidence):
        return f"{ev.gap_kind}" + (f": {ev.note}" if ev.note else "")
    return None


def source_index(recording: RecordingInput) -> dict[str, SourceIndexEntry]:
    return {
        ev.id: SourceIndexEntry(kind=ev.kind, start_ms=ev.start_ms, end_ms=ev.end_ms, text=describe(ev))
        for ev in sorted(recording.evidence, key=lambda e: (e.start_ms, e.id))
    }


class EvidenceIndex:
    """Lookups over immutable evidence by ID and time."""

    def __init__(self, recording: RecordingInput):
        self.recording = recording
        self.by_id = {ev.id: ev for ev in recording.evidence}

    def __contains__(self, eid: str) -> bool:
        return eid in self.by_id

    def get(self, eid: str) -> Any | None:
        return self.by_id.get(eid)

    def require(self, eid: str) -> Any:
        ev = self.by_id.get(eid)
        if ev is None:
            raise KeyError(f"unknown evidence {eid!r}")
        return ev

    def kind(self, eid: str) -> str | None:
        ev = self.by_id.get(eid)
        return ev.kind if ev is not None else None

    def text(self, eid: str) -> str | None:
        ev = self.by_id.get(eid)
        return describe(ev) if ev is not None else None

    def texts(self, eid: str) -> list[str]:
        """Raw text plus any stored translation, for source-support checks."""
        ev = self.by_id.get(eid)
        if ev is None:
            return []
        out = [t for t in (describe(ev),) if t]
        if isinstance(ev, SpeechEvidence) and ev.translation_en:
            out.append(ev.translation_en)
        return out

    def overlapping(self, start_ms: int, end_ms: int, kinds: Iterable[str] | None = None) -> list[Any]:
        ks = set(kinds) if kinds is not None else None
        return [
            ev
            for ev in sorted(self.recording.evidence, key=lambda e: (e.start_ms, e.id))
            if ev.start_ms < end_ms and start_ms < ev.end_ms and (ks is None or ev.kind in ks)
        ]

    def of_kind(self, kind: str) -> list[Any]:
        return [ev for ev in self.recording.evidence if ev.kind == kind]

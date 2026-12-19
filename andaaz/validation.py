"""Structural and source-support validation (plan section 8, 27.3, 29.2).

``validate_graph(recording, claims, graph)`` returns diagnostics; it never mutates its inputs.

Codes:

- ``DANGLING_REF``          an ID that names nothing (claims, evidence, entities, actions, ...)
- ``DUPLICATE_ID``          the same ID defined twice
- ``DUPLICATE_ACTION``      two executed actions share a claim or the same observed load
- ``SHARED_LOAD``           one observed load assigned to different ingredient batches
- ``EXECUTION_UNSUPPORTED`` executed status without reported-completed or observed support
                            (an intention, plan or habit is not proof of execution)
- ``EXECUTION_DISPUTED``    a negated statement against observed execution
- ``UNSUPPORTED_PRECISION`` a number that appears in no cited source text, observation
                            measurement or declared quantity (exact 50 g sourced to "thoda")
- ``QUALIFIER_DROPPED``     an exact number whose source says "lagbhag"/"about"
- ``QUOTE_MISMATCH``        a claim quote that is not in its cited source
- plus ordering/correction (``andaaz.graph``) and support-graph (``andaaz.provenance``) codes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal
from itertools import combinations
from typing import Any

from andaaz.evidence import EvidenceIndex
from andaaz.graph import EXECUTED, diag, resolve_supersession, same_occurrence_groups, summary_children
from andaaz.graph import structural_diagnostics as _structural
from andaaz.provenance import support_diagnostics
from andaaz.schemas import (
    ActionGraph,
    Claim,
    ClaimContext,
    ClaimSet,
    Diagnostic,
    DisplayedTextEvidence,
    Modality,
    ObservationEvidence,
    QApprox,
    QExact,
    QHouseholdCount,
    QInterval,
    QLowerBound,
    QRelative,
    QUpperBound,
    RecordingInput,
    Severity,
    SpeechEvidence,
    Stage,
)

V = Stage.validation


def _diag(code: str, message: str, ids: Iterable[str], severity: Severity = Severity.error) -> Diagnostic:
    return diag(code, message, ids, severity, stage=V)


# ---------------------------------------------------------------------------
# Numbers in text (Hindi, Hinglish, Devanagari, English)
# ---------------------------------------------------------------------------

_BASE = {
    # Romanized Hindi
    "ek": 1,
    "do": 2,
    "teen": 3,
    "tin": 3,
    "char": 4,
    "chaar": 4,
    "paanch": 5,
    "panch": 5,
    "pach": 5,
    "chhe": 6,
    "chhah": 6,
    "chah": 6,
    "che": 6,
    "saat": 7,
    "sat": 7,
    "aath": 8,
    "ath": 8,
    "nau": 9,
    "das": 10,
    "gyarah": 11,
    "barah": 12,
    "baarah": 12,
    "terah": 13,
    "chaudah": 14,
    "pandrah": 15,
    "solah": 16,
    "satrah": 17,
    "atharah": 18,
    "unnis": 19,
    "bees": 20,
    "bis": 20,
    "pachees": 25,
    "pachchis": 25,
    "tees": 30,
    "tis": 30,
    "paintees": 35,
    "chalees": 40,
    "chalis": 40,
    "pachaas": 50,
    "pachas": 50,
    "saath": 60,
    "sattar": 70,
    "assi": 80,
    "nabbe": 90,
    "aadha": Decimal("0.5"),
    "adha": Decimal("0.5"),
    "aadhi": Decimal("0.5"),
    "aadhe": Decimal("0.5"),
    "paav": Decimal("0.25"),
    "pav": Decimal("0.25"),
    "dedh": Decimal("1.5"),
    "dhai": Decimal("2.5"),
    "dhaai": Decimal("2.5"),
    "dhaee": Decimal("2.5"),
    "dhaayi": Decimal("2.5"),
    # Devanagari
    "एक": 1,
    "दो": 2,
    "तीन": 3,
    "चार": 4,
    "पांच": 5,
    "पाँच": 5,
    "छह": 6,
    "छः": 6,
    "सात": 7,
    "आठ": 8,
    "नौ": 9,
    "दस": 10,
    "बीस": 20,
    "पच्चीस": 25,
    "तीस": 30,
    "चालीस": 40,
    "पचास": 50,
    "साठ": 60,
    "सत्तर": 70,
    "अस्सी": 80,
    "नब्बे": 90,
    "आधा": Decimal("0.5"),
    "आधी": Decimal("0.5"),
    "पाव": Decimal("0.25"),
    "डेढ़": Decimal("1.5"),
    "ढाई": Decimal("2.5"),
    # English
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "twentyfive": 25,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    "half": Decimal("0.5"),
    "quarter": Decimal("0.25"),
    "a": 1,
    "an": 1,
}
_MULT = {
    "sau": 100,
    "so": 100,
    "hundred": 100,
    "सौ": 100,
    "hazaar": 1000,
    "hazar": 1000,
    "hajar": 1000,
    "thousand": 1000,
    "हज़ार": 1000,
    "हजार": 1000,
}
_MOD = {
    "sawa": Decimal("0.25"),
    "sava": Decimal("0.25"),
    "सवा": Decimal("0.25"),
    "paune": Decimal("-0.25"),
    "pone": Decimal("-0.25"),
    "पौने": Decimal("-0.25"),
    "saade": Decimal("0.5"),
    "saadhe": Decimal("0.5"),
    "sade": Decimal("0.5"),
    "साढ़े": Decimal("0.5"),
}
_VERB_BEFORE_DO = {
    "daal",
    "dal",
    "daalo",
    "kar",
    "karo",
    "de",
    "rakh",
    "mila",
    "milao",
    "chala",
    "bhun",
    "bhuno",
    "nikal",
    "dho",
    "chhod",
    "laga",
    "ghuma",
    "bana",
    "le",
    "ubal",
    "ubaal",
    "pees",
    "kaat",
    "dikha",
    "hila",
    "pila",
    "khila",
    "bata",
    "jala",
    "bujha",
    "dhak",
    "dhaak",
    "utaar",
    "utar",
    "pak",
    "chalne",
    "hone",
    "डाल",
    "कर",
    "दे",
    "रख",
    "मिला",
    "चला",
}
_NOT_NUMBER_AFTER_DO = {"not", "n't", "it", "this", "that", "you", "we", "na", "ji"}
_UNICODE_FRAC = {"½": Decimal("0.5"), "¼": Decimal("0.25"), "¾": Decimal("0.75"), "⅓": None, "⅔": None}
_DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_APPROX_WORDS = {
    "lagbhag",
    "lag-bhag",
    "takriban",
    "taqreeban",
    "kareeb",
    "karib",
    "about",
    "around",
    "approximately",
    "approx",
    "roughly",
    "लगभग",
    "करीब",
    "तकरीबन",
    "kuch",
}
_TOKEN = re.compile(r"\d+(?:[.,]\d+)?(?:/\d+)?|[½¼¾]|[^\s\d,;:!?()\"'।.\-/½¼¾]+", re.UNICODE)


def _tokens(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN.findall(text.translate(_DEV_DIGITS))]


def _digit_value(tok: str) -> Decimal | None:
    if tok in _UNICODE_FRAC:
        return _UNICODE_FRAC[tok]
    if not tok[0].isdigit():
        return None
    try:
        if "/" in tok:
            a, b = tok.split("/")
            return Decimal(a.replace(",", ".")) / Decimal(b) if Decimal(b) != 0 else None
        return Decimal(tok.replace(",", "."))
    except ArithmeticError:
        return None


def numbers_in_text(text: str) -> set[Decimal]:
    """Every number a text can support, including Hindi compounds (sawa sau = 125, paune do = 1.75)."""
    toks = _tokens(text)
    out: set[Decimal] = set()
    i = 0
    while i < len(toks):
        tok = toks[i]
        mod = _MOD.get(tok)
        j = i + 1 if mod is not None else i
        base: Decimal | None = None
        if j < len(toks):
            t = toks[j]
            base = _digit_value(t)
            if base is None and t in _BASE:
                if t == "do" and not _do_is_number(toks, j):
                    base = None
                elif t in ("a", "an"):
                    base = Decimal(1) if j + 1 < len(toks) and toks[j + 1] in _MULT else None
                else:
                    base = Decimal(_BASE[t])
            if base is not None and j + 1 < len(toks) and toks[j + 1] in _MULT:
                mult = Decimal(_MULT[toks[j + 1]])
                out.add(base * mult if mod is None else (base + mod) * mult)
                i = j + 2
                continue
            if base is None and t in _MULT and toks[j] != "so":
                mult = Decimal(_MULT[t])
                out.add(mult if mod is None else (1 + mod) * mult)
                i = j + 1
                continue
            if base is not None:
                out.add(base if mod is None else base + mod)
                # "1 1/2" -> 1.5
                if j + 1 < len(toks) and "/" in toks[j + 1]:
                    frac = _digit_value(toks[j + 1])
                    if frac is not None:
                        out.add(base + frac)
                i = j + 1
                continue
        i += 1
    return out


def _do_is_number(toks: list[str], j: int) -> bool:
    prev = toks[j - 1] if j > 0 else ""
    nxt = toks[j + 1] if j + 1 < len(toks) else ""
    if not nxt or nxt in _NOT_NUMBER_AFTER_DO:
        return False
    return prev not in _VERB_BEFORE_DO


def has_approx_word(text: str) -> bool:
    return any(t in _APPROX_WORDS for t in _tokens(text))


def quantity_numbers(q: Any) -> list[Decimal]:
    if isinstance(q, QExact | QApprox | QLowerBound | QUpperBound):
        return [q.value]
    if isinstance(q, QHouseholdCount):
        vals = [q.value]
        if q.verified_capacity is not None:
            vals.append(q.verified_capacity.value)
        return vals
    if isinstance(q, QInterval):
        return [q.low, q.high]
    return []


def evidence_numbers(ev: Any) -> set[Decimal]:
    out: set[Decimal] = set()
    if isinstance(ev, SpeechEvidence):
        out |= numbers_in_text(ev.text)
        if ev.translation_en:
            out |= numbers_in_text(ev.translation_en)
    elif isinstance(ev, DisplayedTextEvidence):
        out |= numbers_in_text(ev.text)
        if ev.quantity is not None:
            out |= set(quantity_numbers(ev.quantity))
    elif isinstance(ev, ObservationEvidence):
        for v in (ev.count, ev.possible_count):
            if v is not None:
                out.add(Decimal(v))
        m = ev.measurement
        if m is not None:
            for v in (m.capacity_ml, m.mass_g, m.volume_ml):
                if v is not None:
                    out.add(v)
            if m.readout:
                out |= numbers_in_text(m.readout)
    return out


_SCALES = (Decimal(1), Decimal(1000), Decimal("0.001"))


def supported_number(value: Decimal, pool: set[Decimal]) -> bool:
    return any(value == n * s for n in pool for s in _SCALES)


# ---------------------------------------------------------------------------
# Graph validation
# ---------------------------------------------------------------------------


def _claims_list(claims: ClaimSet | Iterable[Claim] | None) -> list[Claim]:
    if claims is None:
        return []
    if isinstance(claims, ClaimSet):
        return list(claims.claims)
    return list(claims)


def validate_graph(
    recording: RecordingInput | None,
    claims: ClaimSet | Iterable[Claim] | None,
    graph: ActionGraph,
    *,
    include_structural: bool = True,
) -> list[Diagnostic]:
    """All checks that do not need the ledger. Pass ``recording``/``claims`` as ``None`` to skip
    the checks that need them."""
    out: list[Diagnostic] = []
    claim_list = _claims_list(claims)
    claim_by_id: dict[str, Claim] = {}
    for c in claim_list:
        if c.id in claim_by_id and claim_by_id[c.id] != c:
            out.append(_diag("DUPLICATE_ID", f"claim {c.id} is defined twice with different content", [c.id]))
        claim_by_id.setdefault(c.id, c)
    evx = EvidenceIndex(recording) if recording is not None else None

    if include_structural:
        out.extend(_structural(graph))
    out.extend(_references(graph, evx, claim_by_id if claims is not None else None))
    if evx is not None:
        out.extend(_claim_sources(claim_list, evx))
    out.extend(_execution(graph, evx, claim_by_id if claims is not None else None))
    out.extend(_duplicates(graph, evx))
    if evx is not None:
        out.extend(_number_support(graph, evx, claim_by_id, claim_list))
    extra = set(claim_by_id) | {a.id for a in graph.actions} | {e.id for e in graph.entities}
    extra |= {m.id for a in graph.actions for m in a.movements}
    out.extend(support_diagnostics(graph, recording, extra_known_ids=extra))
    return _dedupe(out)


def _dedupe(ds: list[Diagnostic]) -> list[Diagnostic]:
    seen = set()
    out = []
    for d in ds:
        k = (d.code, d.message, tuple(d.ids))
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


def _references(
    graph: ActionGraph, evx: EvidenceIndex | None, claims: dict[str, Claim] | None
) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    actions = {a.id for a in graph.actions}
    movements = {m.id for a in graph.actions for m in a.movements}
    entities = {e.id for e in graph.entities}
    uncs = {u.id for u in graph.uncertainties}

    def check(
        owner: str,
        what: str,
        ids: Iterable[str | None],
        universe: set[str] | None,
        severity: Severity = Severity.error,
    ) -> None:
        if universe is None:
            return
        for i in ids:
            if i is not None and i not in universe:
                out.append(_diag("DANGLING_REF", f"{owner}: {what} {i} does not exist", [owner, i], severity))

    ev_ids = set(evx.by_id) if evx is not None else None
    claim_ids = set(claims) if claims is not None else None
    for e in graph.entities:
        check(e.id, "parent", e.parent_ids, entities)
        check(e.id, "container", [e.container_ref], entities)
        check(e.id, "source", e.sources, ev_ids)
    for a in graph.actions:
        check(a.id, "claim", a.claim_ids, claim_ids)
        check(a.id, "evidence", a.evidence_ids, ev_ids)
        check(a.id, "entity", [*a.input_entity_ids, a.destination_id, *a.output_entity_ids], entities)
        check(a.id, "action", [*a.child_ids, *a.before_ids, *a.predecessor_ids, a.group_id], actions)
        check(a.id, "uncertainty", a.uncertainty_ids, uncs)
        for m in a.movements:
            check(m.id, "batch", [m.batch_ref], entities)
            check(m.id, "entity", [m.source_ref, m.destination_ref], entities, Severity.warning)
            check(m.id, "claim", m.claim_ids, claim_ids)
            check(m.id, "evidence", [*m.evidence_ids, *m.amount.sources], ev_ids)
    known = actions | movements | entities | uncs | (claim_ids or set()) | (ev_ids or set())
    complete = claim_ids is not None and ev_ids is not None
    for e in graph.edges:
        for end in (e.src, e.dst):
            if end not in known and complete:
                out.append(
                    _diag(
                        "DANGLING_REF", f"edge {e.src} -{e.type.value}-> {e.dst}: {end} does not exist", [end]
                    )
                )
        check(f"edge:{e.src}->{e.dst}", "source", e.sources, ev_ids)
    for u in graph.uncertainties:
        names: set[str] = set()
        for alt in u.alternatives:
            names |= {str(x) for x in alt.get("active") or []}
            names |= {str(x) for x in (alt.get("amounts") or {})}
        check(u.id, "alternative member", sorted(names), actions | movements)
    return out


def _claim_sources(claims: list[Claim], evx: EvidenceIndex) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    ids = {c.id for c in claims}
    for c in claims:
        if c.corrects is not None and c.corrects not in ids:
            out.append(
                _diag("DANGLING_REF", f"claim {c.id} corrects unknown claim {c.corrects}", [c.id, c.corrects])
            )
        for sp in c.sources:
            ev = evx.get(sp.evidence_id)
            if ev is None:
                out.append(
                    _diag(
                        "DANGLING_REF",
                        f"claim {c.id} cites unknown evidence {sp.evidence_id}",
                        [c.id, sp.evidence_id],
                    )
                )
                continue
            texts = evx.texts(sp.evidence_id)
            if sp.char_start is not None and sp.char_end is not None and texts:
                if not (0 <= sp.char_start < sp.char_end <= len(texts[0])):
                    out.append(
                        _diag(
                            "QUOTE_MISMATCH",
                            f"claim {c.id}: offsets outside {sp.evidence_id}",
                            [c.id, sp.evidence_id],
                        )
                    )
                elif sp.quote is not None and texts[0][sp.char_start : sp.char_end] != sp.quote:
                    out.append(
                        _diag(
                            "QUOTE_MISMATCH",
                            f"claim {c.id}: quote differs from {sp.evidence_id} at the given offsets",
                            [c.id, sp.evidence_id],
                            Severity.warning,
                        )
                    )
            quotable = isinstance(ev, SpeechEvidence | DisplayedTextEvidence)
            if sp.quote and quotable and not any(sp.quote.casefold() in t.casefold() for t in texts):
                out.append(
                    _diag(
                        "QUOTE_MISMATCH",
                        f"claim {c.id}: quote not found in {sp.evidence_id}",
                        [c.id, sp.evidence_id],
                        Severity.warning,
                    )
                )
    return out


_PROOF_MODALITIES = {Modality.reported_completed, Modality.observed}
_INTENT_MODALITIES = {
    Modality.announced,
    Modality.intended,
    Modality.optional,
    Modality.conditional,
    Modality.negated,
    Modality.prohibited,
}
_NON_CURRENT = {
    ClaimContext.habitual,
    ClaimContext.hypothetical,
    ClaimContext.other_recipe,
    ClaimContext.anecdote,
}


def _execution(
    graph: ActionGraph, evx: EvidenceIndex | None, claims: dict[str, Claim] | None
) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    if evx is None and claims is None:
        return out
    for a in graph.actions:
        status = a.execution_status.value
        if status not in EXECUTED or a.is_summary:
            continue
        ev_ids = set(a.evidence_ids) | {e for m in a.movements for e in m.evidence_ids}
        cl_ids = set(a.claim_ids) | {c for m in a.movements for c in m.claim_ids}
        cls = [claims[c] for c in sorted(cl_ids) if claims is not None and c in claims]
        observed = evx is not None and any(isinstance(evx.get(e), ObservationEvidence) for e in ev_ids)
        current = [c for c in cls if c.context not in _NON_CURRENT]
        proof_claims = [c for c in current if c.modality in _PROOF_MODALITIES]
        if status == "observed" and evx is not None and not observed:
            out.append(
                _diag("EXECUTION_UNSUPPORTED", f"{a.id} is marked observed but cites no observation", [a.id])
            )
        elif status == "reported_completed" and not observed and not proof_claims:
            if cls and all(c.context in _NON_CURRENT for c in cls):
                why = "only habitual, hypothetical or other-recipe statements support it"
            elif cls:
                why = "its statements are intentions, plans or conditions, not reports of completion"
            else:
                why = "it cites no completed report and no observation"
            out.append(_diag("EXECUTION_UNSUPPORTED", f"{a.id} is marked executed but {why}", [a.id]))
        if observed and any(c.modality == Modality.negated for c in current):
            out.append(
                _diag(
                    "EXECUTION_DISPUTED",
                    f"{a.id}: a statement denies an action the footage shows; mark it disputed",
                    [a.id],
                    Severity.warning,
                )
            )
    return out


def _duplicates(graph: ActionGraph, evx: EvidenceIndex | None) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    sup = resolve_supersession(graph)
    children = summary_children(graph)
    in_group: dict[str, set[str]] = {}
    for s, kids in children.items():
        for k in [s, *kids]:
            in_group.setdefault(k, set()).add(s)
    linked = {frozenset(p) for g in same_occurrence_groups(graph) for p in combinations(g, 2)}
    unc_members: dict[str, set[str]] = {}
    for u in graph.uncertainties:
        for alt in u.alternatives:
            for x in alt.get("active") or []:
                unc_members.setdefault(str(x), set()).add(u.id)
    actions = [
        a
        for a in graph.actions
        if a.execution_status.value in EXECUTED and not a.is_summary and a.movements and sup.is_active(a.id)
    ]
    for a, b in combinations(actions, 2):
        if a.id == b.id or frozenset((a.id, b.id)) in linked:
            continue
        if in_group.get(a.id, set()) & in_group.get(b.id, set()):
            continue
        if unc_members.get(a.id, set()) & unc_members.get(b.id, set()):
            continue
        shared_claims = set(a.claim_ids) & set(b.claim_ids)
        if shared_claims:
            out.append(
                _diag(
                    "DUPLICATE_ACTION",
                    f"{a.id} and {b.id} are both supported by "
                    f"{', '.join(sorted(shared_claims))}; one statement may be counted twice",
                    [a.id, b.id, *shared_claims],
                    Severity.warning,
                )
            )
            continue
        if evx is None:
            continue
        shared_obs = {
            e
            for e in set(a.evidence_ids) & set(b.evidence_ids)
            if isinstance(evx.get(e), ObservationEvidence)
        }
        if not shared_obs:
            continue
        ba = {m.batch_ref for m in a.movements}
        bb = {m.batch_ref for m in b.movements}
        code = "DUPLICATE_ACTION" if ba & bb else "SHARED_LOAD"
        msg = (
            "may be one load counted twice"
            if code == "DUPLICATE_ACTION"
            else "assign different ingredients to one observed load; needs evidence of a mixture"
        )
        out.append(
            _diag(
                code,
                f"{a.id} and {b.id} share observation {', '.join(sorted(shared_obs))} and {msg}",
                [a.id, b.id, *shared_obs],
                Severity.warning,
            )
        )
    return out


def _number_support(
    graph: ActionGraph, evx: EvidenceIndex, claims: dict[str, Claim], claim_list: list[Claim]
) -> list[Diagnostic]:
    out: list[Diagnostic] = []

    def pool_for(ev_ids: Iterable[str]) -> tuple[set[Decimal], list[str]]:
        nums: set[Decimal] = set()
        texts: list[str] = []
        for e in ev_ids:
            ev = evx.get(e)
            if ev is None:
                continue
            nums |= evidence_numbers(ev)
            texts.extend(evx.texts(e))
        return nums, texts

    def check(owner: str, q: Any, ev_ids: set[str]) -> None:
        if q is None or isinstance(q, QRelative):
            return
        values = quantity_numbers(q)
        if not values:
            return
        nums, texts = pool_for(sorted(ev_ids))
        bad = [v for v in values if not supported_number(v, nums)]
        if bad:
            shown = ", ".join(format(v, "f") for v in bad)
            where = ", ".join(sorted(ev_ids)) or "no source"
            out.append(
                _diag(
                    "UNSUPPORTED_PRECISION",
                    f"{owner}: {shown} does not appear in {where}; keep the "
                    "source's own wording (e.g. a qualitative amount) or cite a measurement",
                    [owner, *sorted(ev_ids)],
                )
            )
        elif isinstance(q, QExact) and any(has_approx_word(t) for t in texts):
            out.append(
                _diag(
                    "QUALIFIER_DROPPED",
                    f"{owner}: exact value but the source says it is approximate",
                    [owner],
                    Severity.warning,
                )
            )

    for c in claim_list:
        check(
            c.id,
            c.quantity,
            {s.evidence_id for s in c.sources} | set(c.quantity.sources if c.quantity else []),
        )
    for a in graph.actions:
        for m in a.movements:
            ev_ids = set(m.amount.sources) | set(m.evidence_ids)
            cl = [claims[c] for c in m.claim_ids if c in claims]
            ev_ids |= {s.evidence_id for c in cl for s in c.sources}
            if not ev_ids:
                ev_ids |= set(a.evidence_ids)
                ev_ids |= {s.evidence_id for c in a.claim_ids if c in claims for s in claims[c].sources}
            check(m.id, m.amount, ev_ids)
    return out


def structural_diagnostics(graph: ActionGraph) -> list[Diagnostic]:
    return _structural(graph)

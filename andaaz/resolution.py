"""Pass 2: resolve claims and observations into an occurrence graph (plan sections 6, 7, 23, 27).

The model proposes occurrences, entities/batches, movements, ordering, corrections and
alternatives using **claim and evidence IDs only** — it never writes a number. Code reconciles the
proposal (``build_graph``):

- maps model-local entity/occurrence IDs to stable, namespaced IDs and rejects references to
  unknown claim, evidence, entity or occurrence IDs with diagnostics;
- derives each movement amount from the cited claim's validated quantity (following valid
  correction chains), from an observation's count, or as a typed relationship
  (``ExprRemainder`` / ``ExprScale(ExprRef)``) — arithmetic stays in the replay engine;
- checks execution status against the claims' modalities and verified associations: intentions,
  plans and instructions never become executions, summaries never move stock, negated actions and
  habitual or hypothetical claims never debit a batch;
- removes cyclic ordering and correction links rather than resolving them by insertion order.

Graph encoding consumed by the replay engine (see ``andaaz/replay.py``):

- A batch is an ``Entity`` of kind ``ingredient_batch`` (portions/mixtures use ``parent_ids``).
- Opening stock is a ``Movement`` with role ``starting_stock`` inside a stock action (predicate
  "take", ``reported_completed``), ordered before every action that uses the batch even when the
  total is disclosed later. Repeated identical declarations are merged into one movement.
- Uses, reserves, releases and refills are movements with roles ``use``, ``reserve``, ``release``
  and ``refill``. ``remaining`` / ``total_used`` movements are checks, not debits.
- "The rest" is ``QRelative(ExprRemainder(batch_ref, before_action=<this action>))``; "half of it"
  is ``QRelative(ExprScale(0.5, ExprRef(batch_ref, version=...)))``.
- Movements on ``planned``/``optional``/``conditional`` actions describe the instruction plan; the
  engine never debits them. Habitual amounts keep role ``habit``. Household counts carry a
  ``tool_ref`` (observed track, else ``cook-<tool>``). Occurrence-level alternatives use
  ``{"id": ..., "active": [action ids]}``. ``negated`` actions and summaries carry no movements.
- Movement amounts already use the effective (latest valid) claim of a correction chain; Pass 1
  links stay on ``Claim.corrects``. When the correcting and corrected claims sit in different
  occurrences, ``Edge(type="supersedes", src=NEW_ACTION, dst=OLD_ACTION)`` retires the old one.
  Claims support actions through ``supports`` edges and
  children point to summaries through ``part_of`` edges. Order is ``Action.before_ids``.
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from pydantic import Field

from andaaz.extraction import QUALIFIER_KINDS, REFERENCE_NOTE, REMAINDER_NOTE
from andaaz.model import ModelError, ModelRequest
from andaaz.prompts import load_prompt
from andaaz.referring import argument_refers
from andaaz.runtime import RunContext
from andaaz.schemas import (
    Action,
    ActionGraph,
    Artifact,
    Association,
    Claim,
    ClaimContext,
    ClaimKind,
    ClaimSet,
    Diagnostic,
    Edge,
    EdgeType,
    Entity,
    EntityKind,
    ExecutionStatus,
    ExprAdd,
    ExprRef,
    ExprRemainder,
    ExprScale,
    ExprSub,
    ExprUnresolved,
    FieldDecision,
    LinkStatus,
    Modality,
    Movement,
    ObservationEvidence,
    QApprox,
    QHouseholdCount,
    QRelative,
    QuantityRole,
    QUnknown,
    RecordingInput,
    Severity,
    SpeechEvidence,
    Stage,
    Strict,
    UncertaintyRecord,
)

PROMPT_NAME = "resolution"
PROMPT_VERSION = "v3"
MOVEMENT_ROLES = Literal[
    "starting_stock", "declared_total", "use", "reserve", "release", "refill", "remaining", "total_used"
]
CHECK_ROLES = {QuantityRole.remaining, QuantityRole.total_used}
NO_DEBIT_STATUSES = {ExecutionStatus.negated}
STOCK_ROLES = {QuantityRole.starting_stock, QuantityRole.declared_total}
_CURRENCY = {"rs", "rs.", "rupee", "rupees", "rupaye", "rupaya", "inr", "₹", "रुपये", "रुपए", "paisa", "paise"}


# ---------------------------------------------------------------------------
# Model-facing schema
# ---------------------------------------------------------------------------


class REntity(Strict):
    local_id: str
    kind: EntityKind
    label: str
    raw_terms: list[str] = []
    claim_ids: list[str] = []
    evidence_ids: list[str] = []
    parent_local_ids: list[str] = []
    container_local_id: str | None = None
    preparation_state: str | None = None


class RAmount(Strict):
    basis: Literal["claim", "remainder", "fraction_of_batch", "observation_count", "unknown"]
    claim_id: str | None = None
    batch_local_id: str | None = None
    reference_version: Literal["original", "before_action", "current"] | None = None
    observation_id: str | None = None
    reason: str | None = None


class RMovement(Strict):
    batch_local_id: str
    role: MOVEMENT_ROLES
    amount: RAmount
    source_local_id: str | None = None
    destination_local_id: str | None = None
    claim_ids: list[str] = []
    evidence_ids: list[str] = []


class ROccurrence(Strict):
    local_id: str
    predicate: str
    claim_ids: list[str] = []
    observation_ids: list[str] = []
    execution_status: ExecutionStatus
    is_summary: bool = False
    child_local_ids: list[str] = []
    input_local_ids: list[str] = []
    destination_local_id: str | None = None
    output_local_ids: list[str] = []
    movements: list[RMovement] = []
    before_local_ids: list[str] = Field(
        default=[],
        description="occurrences that happen AFTER this one (its successors, not its predecessors)",
    )
    intended_outcome: str | None = None
    reported_outcome: str | None = None
    observed_outcome: str | None = None
    rationale: str | None = None


class RCorrection(Strict):
    claim_id: str
    supersedes_claim_id: str
    field: str | None = None
    rationale: str | None = None


class RAlternative(Strict):
    label: str
    description: str
    occurrence_local_ids: list[str] = []


class RUncertainty(Strict):
    kind: Literal["occurrence", "identity", "referent", "amount", "order", "other"] = Field(
        "other",
        description="'occurrence' when the alternatives differ in which occurrences happened "
        "(one pour vs two); each alternative then lists exactly the occurrences active under it.",
    )
    description: str
    affected_occurrence_local_ids: list[str] = []
    affected_claim_ids: list[str] = []
    alternatives: list[RAlternative]
    resolvable_by: list[str] = []


class RGraph(Strict):
    entities: list[REntity] = []
    occurrences: list[ROccurrence] = []
    corrections: list[RCorrection] = []
    uncertainties: list[RUncertainty] = []


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------


def _claim_row(c: Claim, compact: bool = False) -> dict:
    row: dict = {
        "id": c.id,
        "evidence": [s.evidence_id for s in c.sources],
        "quote": c.original_text,
        "context": c.context,
        "kind": c.kind,
        "modality": c.modality,
    }
    if compact and c.translation_en:
        # Pass 2 reasons over the English gloss; the quote stays in the claim set for rendering
        del row["quote"]
    if c.translation_en:
        row["translation_en"] = c.translation_en
    if c.predicate:
        row["predicate"] = c.predicate
    if c.arguments:
        row["arguments"] = [
            {
                k: v
                for k, v in (
                    ("role", a.role),
                    ("text", None if compact and a.normalized else a.text),
                    ("normalized", a.normalized),
                    ("candidates", a.candidates or None),
                )
                if v
            }
            for a in c.arguments
        ]
    if c.quantity is not None:
        row["quantity"] = c.quantity.model_dump(mode="json", exclude={"sources"}, exclude_none=True)
    if c.quantity_role:
        row["quantity_role"] = c.quantity_role
    scope = c.scope.model_dump(mode="json", exclude_defaults=True)
    if scope:
        row["scope"] = scope
    if c.cue:
        row["cue"] = {"phrase": c.cue.phrase, "interpretation": c.cue.interpretation, "status": c.cue.status}
    if c.corrects:
        row["corrects"] = c.corrects
    return json.loads(json.dumps(row, default=str))


def _evidence_row(ev) -> dict:
    if isinstance(ev, SpeechEvidence):
        return {"id": ev.id, "kind": "speech", "start_ms": ev.start_ms, "end_ms": ev.end_ms, "text": ev.text}
    if isinstance(ev, ObservationEvidence):
        keys = (
            "action_hint",
            "source_track",
            "target_track",
            "tool_track",
            "material_description",
            "ingredient_candidates",
            "count",
            "possible_count",
            "count_unit",
            "state_description",
            "editorial_role",
            "visibility",
            "limitations",
        )
        row = {"id": ev.id, "kind": "observation", "start_ms": ev.start_ms, "end_ms": ev.end_ms}
        for k in keys:
            v = getattr(ev, k)
            if v not in (None, [], ""):
                row[k] = v
        return json.loads(json.dumps(row, default=str))
    row = {"id": ev.id, "kind": ev.kind, "start_ms": ev.start_ms, "end_ms": ev.end_ms}
    for k in ("text", "gap_kind", "note", "text_kind"):
        if getattr(ev, k, None):
            row[k] = getattr(ev, k)
    return row


_OBS_KEYS = (
    "action_hint",
    "source_track",
    "target_track",
    "tool_track",
    "material_description",
    "ingredient_candidates",
    "count",
    "possible_count",
    "count_unit",
    "state_description",
    "visibility",
)


def _compact_evidence_row(ev) -> dict | None:
    """Observations, displayed text and gaps only: speech reaches Pass 2 through the claims' quotes."""
    if isinstance(ev, SpeechEvidence):
        return None
    if isinstance(ev, ObservationEvidence):
        if ev.editorial_role == "unrelated":
            return None
        row = {"id": ev.id, "kind": "observation", "start_ms": ev.start_ms, "end_ms": ev.end_ms}
        for k in _OBS_KEYS:
            v = getattr(ev, k)
            if v not in (None, [], ""):
                row[k] = v[:160] if isinstance(v, str) else v
        return json.loads(json.dumps(row, default=str))
    return _evidence_row(ev)


def build_request(
    recording: RecordingInput, claims: ClaimSet, associations: list[Association]
) -> ModelRequest:
    prompt = load_prompt(PROMPT_NAME, PROMPT_VERSION)
    starts = {e.id: e.start_ms for e in recording.evidence}
    rows = [
        r
        for ev in sorted(recording.evidence, key=lambda e: (e.start_ms, e.id))
        if (r := _compact_evidence_row(ev)) is not None
    ]
    ev_lines = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) or "(none)"
    claim_lines = "\n".join(
        json.dumps(
            {"start_ms": starts.get(c.sources[0].evidence_id), **_claim_row(c, compact=True)},
            ensure_ascii=False,
        )
        for c in claims.claims
    )
    live = [a for a in associations if a.status == LinkStatus.supported]  # only these can support "observed"
    assoc_lines = (
        "\n".join(
            json.dumps(
                {
                    "id": a.association_id,
                    "claim_ids": a.claim_ids,
                    "observation_ids": a.observation_ids,
                    "relation": a.relation,
                    "status": a.status,
                },
                ensure_ascii=False,
            )
            for a in live
        )
        or "(none)"
    )
    user = "\n".join(
        [
            f"Recording: {recording.recording_id}. Speech is given as claims with their verbatim quotes.",
            "<evidence>",
            ev_lines,
            "</evidence>",
            "<claims>",
            claim_lines,
            "</claims>",
            "<associations>",
            assoc_lines,
            "</associations>",
            "Return the occurrence graph as one JSON object.",
        ]
    )
    from andaaz.structured_items import with_schema

    return with_schema(
        ModelRequest(
            stage=Stage.resolution,
            prompt_version=prompt.id,
            system=prompt.text,
            user_text=user,
            role="reason",
            max_tokens=8000,
        ),
        RGraph,
    )


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:32] or "x"


def bind_relative(expr, batch_ref: str, action_id: str, version: str | None):
    """Replace Pass 1 placeholders ("remainder:", "reference:") with typed batch references."""
    if isinstance(expr, ExprUnresolved) and expr.note:
        if expr.note.startswith(REMAINDER_NOTE):
            return ExprRemainder(batch_ref=batch_ref, before_action=action_id)
        if expr.note.startswith(REFERENCE_NOTE):
            v = version or "before_action"
            return ExprRef(
                batch_ref=batch_ref,
                version=v,
                action_ref=action_id if v in {"before_action", "after_action"} else None,
            )
        return expr
    if isinstance(expr, ExprScale):
        operand = bind_relative(expr.operand, batch_ref, action_id, version)
        return ExprScale(factor=expr.factor, operand=operand)
    if isinstance(expr, ExprAdd):
        return ExprAdd(operands=[bind_relative(o, batch_ref, action_id, version) for o in expr.operands])
    if isinstance(expr, ExprSub):
        return ExprSub(
            left=bind_relative(expr.left, batch_ref, action_id, version),
            right=bind_relative(expr.right, batch_ref, action_id, version),
        )
    return expr


def _effective_claims(
    claims: dict[str, Claim], corrections: dict[str, list[str]], diag
) -> dict[str, str | None]:
    """Map each claim to the claim that finally supersedes it (None = competing/cyclic).

    ``corrections`` maps an old claim ID to the claim IDs that supersede it.
    """
    result: dict[str, str | None] = {}
    for cid in claims:
        path = [cid]
        cur = cid
        while True:
            nxt = corrections.get(cur, [])
            if not nxt:
                result[cid] = cur
                break
            if len(set(nxt)) > 1:
                diag(
                    "resolution.competing_corrections",
                    "corrections compete without precedence",
                    [cur, *sorted(set(nxt))],
                    Severity.error,
                )
                result[cid] = None
                break
            cur = nxt[0]
            if cur in path:
                diag("resolution.correction_cycle", "correction chain is cyclic", path, Severity.error)
                result[cid] = None
                break
            path.append(cur)
    return result


def _action_time(a: Action, claim_time) -> tuple[int | None, bool]:
    """(start time, reliable). Executed or visually bounded actions have a reliable time."""
    if a.event_bounds_ms is not None:
        return a.event_bounds_ms[0], True
    times = [claim_time(c) for c in a.claim_ids]
    reliable = a.execution_status in {ExecutionStatus.reported_completed, ExecutionStatus.observed}
    return (min(times) if times else None), reliable


ORDER_TOLERANCE_MS = 2000


def _check_order_against_time(actions: list[Action], claims, claim_time, diag) -> None:
    """Order proposals are checked against the timeline. A proposal that is mostly backwards (a
    known Nova slip: predecessors listed as successors) is reversed; any edge that still contradicts
    two reliably timed actions is dropped."""
    timing = {a.id: _action_time(a, claim_time) for a in actions}
    pairs = [(a, b) for a in actions for b in a.before_ids if b in timing]

    def contradicts(a_id: str, b_id: str) -> bool | None:
        (ta, ra), (tb, rb) = timing[a_id], timing[b_id]
        if ta is None or tb is None:
            return None
        return tb + ORDER_TOLERANCE_MS < ta if (ra and rb) else None

    judged = [(a.id, b) for a, b in pairs if contradicts(a.id, b) is not None]
    backwards = [p for p in judged if contradicts(*p)]
    if judged and len(backwards) * 2 > len(judged):
        by_id = {a.id: a for a in actions}
        for a in actions:
            a.before_ids = []
        for a_id, b_id in [(a.id, b) for a, b in pairs]:
            if a_id not in by_id[b_id].before_ids:
                by_id[b_id].before_ids.append(a_id)
        diag(
            "resolution.order_reversed",
            "proposed order ran against the timeline; reversed",
            [p[0] for p in backwards],
        )
    for a in actions:
        for b in list(a.before_ids):
            if contradicts(a.id, b):
                a.before_ids.remove(b)
                diag("resolution.order_dropped", "order edge contradicts evidence times", [a.id, b])


def _derive_status(
    proposed: ExecutionStatus,
    mention: list[Claim],
    has_obs_support: bool,
    visual_only: bool,
    denial: bool = False,
) -> tuple[ExecutionStatus, list[str]]:
    mods = {c.modality for c in mention}
    basis: list[str] = []
    if has_obs_support or visual_only:
        basis.append("observed")
    if Modality.reported_completed in mods or Modality.observed in mods:
        basis.append("reported")
    if mods & {Modality.announced, Modality.intended, Modality.optional, Modality.conditional}:
        basis.append("planned")
    if Modality.negated in mods:
        basis.append("denied")
    if not basis:
        basis.append("unknown")

    executed = "observed" in basis or "reported" in basis
    if "denied" in basis and executed:
        return ExecutionStatus.disputed, basis
    allowed = {
        ExecutionStatus.observed: "observed" in basis,
        ExecutionStatus.reported_completed: executed,
        ExecutionStatus.planned: bool(mods & {Modality.announced, Modality.intended}),
        ExecutionStatus.optional: Modality.optional in mods,
        ExecutionStatus.conditional: Modality.conditional in mods,
        # a plan later called off ("चीनी मैं नहीं एड कर रही हूँ") may be negated when nothing shows it done
        ExecutionStatus.negated: Modality.negated in mods or (denial and not executed),
        ExecutionStatus.unknown: True,
        ExecutionStatus.disputed: True,
    }
    if allowed[proposed]:
        if proposed == ExecutionStatus.reported_completed and "observed" in basis and "reported" not in basis:
            return ExecutionStatus.observed, basis
        return proposed, basis
    if "observed" in basis:
        return ExecutionStatus.observed, basis
    if "reported" in basis:
        return ExecutionStatus.reported_completed, basis
    for mod, status in (
        (Modality.negated, ExecutionStatus.negated),
        (Modality.conditional, ExecutionStatus.conditional),
        (Modality.optional, ExecutionStatus.optional),
        (Modality.intended, ExecutionStatus.planned),
        (Modality.announced, ExecutionStatus.planned),
    ):
        if mod in mods:
            return status, basis
    return ExecutionStatus.unknown, basis


def build_graph(
    recording: RecordingInput, claim_set: ClaimSet, associations: list[Association], proposal: RGraph
) -> tuple[ActionGraph, list[Diagnostic]]:
    rid = recording.recording_id
    diags: list[Diagnostic] = []

    def diag(code: str, msg: str, ids: list[str], sev: Severity = Severity.warning) -> None:
        diags.append(
            Diagnostic(
                code=code, severity=sev, message=msg, ids=[str(i) for i in ids], stage=Stage.resolution
            )
        )

    claims = {c.id: c for c in claim_set.claims}
    evidence = {ev.id: ev for ev in recording.evidence}
    observations = {k: v for k, v in evidence.items() if isinstance(v, ObservationEvidence)}
    ev_start = {k: v.start_ms for k, v in evidence.items()}

    def known_claims(ids: list[str], where: str) -> list[str]:
        out = []
        for i in ids:
            if i in claims:
                out.append(i)
            else:
                diag("resolution.unknown_claim", f"unknown claim ID in {where}", [i])
        return list(dict.fromkeys(out))

    def known_evidence(ids: list[str], where: str) -> list[str]:
        out = []
        for i in ids:
            if i in evidence:
                out.append(i)
            else:
                diag("resolution.unknown_evidence", f"unknown evidence ID in {where}", [i])
        return list(dict.fromkeys(out))

    def claim_time(cid: str) -> int:
        return ev_start.get(claims[cid].sources[0].evidence_id, 10**12)

    # ---- entities -------------------------------------------------------
    ent_first: list[tuple[int, int, REntity]] = []
    seen_local: set[str] = set()
    for i, e in enumerate(proposal.entities):
        if e.local_id in seen_local:
            diag("resolution.duplicate_local_id", "duplicate entity local ID ignored", [e.local_id])
            continue
        seen_local.add(e.local_id)
        times = [claim_time(c) for c in e.claim_ids if c in claims] + [
            ev_start[x] for x in e.evidence_ids if x in ev_start
        ]
        ent_first.append((min(times, default=10**12), i, e))
    ent_first.sort(key=lambda t: (t[0], t[1]))
    ent_map: dict[str, str] = {}
    counts: dict[str, int] = defaultdict(int)
    for _, _, e in ent_first:
        base = f"{rid}:{_slug(e.label)}"
        counts[base] += 1
        ent_map[e.local_id] = f"{base}-{counts[base]}"

    def ent_ref(local: str | None, where: str) -> str | None:
        if local is None:
            return None
        if local not in ent_map:
            diag("resolution.unknown_entity", f"unknown entity reference in {where}", [local])
            return None
        return ent_map[local]

    entities: list[Entity] = []
    for _, _, e in ent_first:
        cl = known_claims(e.claim_ids, f"entity {e.local_id}")
        evs = known_evidence(e.evidence_ids, f"entity {e.local_id}")
        sources = list(dict.fromkeys([s.evidence_id for c in cl for s in claims[c].sources] + evs))
        entities.append(
            Entity(
                id=ent_map[e.local_id],
                kind=e.kind,
                label=e.label,
                raw_terms=e.raw_terms,
                parent_ids=[p for x in e.parent_local_ids if (p := ent_ref(x, "entity parent"))],
                container_ref=ent_ref(e.container_local_id, "entity container"),
                preparation_state=e.preparation_state,
                sources=sources,
            )
        )
    entity_by_id = {e.id: e for e in entities}

    # ---- corrections ----------------------------------------------------
    superseded_by: dict[str, list[str]] = defaultdict(list)
    edges: list[Edge] = []
    corr_pairs: list[tuple[str, str, list[str]]] = []
    for c in claims.values():
        if c.corrects and c.corrects in claims:
            corr_pairs.append((c.id, c.corrects, [s.evidence_id for s in c.sources]))
    for rc in proposal.corrections:
        if rc.claim_id not in claims or rc.supersedes_claim_id not in claims:
            diag(
                "resolution.correction_unknown_claim",
                "correction references an unknown claim",
                [rc.claim_id, rc.supersedes_claim_id],
            )
            continue
        if rc.claim_id == rc.supersedes_claim_id:
            continue
        corr_pairs.append(
            (rc.claim_id, rc.supersedes_claim_id, [s.evidence_id for s in claims[rc.claim_id].sources])
        )
    for new, old, _srcs in dict.fromkeys((n, o, tuple(s)) for n, o, s in corr_pairs):
        if new not in superseded_by[old]:
            superseded_by[old].append(new)
    effective = _effective_claims(claims, superseded_by, diag)
    claim_pairs = [(new, old) for old, news in superseded_by.items() for new in news]

    # ---- occurrences ----------------------------------------------------
    supported_assoc = [a for a in associations if a.status == LinkStatus.supported]
    occ_first: list[tuple[int, int, ROccurrence, list[str], list[str]]] = []
    seen_local = set()
    for i, o in enumerate(proposal.occurrences):
        if o.local_id in seen_local:
            diag("resolution.duplicate_local_id", "duplicate occurrence local ID ignored", [o.local_id])
            continue
        seen_local.add(o.local_id)
        cl = known_claims(o.claim_ids, f"occurrence {o.local_id}")
        obs = []
        for x in known_evidence(o.observation_ids, f"occurrence {o.local_id}"):
            if x in observations:
                obs.append(x)
            else:
                diag("resolution.not_an_observation", "observation_ids may only cite observations", [x])
        if not cl and not obs:
            diag(
                "resolution.unsupported_occurrence",
                "occurrence without known claims or observations dropped",
                [o.local_id],
            )
            continue
        mention = [claims[c] for c in cl if claims[c].kind not in QUALIFIER_KINDS]
        current = [c for c in mention if c.context == ClaimContext.current_batch]
        if mention and not current and not obs:
            diag(
                "resolution.non_current_context",
                "occurrence supported only by habitual, hypothetical or other-recipe claims dropped",
                [o.local_id, *cl],
            )
            continue
        if not mention and not obs:
            diag(
                "resolution.qualifier_only_occurrence",
                "conditions, prohibitions and outcomes qualify an occurrence; they are not one",
                [o.local_id, *cl],
                Severity.info,
            )
            continue
        times = [claim_time(c) for c in cl] + [ev_start[x] for x in obs]
        occ_first.append((min(times), i, o, cl, obs))
    occ_first.sort(key=lambda t: (t[0], t[1]))
    occ_first = _dedupe_occurrences(
        occ_first,
        claims,
        observations,
        diag,
        {e.id: e.text for e in recording.evidence if isinstance(e, SpeechEvidence)},
    )
    occ_first = _trim_visual(occ_first, claims, observations, diag)

    act_map: dict[str, str] = {}
    counts = defaultdict(int)
    for _, _, o, cl, obs in occ_first:
        anchor = min(cl + obs, key=lambda x: (claim_time(x) if x in claims else ev_start[x], x))
        anchor_ev = claims[anchor].sources[0].evidence_id if anchor in claims else anchor
        base = f"{rid}:act:{anchor_ev}:{_slug(o.predicate)}"
        counts[base] += 1
        act_map[o.local_id] = base if counts[base] == 1 else f"{base}-{counts[base]}"

    actions: list[Action] = []
    field_decisions: list[FieldDecision] = []
    for order, (_, _, o, cl, obs) in enumerate(occ_first):
        aid = act_map[o.local_id]
        mention = [
            claims[c]
            for c in cl
            if claims[c].kind not in QUALIFIER_KINDS and claims[c].context == ClaimContext.current_batch
        ]
        cl_set = set(cl)
        # A supported transfer can illustrate the motion without proving which food was added.
        assoc_ids = [
            a.association_id
            for a in supported_assoc
            if set(a.observation_ids) & set(obs)
            and (not cl or set(a.claim_ids) & cl_set)
            and "ingredient" not in a.unresolved
        ]
        has_obs_support = bool(assoc_ids)
        visual_only = bool(obs) and not mention
        denial = any(
            claims[c].kind == ClaimKind.prohibition and claims[c].context == ClaimContext.current_batch
            for c in cl
        )
        status, basis = _derive_status(o.execution_status, mention, has_obs_support, visual_only, denial)
        if status != o.execution_status:
            diag(
                "resolution.execution_status_adjusted",
                f"{o.execution_status} not supported by claims/associations; using {status}",
                [aid],
            )
        # movements
        movements: list[Movement] = []
        if o.is_summary and o.movements:
            diag("resolution.summary_movement_dropped", "a summary contributes no stock movement", [aid])
        elif status in NO_DEBIT_STATUSES and o.movements:
            diag("resolution.negated_movement_dropped", "a negated action moves no stock", [aid])
        else:
            for n, m in enumerate(o.movements, 1):
                mv = _build_movement(
                    m,
                    f"{aid}:m{n}",
                    aid,
                    cl,
                    obs,
                    claims,
                    observations,
                    effective,
                    ent_ref,
                    known_claims,
                    known_evidence,
                    diag,
                )
                if mv is not None:
                    movements.append(mv)
                    fd = _field_decision(mv)
                    if fd is not None:
                        field_decisions.append(fd)
        bounds = None
        if obs:
            bounds = (min(observations[x].start_ms for x in obs), max(observations[x].end_ms for x in obs))
        evidence_ids = list(dict.fromkeys([s.evidence_id for c in cl for s in claims[c].sources] + obs))
        actions.append(
            Action(
                id=aid,
                predicate=o.predicate,
                claim_ids=cl,
                evidence_ids=evidence_ids,
                association_ids=assoc_ids,
                execution_status=status,
                execution_basis=basis,
                input_entity_ids=[x for loc in o.input_local_ids if (x := ent_ref(loc, f"{aid} input"))],
                destination_id=ent_ref(o.destination_local_id, f"{aid} destination"),
                output_entity_ids=[x for loc in o.output_local_ids if (x := ent_ref(loc, f"{aid} output"))],
                movements=movements,
                is_summary=o.is_summary,
                intended_outcome=o.intended_outcome,
                reported_outcome=o.reported_outcome,
                observed_outcome=o.observed_outcome if (obs and has_obs_support or visual_only) else None,
                event_bounds_ms=bounds,
                display_order=order,
            )
        )
        if o.observed_outcome and not (has_obs_support or visual_only):
            diag(
                "resolution.observed_outcome_dropped",
                "observed outcome without verified visual support",
                [aid],
            )
        for c in cl:
            edges.append(
                Edge(
                    src=c, dst=aid, type=EdgeType.supports, sources=[s.evidence_id for s in claims[c].sources]
                )
            )
    entities, field_decisions = harden_graph(
        rid,
        actions,
        entities,
        claims,
        effective,
        diag,
        claim_time,
        {e.id: e.text for e in recording.evidence if isinstance(e, SpeechEvidence)},
    )
    from andaaz.curation import curate
    from andaaz.lexicon import DISH_WORDS

    dish_words = set(DISH_WORDS) | set(DISH_WORDS.values())
    entities = curate(actions, entities, dish_words, diag, claims)
    entity_by_id = {e.id: e for e in entities}
    action_by_id = {a.id: a for a in actions}
    # a correction whose claims sit in different occurrences supersedes the older occurrence
    owner = {c: a.id for a in actions for c in a.claim_ids}
    for new, old in claim_pairs:
        a_new, a_old = owner.get(new), owner.get(old)
        if a_new and a_old and a_new != a_old:
            edges.append(
                Edge(
                    src=a_new,
                    dst=a_old,
                    type=EdgeType.supersedes,
                    sources=[s.evidence_id for s in claims[new].sources],
                )
            )

    # ---- children, ordering ---------------------------------------------
    for _, _, o, _, _ in occ_first:
        aid = act_map[o.local_id]
        act = action_by_id[aid]
        for loc in o.child_local_ids:
            child = act_map.get(loc)
            if child is None or child == aid:
                diag("resolution.unknown_occurrence", "unknown child occurrence", [loc])
                continue
            act.child_ids.append(child)
            action_by_id[child].group_id = aid
            edges.append(Edge(src=child, dst=aid, type=EdgeType.part_of))
        for loc in o.before_local_ids:
            nxt = act_map.get(loc)
            if nxt is None or nxt == aid:
                diag("resolution.unknown_occurrence", "unknown ordering target", [loc])
                continue
            if nxt not in act.before_ids:
                act.before_ids.append(nxt)
    _check_order_against_time(actions, claims, claim_time, diag)
    # opening stock precedes every use of the batch, even when disclosed later
    stock_actions: dict[str, list[Action]] = defaultdict(list)
    for a in actions:
        for m in a.movements:
            if m.role in STOCK_ROLES:
                stock_actions[m.batch_ref].append(a)
    _merge_repeated_declarations(stock_actions, diag)
    for a in actions:
        for m in a.movements:
            if m.role in STOCK_ROLES:
                continue
            for s in stock_actions.get(m.batch_ref, []):
                if s.id != a.id and a.id not in s.before_ids:
                    s.before_ids.append(a.id)
    _break_order_cycles(actions, diag)

    # ---- uncertainties --------------------------------------------------
    uncertainties: list[UncertaintyRecord] = []
    for n, u in enumerate(proposal.uncertainties, 1):
        uid = f"{rid}:unc:{n}"
        dep_actions = [act_map[x] for x in u.affected_occurrence_local_ids if x in act_map]
        dep_claims = [c for c in u.affected_claim_ids if c in claims]
        alts = []
        used_ids: set[str] = set()
        for a in u.alternatives:
            alt_id = _slug(a.label).replace("-", "_")
            while alt_id in used_ids:
                alt_id += "_x"
            used_ids.add(alt_id)
            alt = {"id": alt_id, "label": a.label, "description": a.description}
            ids = [act_map[x] for x in a.occurrence_local_ids if x in act_map]
            if u.kind == "occurrence":
                alt["active"] = ids  # replay applies an action only under alternatives naming it
            elif ids:
                alt["action_ids"] = ids
            alts.append(alt)
        if not alts:
            continue
        uncertainties.append(
            UncertaintyRecord(
                id=uid,
                description=u.description,
                alternatives=alts,
                dependent_ids=dep_actions + dep_claims,
                resolvable_by=u.resolvable_by,
            )
        )
        for a in dep_actions:
            action_by_id[a].uncertainty_ids.append(uid)

    # entities referenced by movements must exist
    for a in actions:
        for m in a.movements:
            if m.batch_ref not in entity_by_id:
                diag("resolution.unknown_entity", "movement batch missing", [m.id])

    actions, edges, uncertainties = merge_restatements(
        actions, edges, uncertainties, entity_by_id, claims, {e.id: e for e in recording.evidence}, diag
    )
    graph = ActionGraph(
        recording_id=rid,
        entities=entities,
        actions=actions,
        edges=edges,
        uncertainties=uncertainties,
        field_decisions=field_decisions,
    )
    return graph, diags


def _build_movement(
    m: RMovement,
    mid: str,
    aid: str,
    action_claims: list[str],
    action_obs: list[str],
    claims: dict[str, Claim],
    observations: dict[str, ObservationEvidence],
    effective: dict[str, str | None],
    ent_ref,
    known_claims,
    known_evidence,
    diag,
) -> Movement | None:
    batch = ent_ref(m.batch_local_id, f"{mid} batch")
    if batch is None:
        diag("resolution.movement_dropped", "movement on an unknown batch dropped", [mid])
        return None
    role = QuantityRole(m.role)
    m_claims = known_claims(m.claim_ids, mid)
    m_evidence = known_evidence(m.evidence_ids, mid)
    a = m.amount
    amount = None
    support_claims = list(dict.fromkeys(action_claims + m_claims))
    if a.basis in {"claim", "remainder", "fraction_of_batch"} and a.claim_id is not None:
        if a.claim_id not in claims:
            diag(
                "resolution.unknown_claim",
                "movement amount cites an unknown claim; movement dropped",
                [mid, a.claim_id],
            )
            return None
        if a.claim_id not in support_claims:
            diag(
                "resolution.amount_claim_not_linked",
                "amount claim is not linked to this occurrence; movement dropped",
                [mid, a.claim_id],
            )
            return None
        eff = effective.get(a.claim_id)
        if eff is None:
            amount = QUnknown(
                reason="competing or cyclic corrections",
                sources=[s.evidence_id for s in claims[a.claim_id].sources],
            )
        else:
            if eff != a.claim_id:
                diag(
                    "resolution.amount_from_correction",
                    "amount taken from the correcting claim",
                    [mid, a.claim_id, eff],
                    Severity.info,
                )
                m_claims = list(dict.fromkeys(m_claims + [eff]))
            src = claims[eff]
            unit = (getattr(src.quantity, "unit", None) or "").strip().lower()
            if src.quantity_role == QuantityRole.other or unit in _CURRENCY or "/" in unit:
                diag(
                    "resolution.not_an_amount",
                    "a price, rate or other non-ingredient figure cannot be an ingredient amount",
                    [mid, eff],
                )
                return None
            if src.quantity_role == QuantityRole.habit or src.context == ClaimContext.habitual:
                diag(
                    "resolution.habit_amount",
                    "habitual amount kept with role habit (no ledger effect)",
                    [mid, eff],
                    Severity.info,
                )
                role = QuantityRole.habit
            elif src.context != ClaimContext.current_batch:
                diag(
                    "resolution.non_current_amount",
                    "hypothetical or other-recipe amounts cannot move stock",
                    [mid, eff],
                )
                return None
            amount = src.quantity
            if amount is None:
                amount = QUnknown(
                    reason="claim states no amount", sources=[s.evidence_id for s in src.sources]
                )
            if a.basis == "remainder" and not isinstance(amount, QRelative):
                amount = QRelative(
                    expr=ExprUnresolved(note=f"{REMAINDER_NOTE} {src.original_text}"),
                    sources=[s.evidence_id for s in src.sources],
                )
            if isinstance(amount, QRelative):
                ref_batch = ent_ref(a.batch_local_id, f"{mid} reference") if a.batch_local_id else batch
                amount = QRelative(
                    expr=bind_relative(amount.expr, ref_batch or batch, aid, a.reference_version),
                    sources=amount.sources,
                )
    elif a.basis == "remainder":
        ref_batch = ent_ref(a.batch_local_id, f"{mid} reference") if a.batch_local_id else batch
        amount = QRelative(
            expr=ExprRemainder(batch_ref=ref_batch or batch, before_action=aid),
            sources=[s.evidence_id for c in m_claims for s in claims[c].sources],
        )
    elif a.basis == "observation_count" and a.observation_id is not None:
        ob = observations.get(a.observation_id)
        if ob is None or a.observation_id not in action_obs:
            diag(
                "resolution.amount_observation_not_linked",
                "count observation not linked to occurrence; movement dropped",
                [mid, a.observation_id],
            )
            return None
        if ob.count is None or not ob.count_unit:
            diag("resolution.observation_without_count", "observation has no count", [mid, ob.id])
        else:
            amount = QHouseholdCount(
                value=ob.count, unit=ob.count_unit, tool_ref=ob.tool_track, sources=[ob.id]
            )
    if amount is None:
        amount = QUnknown(
            reason=a.reason or "amount not established",
            sources=[s.evidence_id for c in m_claims for s in claims[c].sources],
        )
    # an observed count that agrees with a spoken household count adds support
    if isinstance(amount, QHouseholdCount):
        extra = [
            o
            for o in action_obs
            if observations[o].count is not None
            and observations[o].count == amount.value
            and o not in amount.sources
        ]
        if extra:
            tool = amount.tool_ref or next(
                (observations[o].tool_track for o in extra if observations[o].tool_track), None
            )
            amount = amount.model_copy(update={"sources": amount.sources + extra, "tool_ref": tool})
    if isinstance(amount, QHouseholdCount) and amount.tool_ref is None:
        # name the utensil so the engine combines counts of the same tool and nothing else
        tool_arg = next(
            (
                arg.normalized or arg.text
                for c in support_claims
                for arg in claims[c].arguments
                if arg.role == "tool"
            ),
            None,
        )
        unit = amount.unit.removesuffix("ful") if amount.unit.endswith("ful") else amount.unit
        amount = amount.model_copy(update={"tool_ref": f"cook-{_slug(tool_arg or unit)}"})
    ev_ids = list(dict.fromkeys(m_evidence + list(amount.sources)))
    return Movement(
        id=mid,
        batch_ref=batch,
        source_ref=ent_ref(m.source_local_id, f"{mid} source"),
        destination_ref=ent_ref(m.destination_local_id, f"{mid} destination"),
        amount=amount,
        role=role,
        claim_ids=list(dict.fromkeys(m_claims or support_claims)),
        evidence_ids=ev_ids,
    )


# ---------------------------------------------------------------------------
# Deterministic guards (model-agnostic; tuned on Nova failure modes)
# ---------------------------------------------------------------------------

INGREDIENT_KINDS = {EntityKind.ingredient_batch, EntityKind.portion}
VESSEL_KINDS = {EntityKind.container, EntityKind.tool}
EXECUTION_EVIDENCE = {
    ExecutionStatus.observed,
    ExecutionStatus.reported_completed,
    ExecutionStatus.disputed,
    ExecutionStatus.unknown,
    ExecutionStatus.planned,
    ExecutionStatus.optional,
    ExecutionStatus.conditional,
}
VISUAL_MERGE_GAP_MS = 3000
REPEAT_MERGE_GAP_MS = 20000
DONE = {ExecutionStatus.reported_completed, ExecutionStatus.observed}
# "aur ghee daala": a second addition, never a restatement
_REPEAT_CUE = re.compile(
    r"(?<![\w\u0900-\u097F])(aur|phir|fir|dobara|again|more|another|और|फिर|दोबारा)"
    r"(?![\w\u0900-\u097F])",
    re.I,
)
# claims that can name what an occurrence moves (a price or a measurement aside cannot)
MENTION_KINDS = {
    ClaimKind.action_mention,
    ClaimKind.instruction,
    ClaimKind.inventory,
    ClaimKind.initial_state,
    ClaimKind.correction,
}


def _norm_name(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _entity_names(e: Entity) -> set[str]:
    return {n for n in (_norm_name(e.label), *(_norm_name(t) for t in e.raw_terms)) if n}


# words that point at something rather than name it; never an ingredient line of their own
PRONOUNS = {
    "it",
    "this",
    "that",
    "these",
    "those",
    "them",
    "everything",
    "all",
    "all of it",
    "contents",
    "the rest",
    "rest",
    "mixture",
    "this one",
    "that one",
    "something",
    "(omitted)",
    "ये",
    "यह",
    "इसे",
    "इसको",
    "उसे",
    "उसको",
    "सब",
    "सबको",
    "सारा",
}


_DETERMINERS = {
    "it",
    "this",
    "these",
    "those",
    "that",
    "everything",
    "contents",
    "ये",
    "यह",
    "इस",
    "इसे",
    "उस",
    "उसे",
    "सब",
    "वो",
    "वह",
    "ye",
    "yeh",
    "isko",
    "ise",
    "usko",
    "sab",
    "sabko",
    "woh",
    "vo",
}


def _is_pronoun(text: str | None) -> bool:
    t = _norm_name(text)
    first = t.split(" ", 1)[0] if t else ""
    return not t or t in PRONOUNS or first in _DETERMINERS or t.startswith(("the contents", "all of"))


def _claim_ingredients(c: Claim) -> list[tuple[str, set[str]]]:
    """(display label, names) for each ingredient argument of a claim; pronouns are skipped."""
    out = []
    for a in c.arguments:
        if a.role != "ingredient" or (_is_pronoun(a.normalized) and _is_pronoun(a.text) and not a.candidates):
            continue
        names = {n for n in (_norm_name(a.normalized), _norm_name(a.text)) if n and not _is_pronoun(n)}
        label = next((x for x in (a.normalized, a.text) if x and not _is_pronoun(x)), None)
        if label and len(label.split()) > 4:
            continue  # a clause, not a name ("जो भी हमारे जार में लगा हुआ है")
        if not label and a.candidates:
            label = a.candidates[0]
            names |= {_norm_name(x) for x in a.candidates}
        if label and names:
            out.append((label, names))
    return out


VISUAL_NEAR_SPEECH_MS = 20_000
VISUAL_TRANSFER_OVERLAP_MS = 10_000
TRANSFER_PREDICATES = {"add", "pour", "put", "sprinkle", "transfer", "drop", "tip", "mix in", "fold in"}


def _trim_visual(occ_first: list, claims: dict[str, Claim], observations: dict, diag) -> list:
    """Camera-only occurrences complete the narration; they do not multiply it. A camera-only
    manipulation (stir, scrape, scoop, hold) near narrated steps is a detail of those steps, and a
    camera-only addition that overlaps a narrated addition is that addition seen."""

    def span(item):
        _, _, _, cl, obs = item
        if obs:
            return min(observations[x].start_ms for x in obs), max(observations[x].end_ms for x in obs)
        return item[0], item[0]

    spoken = [x for x in occ_first if [c for c in x[3] if claims[c].kind not in QUALIFIER_KINDS]]
    out: list = []
    for item in occ_first:
        t0, _, o, cl, obs = item
        if cl or not obs:
            out.append(item)
            continue
        lo, hi = span(item)
        pred = _slug(o.predicate).replace("-", " ")
        if pred in TRANSFER_PREDICATES:
            host = next(
                (
                    x
                    for x in spoken
                    if _slug(x[2].predicate).replace("-", " ") in TRANSFER_PREDICATES
                    and span(x)[0] - VISUAL_TRANSFER_OVERLAP_MS <= hi
                    and lo <= span(x)[1] + VISUAL_TRANSFER_OVERLAP_MS
                ),
                None,
            )
            if host is None:
                # one pour seen as several shots: consecutive camera-only additions within 30 s
                last = out[-1] if out else None
                if (
                    last is not None
                    and not last[3]
                    and _slug(last[2].predicate).replace("-", " ") in TRANSFER_PREDICATES
                    and lo - span(last)[1] <= 30_000
                ):
                    host = last
            if host is not None:
                host[4].extend(x for x in obs if x not in host[4])
                diag(
                    "resolution.visual_merged_into_spoken",
                    "a seen addition is the narrated one",
                    [o.local_id, host[2].local_id],
                    Severity.info,
                )
                continue
            out.append(item)
            continue
        if spoken:  # the camera cannot tell why a hand stirs or holds: a detail, never a step
            diag(
                "resolution.visual_detail_dropped",
                f"camera-only '{o.predicate}' is a detail of nearby narrated steps",
                [o.local_id],
                Severity.info,
            )
            continue
        prev = next(
            (x for x in reversed(out) if not x[3] and _slug(x[2].predicate) == _slug(o.predicate)), None
        )
        if prev is not None and lo - span(prev)[1] <= 30_000:  # only reached when nothing is narrated
            prev[4].extend(x for x in obs if x not in prev[4])
            diag(
                "resolution.visual_occurrence_merged",
                "repeated camera-only action merged",
                [prev[2].local_id, o.local_id],
                Severity.info,
            )
            continue
        out.append(item)
    return out


def _dedupe_occurrences(
    occ_first: list,
    claims: dict[str, Claim],
    observations: dict,
    diag,
    speech_text: dict[str, str] | None = None,
) -> list:
    """One physical occurrence, one action: a mention claim belongs to its first occurrence only, and
    repeated visual-only proposals of the same action at the same place within seconds merge."""
    owned: set[str] = set()
    out: list = []
    speech_text = speech_text or {}
    for t0, i, o, cl, obs in occ_first:
        mentions = [c for c in cl if claims[c].kind not in QUALIFIER_KINDS]
        dup = [c for c in mentions if c in owned]
        if dup:
            diag(
                "resolution.duplicate_mention",
                "a claim already supports an earlier occurrence; link removed",
                [o.local_id, *dup],
                Severity.info,
            )
            cl = [c for c in cl if c not in dup]
            if not [c for c in cl if claims[c].kind not in QUALIFIER_KINDS] and not obs:
                diag(
                    "resolution.duplicate_occurrence",
                    "occurrence repeated an earlier one; merged",
                    [o.local_id],
                    Severity.info,
                )
                continue
        owned.update(c for c in cl if claims[c].kind not in QUALIFIER_KINDS)
        if not cl and obs:
            prev = next(
                (
                    p
                    for p in reversed(out)
                    if not p[3]
                    and _slug(p[2].predicate) == _slug(o.predicate)
                    and p[2].destination_local_id == o.destination_local_id
                ),
                None,
            )
            if prev is not None:
                prev_end = max(observations[x].end_ms for x in prev[4])
                start = min(observations[x].start_ms for x in obs)
                if start - prev_end <= VISUAL_MERGE_GAP_MS:
                    prev[4].extend(x for x in obs if x not in prev[4])
                    diag(
                        "resolution.visual_occurrence_merged",
                        "adjacent visual-only repeats merged",
                        [prev[2].local_id, o.local_id],
                        Severity.info,
                    )
                    continue
        prev = out[-1] if out else None
        same_span = (
            prev is not None
            and cl
            and prev[3]
            and {x.evidence_id for c in cl for x in claims[c].sources}
            <= {x.evidence_id for c in prev[3] for x in claims[c].sources}
        )
        if (
            same_span
            and _slug(prev[2].predicate) == _slug(o.predicate)
            and not any(m.amount.basis != "unknown" for m in o.movements)
            and (not o.input_local_ids or set(o.input_local_ids) <= set(prev[2].input_local_ids))
        ):
            # one sentence read as two claims ("…पाउडर डाल दे रही हूँ, कूट के डाली हूँ"): one step
            prev[3].extend(c for c in cl if c not in prev[3])
            prev[4].extend(x for x in obs if x not in prev[4])
            diag(
                "resolution.repeat_merged",
                "same sentence, same action",
                [prev[2].local_id, o.local_id],
                Severity.info,
            )
            continue
        if (
            prev is not None
            and cl
            and prev[3]
            and _slug(prev[2].predicate) == _slug(o.predicate)
            and (
                (o.input_local_ids and sorted(prev[2].input_local_ids) == sorted(o.input_local_ids))
                # "ye daal rahi hoon … daal deti hoon" with nothing named: the same addition again
                or (not o.input_local_ids and not o.movements and prev[2].input_local_ids)
            )
            and not any(
                _REPEAT_CUE.search(speech_text.get(s.evidence_id, "")) for c in cl for s in claims[c].sources
            )
            and (
                prev[2].execution_status == o.execution_status
                or (prev[2].execution_status == ExecutionStatus.planned and o.execution_status in DONE)
            )
            and not (
                any(m.amount.basis != "unknown" for m in o.movements)
                and any(m.amount.basis != "unknown" for m in prev[2].movements)
            )
            and t0 - prev[0] <= REPEAT_MERGE_GAP_MS
        ):
            # the cook restating one action ("इलायची डाल रही हूँ … कूट के डाली हूँ"), or announcing it and
            # then doing it, is one step; the later, done one keeps its status and its amount
            prev[3].extend(c for c in cl if c not in prev[3])
            prev[4].extend(x for x in obs if x not in prev[4])
            if o.execution_status != prev[2].execution_status or (
                o.movements and not any(m.amount.basis != "unknown" for m in prev[2].movements)
            ):
                merged = prev[2].model_copy(
                    update={
                        "execution_status": o.execution_status,
                        "movements": o.movements or prev[2].movements,
                    }
                )
                out[-1] = (prev[0], prev[1], merged, prev[3], prev[4])
            diag(
                "resolution.repeat_merged",
                "near-identical adjacent occurrence merged",
                [prev[2].local_id, o.local_id],
                Severity.info,
            )
            continue
        out.append((t0, i, o, cl, list(obs)))
    return out


def _hedged(c: Claim, q):
    """Exact or counted amounts said with a hedge ("1/2 कप के जैसा", "lagbhag") become approximate."""
    from andaaz.extraction import hedge_word

    word = hedge_word(c.original_text)
    if word is None:
        return q
    if q.kind == "exact":
        return QApprox(
            value=q.value, unit=q.unit, qualifier=word if word.isascii() else "about", sources=q.sources
        )
    if q.kind == "household_count" and not q.qualifier:
        return q.model_copy(update={"qualifier": word if word.isascii() else "about"})
    return q


def _bind_lone_remainder(a: Action, mentions: list[Claim], actions: list[Action], by_id, diag) -> None:
    """ "Baaki aakhir mein" with no ingredient named: when exactly one batch has a declared stock, the
    rest is the rest of that batch (anything else stays an open question)."""
    rem = next(
        (
            c
            for c in mentions
            if isinstance(c.quantity, QRelative)
            and isinstance(c.quantity.expr, ExprUnresolved)
            and (c.quantity.expr.note or "").startswith(REMAINDER_NOTE)
        ),
        None,
    )
    if rem is None or _claim_ingredients(rem):
        return
    stocked = {m.batch_ref for x in actions for m in x.movements if m.role in STOCK_ROLES}
    if len(stocked) != 1:
        return
    batch = next(iter(stocked))
    if batch not in by_id:
        return
    a.movements.append(
        Movement(
            id=f"{a.id}:m1",
            batch_ref=batch,
            destination_ref=a.destination_id,
            role=QuantityRole.use,
            amount=QRelative(
                expr=ExprRemainder(batch_ref=batch, before_action=a.id), sources=rem.quantity.sources
            ),
            claim_ids=[rem.id],
            evidence_ids=list(rem.quantity.sources),
        )
    )
    if batch not in a.input_entity_ids:
        a.input_entity_ids.append(batch)
    diag(
        "resolution.remainder_bound",
        "the rest refers to the only batch with a declared amount",
        [a.id, batch],
        Severity.info,
    )


def _call_off_plans(
    actions: list[Action], claims: dict[str, Claim], by_id: dict[str, Entity], claim_time, diag
) -> None:
    """ "चीनी हम हल्का सा ही डालेंगे" then later "चीनी मैं नहीं एड कर रही हूँ": a plan to add X followed by
    a statement that X is not being added is a plan called off, not a step plus a contradiction."""
    order = {c.id: claim_time(c.id) for c in claims.values()}
    for c in claims.values():
        if c.kind != ClaimKind.prohibition and c.modality not in {Modality.negated, Modality.prohibited}:
            continue
        if c.context != ClaimContext.current_batch or (
            c.predicate and base_verb(c.predicate) not in TRANSFER_PREDICATES
        ):
            continue
        names = {n for _, ns in _claim_ingredients(c) for n in ns}
        if not names:
            continue
        for a in actions:
            if a.execution_status != ExecutionStatus.planned or not a.claim_ids:
                continue
            if {"reported", "observed"} & set(a.execution_basis):
                continue
            if base_verb(a.predicate) not in TRANSFER_PREDICATES:
                continue
            batches = {m.batch_ref for m in a.movements} | set(a.input_entity_ids)
            if not any(_entity_names(by_id[b]) & names for b in batches if b in by_id):
                continue
            if max(order.get(x, -1) for x in a.claim_ids) >= order.get(c.id, -1):
                continue  # only a later refusal calls a plan off
            a.execution_status = ExecutionStatus.negated
            a.execution_basis = [*a.execution_basis, "denied"]
            a.movements = []
            if c.id not in a.claim_ids:
                a.claim_ids.append(c.id)
                a.evidence_ids = list(dict.fromkeys(a.evidence_ids + [s.evidence_id for s in c.sources]))
            diag("resolution.plan_called_off", "a later refusal calls off the planned addition", [a.id, c.id])


def _no_reuse_after_removal(
    actions: list[Action], by_id: dict[str, Entity], claim_time, diag, claims
) -> None:
    """Reject unsupported links to removed parts, preserving explicit reuse in speech."""
    from andaaz.curation import REMOVAL, removal_targets

    def start(a: Action) -> int:
        if a.event_bounds_ms:
            return a.event_bounds_ms[0]
        return min((claim_time(c) for c in a.claim_ids), default=0)

    removed: dict[str, int] = {}
    for a in sorted(actions, key=start):
        if a.execution_status == ExecutionStatus.negated:
            continue
        if base_verb(a.predicate) in REMOVAL:
            if a.movements:  # what is scooped out is not used in the dish
                diag(
                    "resolution.removal_movement_dropped",
                    "a removal moves nothing into the dish",
                    [m.id for m in a.movements],
                    Severity.info,
                )
                for m in a.movements:
                    if m.batch_ref not in a.input_entity_ids:
                        a.input_entity_ids.append(m.batch_ref)
                a.movements = []

            ins = [e for e in a.input_entity_ids if e in by_id and by_id[e].kind in INGREDIENT_KINDS]
            # "remove the seeds from the papaya": the part goes, the fruit stays
            for e in removal_targets(a.predicate, {i: by_id[i].label for i in ins}):
                removed.setdefault(e, start(a))
            continue
        if not removed:
            continue
        named = {
            _norm_name(x.normalized)
            for cid in a.claim_ids
            if cid in claims
            for x in claims[cid].arguments
            if x.role in {"ingredient", "portion"} and not argument_refers(x) and x.normalized
        }
        for eid in list(removed):
            if _norm_name(by_id[eid].label) in named:
                del removed[eid]
        hit = [
            e
            for e in a.input_entity_ids + [m.batch_ref for m in a.movements]
            if e in removed and start(a) >= removed[e]
        ]
        if not hit:
            continue
        a.input_entity_ids = [e for e in a.input_entity_ids if e not in hit]
        a.movements = [m for m in a.movements if m.batch_ref not in hit]
        diag(
            "resolution.removed_entity_reused",
            "an ingredient removed earlier was linked to a later use; link dropped",
            [a.id, *sorted(set(hit))],
        )


RESTATE_GAP_MS = 90_000
_AGAIN = re.compile(r"dobara|दोबारा|\bagain\b|\bmore\b|phir se|फिर से|aur thoda|और थोड़ा", re.I)
_DONE = {ExecutionStatus.reported_completed, ExecutionStatus.observed}


def merge_restatements(actions, edges, uncertainties, entity_by_id, claims, evidence, diag):
    """A plan and its execution are one occurrence ("ab main daalungi … daal diya"), and so is the same
    addition said twice: merge them into the done one. Separate additions stay separate when the cook
    says "again/more" or both state different exact amounts."""

    def start(a) -> int:
        if a.event_bounds_ms:
            return a.event_bounds_ms[0]
        ts = [
            evidence[s.evidence_id].start_ms
            for c in a.claim_ids
            if c in claims
            for s in claims[c].sources
            if s.evidence_id in evidence
        ]
        ts += [evidence[e].start_ms for e in a.evidence_ids if e in evidence]
        return min(ts) if ts else 0

    def food(a) -> frozenset:
        ids = set(a.input_entity_ids) | {m.batch_ref for m in a.movements}
        return frozenset(
            i
            for i in ids
            if i in entity_by_id and entity_by_id[i].kind.value in {"ingredient_batch", "mixture", "portion"}
        )

    def exact(a) -> set:
        return {
            (m.batch_ref, m.amount.model_dump_json())
            for m in a.movements
            if m.amount.kind not in {"unknown", "qualitative"}
        }

    def says_again(a) -> bool:
        """ "dobara / more / phir se" anywhere, or "aur <ingredient>" ("aur ghee daala"); a sentence that
        merely starts with "aur" is not a second addition."""
        for cid in a.claim_ids:
            c = claims.get(cid)
            if c is None:
                continue
            if _AGAIN.search(c.original_text):
                return True
            for x in c.arguments:
                if x.role in {"ingredient", "portion"} and x.text.strip():
                    rx = rf"(?<![\w\u0900-\u097F])(aur|और)\s+(\S+\s+)?{re.escape(x.text.strip())}"
                    if re.search(rx, c.original_text, re.I):
                        return True
        return False

    def special(a) -> bool:  # stock declarations, remainders and relative amounts are their own steps
        return any(m.role != QuantityRole.use or m.amount.kind == "relative" for m in a.movements)

    order = sorted(actions, key=lambda a: (start(a), a.id))
    gone: dict[str, str] = {}
    for i, a in enumerate(order):
        if a.id in gone or a.is_summary or a.execution_status == ExecutionStatus.negated:
            continue
        for b in order[i + 1 :]:
            if b.id in gone or b.is_summary or b.execution_status == ExecutionStatus.negated:
                continue
            if base_verb(a.predicate) != base_verb(b.predicate) or start(b) - start(a) > RESTATE_GAP_MS:
                continue
            if special(a) or special(b):
                continue
            fa, fb = food(a), food(b)
            if not fa or not fb or not (fa <= fb or fb <= fa):
                continue
            sa, sb = a.execution_status, b.execution_status
            if sa in _DONE and sb in _DONE:
                if says_again(b) or (exact(a) and exact(b) and exact(a) != exact(b)):
                    continue
                keep, drop = a, b
            elif sb in _DONE or (sa not in _DONE and sb not in _DONE):
                keep, drop = (b, a) if sb in _DONE else (a, b)
            else:
                keep, drop = a, b
            if keep.execution_status not in _DONE and drop.execution_status not in _DONE and keep is b:
                keep, drop = a, b
            keep.claim_ids = list(dict.fromkeys(keep.claim_ids + drop.claim_ids))
            keep.evidence_ids = list(dict.fromkeys(keep.evidence_ids + drop.evidence_ids))
            keep.association_ids = list(dict.fromkeys(keep.association_ids + drop.association_ids))
            keep.input_entity_ids = list(dict.fromkeys(keep.input_entity_ids + drop.input_entity_ids))
            if not exact(keep) and exact(drop):
                keep.movements = drop.movements  # the spoken amount travels with the merge
            elif not keep.movements:
                keep.movements = drop.movements
            if keep.destination_id is None:
                keep.destination_id = drop.destination_id
            basis = list(dict.fromkeys(keep.execution_basis + drop.execution_basis))
            keep.execution_basis = basis
            gone[drop.id] = keep.id
            diag(
                "resolution.restatement_merged",
                f"'{drop.predicate}' ({drop.execution_status.value}) is the same occurrence as "
                f"'{keep.predicate}' ({keep.execution_status.value})",
                [drop.id, keep.id],
                Severity.info,
            )
            if drop is a:
                break
    if not gone:
        return actions, edges, uncertainties

    def remap(text: str) -> str:
        for old, new in gone.items():
            while new in gone:
                new = gone[new]
            text = text.replace(f'"{old}"', f'"{new}"')
        return text

    ctx = {"trusted_artifact": True}
    kept = []
    for a in actions:
        if a.id in gone:
            continue
        d = json.loads(remap(a.model_dump_json()))
        for f in ("before_ids", "child_ids"):
            d[f] = [x for x in dict.fromkeys(d[f]) if x != d["id"]]
        if d.get("group_id") == d["id"]:
            d["group_id"] = None
        kept.append(Action.model_validate(d, context=ctx))
    new_edges, seen = [], set()
    for e in edges:
        e2 = type(e).model_validate(json.loads(remap(e.model_dump_json())), context=ctx)
        key = (e2.src, e2.dst, e2.type)
        if e2.src == e2.dst or key in seen:
            continue
        seen.add(key)
        new_edges.append(e2)
    new_unc = [
        type(u).model_validate(json.loads(remap(u.model_dump_json())), context=ctx) for u in uncertainties
    ]
    for u in new_unc:
        u.dependent_ids = list(dict.fromkeys(u.dependent_ids))
    return kept, new_edges, new_unc


def base_verb(predicate: str) -> str:
    from andaaz.render import base_phrase

    return base_phrase(predicate.strip().lower().replace("_", " "))


def harden_graph(
    rid: str,
    actions: list[Action],
    entities: list[Entity],
    claims: dict[str, Claim],
    effective: dict[str, str | None],
    diag,
    claim_time=None,
    speech_text: dict[str, str] | None = None,
) -> tuple[list[Entity], list[FieldDecision]]:
    """Guards applied to every proposal:

    1. vessels and tools are never a movement's batch: reroute to the occurrence's ingredient, else drop;
    2. a movement without an amount takes the amount its own claims state (hedges kept);
       an executed addition with a stated amount but no movement gets one;
    3. every ingredient named by a claim of an occurring action exists as an ingredient entity.
    """
    entities = list(entities)
    by_id = {e.id: e for e in entities}
    speech_text = speech_text or {}
    from andaaz.extraction import _kitchen_measure

    for a in actions:  # "1 load of chunks" (often a camera count): not a kitchen measure, so no amount
        for m in a.movements:
            if m.amount.kind == "household_count" and not _kitchen_measure(m.amount.unit):
                why = f"'{m.amount.unit}' is not a kitchen measure"
                m.amount = QUnknown(reason=why, sources=m.amount.sources)
                diag("resolution.unit_not_a_measure", "count of a non-measure dropped", [a.id])

    def find_ingredient(names: set[str]) -> Entity | None:
        for e in entities:
            if e.kind in INGREDIENT_KINDS and _entity_names(e) & names:
                return e
        return None

    def new_ingredient(label: str, names: set[str], sources: list[str]) -> Entity:
        base = f"{rid}:{_slug(label)}"
        n = 1
        while f"{base}-{n}" in by_id:
            n += 1
        ent = Entity(
            id=f"{base}-{n}",
            kind=EntityKind.ingredient_batch,
            label=label,
            raw_terms=sorted(names - {_norm_name(label)}),
            sources=sources,
        )
        entities.append(ent)
        by_id[ent.id] = ent
        return ent

    def mention_claims(a: Action) -> list[Claim]:
        out = []
        for cid in a.claim_ids:
            eff = effective.get(cid) or cid
            c = claims.get(eff)
            if (
                c is not None
                and c.kind in MENTION_KINDS
                and c.context == ClaimContext.current_batch
                and c.quantity_role not in {QuantityRole.other, QuantityRole.habit}
            ):
                out.append(c)
        return out

    for a in actions:
        if a.execution_status not in EXECUTION_EVIDENCE:
            continue
        mentions = mention_claims(a)
        # guard 3: ingredients named by the occurrence's claims exist as entities and inputs
        for c in mentions:
            for label, names in _claim_ingredients(c):
                ent = find_ingredient(names)
                if ent is None:
                    ent = new_ingredient(label, names, [s.evidence_id for s in c.sources])
                    diag(
                        "resolution.ingredient_entity_added",
                        "claimed ingredient had no entity",
                        [a.id, ent.id],
                        Severity.info,
                    )
                if ent.id not in a.input_entity_ids:
                    a.input_entity_ids.append(ent.id)
        ingredients_here = [
            by_id[x] for x in a.input_entity_ids if x in by_id and by_id[x].kind in INGREDIENT_KINDS
        ]

        # guard 1: vessels and tools are places and utensils, not ingredients
        kept: list[Movement] = []
        for m in a.movements:
            if m.role == QuantityRole.starting_stock and m.amount.kind == "unknown":
                diag(
                    "resolution.unknown_stock_dropped",
                    "an opening stock with no amount says nothing",
                    [m.id],
                    Severity.info,
                )
                continue
            ent = by_id.get(m.batch_ref)
            if ent is not None and ent.kind in VESSEL_KINDS:
                own = [
                    e
                    for c in mentions
                    for _, names in _claim_ingredients(c)
                    if c.id in m.claim_ids or not m.claim_ids
                    for e in [find_ingredient(names)]
                    if e is not None
                ]
                target = (own or ingredients_here or [None])[0]
                if target is None:
                    diag(
                        "resolution.vessel_batch_dropped",
                        f"movement on {ent.kind.value} '{ent.label}' "
                        "with no ingredient to reroute to was dropped",
                        [m.id, ent.id],
                    )
                    continue
                m.destination_ref = m.destination_ref or (
                    ent.id if ent.kind == EntityKind.container else None
                )
                if ent.kind == EntityKind.container and a.destination_id is None:
                    a.destination_id = ent.id
                m.batch_ref = target.id
                diag(
                    "resolution.vessel_batch_rerouted",
                    f"movement on '{ent.label}' rerouted to '{target.label}'",
                    [m.id, ent.id, target.id],
                    Severity.info,
                )
            if (
                any(k.batch_ref == m.batch_ref and k.role == m.role for k in kept)
                and m.amount.kind == "unknown"
            ):
                diag(
                    "resolution.duplicate_movement",
                    "repeated movement of one batch merged",
                    [m.id],
                    Severity.info,
                )
                continue
            kept.append(m)
        a.movements = kept

        # guard 2: carry a spoken amount into a movement that has none
        def stated(c: Claim):
            q = c.quantity
            if q is None or q.kind in {"unknown", "relative", "condition"}:
                return None
            if c.quantity_role in {QuantityRole.habit, QuantityRole.other}:
                return None
            return q

        spoken_ids = {s.evidence_id for c in mentions for s in c.sources}

        def camera_count(m, spoken_ids=spoken_ids) -> bool:
            """A count only the camera made ("1 load"), while the cook states the amount."""
            src = list(m.amount.sources)
            return (
                m.amount.kind == "household_count"
                and bool(src)
                and not (set(src) & spoken_ids)
                and all(x.startswith(("V", "O", "R", "P")) for x in src)
            )

        for m in a.movements:
            if (m.amount.kind != "unknown" and not camera_count(m)) or m.role in STOCK_ROLES:
                continue
            if "correction" in (getattr(m.amount, "reason", None) or ""):
                continue  # a conflict stays visible; never paper over it with an earlier claim
            batch = by_id.get(m.batch_ref)
            names = _entity_names(batch) if batch else set()
            single = len({x.batch_ref for x in a.movements}) == 1
            for c in mentions:
                q = stated(c)
                ings = _claim_ingredients(c)
                if effective.get(c.id) != c.id:
                    continue
                if q is None or not (any(n & names for _, n in ings) or (not ings and single)):
                    continue
                m.amount = _hedged(c, q)
                m.claim_ids = list(dict.fromkeys(m.claim_ids + [c.id]))
                m.evidence_ids = list(dict.fromkeys(m.evidence_ids + list(q.sources)))
                diag(
                    "resolution.amount_from_claim",
                    "movement took the amount its claim states",
                    [m.id, c.id],
                    Severity.info,
                )
                break
        if not a.movements and not a.is_summary and a.execution_status != ExecutionStatus.negated:
            _bind_lone_remainder(a, mentions, actions, by_id, diag)
        if not a.movements and not a.is_summary and a.execution_status != ExecutionStatus.negated:
            for c in mentions:
                q = stated(c)
                ings = _claim_ingredients(c)
                if q is None or len(ings) != 1 or c.quantity_role not in {None, QuantityRole.use}:
                    continue
                ent = find_ingredient(ings[0][1])
                if ent is None:
                    continue
                mid = f"{a.id}:m{len(a.movements) + 1}"
                a.movements.append(
                    Movement(
                        id=mid,
                        batch_ref=ent.id,
                        destination_ref=a.destination_id,
                        amount=_hedged(c, q),
                        role=QuantityRole.use,
                        claim_ids=[c.id],
                        evidence_ids=list(q.sources),
                    )
                )
                diag(
                    "resolution.movement_from_claim",
                    "stated amount of an occurring addition became a movement",
                    [mid, c.id],
                    Severity.info,
                )
                break

    if claim_time is not None:
        _call_off_plans(actions, claims, by_id, claim_time, diag)
        _no_reuse_after_removal(actions, by_id, claim_time, diag, claims)
    live = [a for a in actions if a.execution_status != ExecutionStatus.negated]
    used = {x for a in live for x in a.input_entity_ids + a.output_entity_ids} | {
        m.batch_ref for a in live for m in a.movements
    }
    # evidence that supports something other than a prohibition or a refusal
    called_off = {c for a in actions if a.execution_status == ExecutionStatus.negated for c in a.claim_ids}
    positive_ev = {
        s.evidence_id
        for c in claims.values()
        if c.kind in MENTION_KINDS
        and c.modality != Modality.negated
        and c.context == ClaimContext.current_batch
        and c.id not in called_off
        for s in c.sources
    }
    # any claim that names it outside a refusal or prohibition ("थोड़ा सा घी" as a measurement,
    # jaggery given the mixture role) makes it a spoken ingredient
    spoken_names = {
        n
        for c in claims.values()
        if c.kind not in {ClaimKind.prohibition, ClaimKind.summary}
        and c.modality != Modality.negated
        and c.id not in called_off
        and c.context == ClaimContext.current_batch
        for x in c.arguments
        if x.role in {"ingredient", "mixture", "portion"} and not argument_refers(x)
        for n in {_norm_name(x.normalized), _norm_name(x.text)} - {""}
    }
    moved = {m.batch_ref for a in live for m in a.movements}

    def keep(e: Entity) -> bool:
        if e.kind not in INGREDIENT_KINDS or e.id in moved:
            return True
        if _is_pronoun(e.label):
            return False
        if e.id in used:
            return bool(_entity_names(e) & spoken_names)
        # an unused entity is an ingredient line only when the cook names it outside a prohibition;
        # a material the camera described ("yellow granules") is not an ingredient of its own
        if _entity_names(e) & spoken_names:
            return True
        # the cook said the word inside an action mention the model summarised differently ("… ये हम घी")
        said = [speech_text.get(x, "") for x in e.sources if x in positive_ev]
        terms = [t for t in e.raw_terms if t and not t.isascii()]
        return any(t in text for t in terms for text in said)

    kept_entities = []
    for e in entities:
        if keep(e):
            kept_entities.append(e)
        else:
            diag(
                "resolution.ingredient_entity_dropped",
                f"'{e.label}' is only refused, prohibited or a pronoun; not an ingredient line",
                [e.id],
                Severity.info,
            )
    gone = {e.id for e in entities} - {e.id for e in kept_entities}
    for a in actions:
        a.input_entity_ids = [x for x in a.input_entity_ids if x not in gone]
        a.output_entity_ids = [x for x in a.output_entity_ids if x not in gone]
        a.movements = [m for m in a.movements if m.batch_ref not in gone]
    field_decisions = [fd for a in actions for m in a.movements if (fd := _field_decision(m)) is not None]
    return kept_entities, field_decisions


def _field_decision(mv: Movement) -> FieldDecision | None:
    q = mv.amount
    if q.kind == "household_count" and q.verified_capacity is None:
        return FieldDecision(
            subject_id=mv.id,
            field="absolute_amount",
            status=LinkStatus.unresolved,
            value_origin="none",
            missing_evidence=[f"{q.unit} capacity"],
            stop_reason="household count without calibration",
        )
    if q.kind in {"qualitative", "unknown"}:
        return FieldDecision(
            subject_id=mv.id,
            field="absolute_amount",
            status=LinkStatus.unresolved,
            value_origin="none",
            missing_evidence=["measurement"],
        )
    return None


def _same_amount(a, b) -> bool:
    return a.model_dump(exclude={"sources"}) == b.model_dump(exclude={"sources"})


def _merge_repeated_declarations(stock_actions: dict[str, list[Action]], diag) -> None:
    for batch, acts in stock_actions.items():
        if len(acts) < 2:
            continue
        first = acts[0]
        first_mv = next(m for m in first.movements if m.role in STOCK_ROLES)
        for other in acts[1:]:
            mv = next(m for m in other.movements if m.role in STOCK_ROLES)
            if _same_amount(first_mv.amount, mv.amount):
                other.movements = [m for m in other.movements if m is not mv]
                first_mv.claim_ids = list(dict.fromkeys(first_mv.claim_ids + mv.claim_ids))
                first_mv.evidence_ids = list(dict.fromkeys(first_mv.evidence_ids + mv.evidence_ids))
                diag(
                    "resolution.repeated_declaration_merged",
                    "a repeated stock declaration does not reset the batch",
                    [first.id, other.id],
                    Severity.info,
                )
            else:
                diag(
                    "resolution.conflicting_stock_declarations",
                    "different opening amounts for one batch",
                    [batch, first.id, other.id],
                    Severity.error,
                )
        stock_actions[batch] = [a for a in acts if any(m.role in STOCK_ROLES for m in a.movements)]


def _break_order_cycles(actions: list[Action], diag) -> None:
    by_id = {a.id: a for a in actions}
    while True:
        cycle = _find_cycle(by_id)
        if not cycle:
            return
        src, dst = cycle[-2], cycle[-1]
        by_id[src].before_ids.remove(dst)
        diag("resolution.order_cycle", "cyclic ordering edge removed", cycle, Severity.error)


def _find_cycle(by_id: dict[str, Action]) -> list[str] | None:
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(n: str) -> list[str] | None:
        state[n] = 1
        stack.append(n)
        for m in by_id[n].before_ids:
            if m not in by_id:
                continue
            if state.get(m) == 1:
                return stack[stack.index(m) :] + [m]
            if state.get(m) is None:
                found = visit(m)
                if found:
                    return found
        stack.pop()
        state[n] = 2
        return None

    for n in by_id:
        if state.get(n) is None:
            found = visit(n)
            if found:
                return found
    return None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


_MODALITY_STATUS = {
    Modality.reported_completed: ExecutionStatus.reported_completed,
    Modality.observed: ExecutionStatus.observed,
    Modality.announced: ExecutionStatus.planned,
    Modality.intended: ExecutionStatus.planned,
    Modality.optional: ExecutionStatus.optional,
    Modality.conditional: ExecutionStatus.conditional,
    Modality.negated: ExecutionStatus.negated,
}


def _is_stock_claim(c: Claim) -> bool:
    return (
        c.kind in {ClaimKind.inventory, ClaimKind.initial_state}
        and c.context == ClaimContext.current_batch
        and c.quantity_role in STOCK_ROLES
        and c.quantity is not None
        and c.quantity.kind in {"exact", "approximate", "range", "household_count"}
        and len(_claim_ingredients(c)) == 1
    )


def _is_occurrence_claim(c: Claim) -> bool:
    return (
        c.kind in {ClaimKind.action_mention, ClaimKind.instruction}
        and c.context == ClaimContext.current_batch
        and bool(c.predicate)
        and c.modality in _MODALITY_STATUS
    )


def fallback_proposal(claims: ClaimSet) -> RGraph:
    """Conservative graph when the model returns nothing: one occurrence per action claim, one entity
    per named ingredient, a use movement only for transfers whose claim names one ingredient."""
    from andaaz.render import is_transfer

    entities: dict[str, REntity] = {}
    occurrences: list[ROccurrence] = []
    for n, c in enumerate(claims.claims):
        if _is_stock_claim(c):
            label, _ = _claim_ingredients(c)[0]
            key = _norm_name(label)
            if key not in entities:
                entities[key] = REntity(
                    local_id=f"e{len(entities) + 1}",
                    kind=EntityKind.ingredient_batch,
                    label=label,
                    claim_ids=[c.id],
                )
            occurrences.append(
                ROccurrence(
                    local_id=f"o{n}",
                    predicate="take",
                    claim_ids=[c.id],
                    execution_status=ExecutionStatus.reported_completed,
                    movements=[
                        RMovement(
                            batch_local_id=entities[key].local_id,
                            role=c.quantity_role.value,
                            amount=RAmount(basis="claim", claim_id=c.id),
                        )
                    ],
                )
            )
            continue
        if not _is_occurrence_claim(c):
            continue
        ings = _claim_ingredients(c)
        locals_ = []
        for label, _names in ings:
            key = _norm_name(label)
            if key not in entities:
                entities[key] = REntity(
                    local_id=f"e{len(entities) + 1}",
                    kind=EntityKind.ingredient_batch,
                    label=label,
                    claim_ids=[c.id],
                )
            locals_.append(entities[key].local_id)
        movements = []
        if is_transfer(c.predicate or "") and len(locals_) == 1:
            basis = "claim" if c.quantity is not None else "unknown"
            movements.append(
                RMovement(
                    batch_local_id=locals_[0],
                    role="use",
                    amount=RAmount(
                        basis=basis,
                        claim_id=c.id if basis == "claim" else None,
                        reason=None if basis == "claim" else "not stated",
                    ),
                )
            )
        occurrences.append(
            ROccurrence(
                local_id=f"o{n}",
                predicate=c.predicate or "do",
                claim_ids=[c.id],
                execution_status=_MODALITY_STATUS[c.modality],
                input_local_ids=locals_,
                movements=movements,
            )
        )
    return RGraph(entities=list(entities.values()), occurrences=occurrences)


def cover_unplaced_claims(proposal: RGraph, claims: ClaimSet, diags: list[Diagnostic]) -> RGraph:
    """An action claim the model placed nowhere still becomes an occurrence of its own (when the
    model placed some): nothing the cook said they did disappears from the steps."""
    if not proposal.occurrences:
        return proposal
    covered = {c for o in proposal.occurrences for c in o.claim_ids}
    loose = [
        c for c in claims.claims if (_is_occurrence_claim(c) or _is_stock_claim(c)) and c.id not in covered
    ]
    if not loose:
        return proposal
    extra = fallback_proposal(ClaimSet(claims=loose))
    names = {}
    for e in proposal.entities:
        for n in {_norm_name(e.label), *(_norm_name(t) for t in e.raw_terms)}:
            names.setdefault(n, e.local_id)
    remap, entities = {}, list(proposal.entities)
    for e in extra.entities:
        hit = names.get(_norm_name(e.label))
        if hit:
            remap[e.local_id] = hit
        else:
            remap[e.local_id] = f"u-{e.local_id}"
            entities.append(e.model_copy(update={"local_id": remap[e.local_id]}))
    occs = list(proposal.occurrences)
    for o in extra.occurrences:
        occs.append(
            o.model_copy(
                update={
                    "local_id": f"u-{o.local_id}",
                    "input_local_ids": [remap[x] for x in o.input_local_ids],
                    "movements": [
                        m.model_copy(update={"batch_local_id": remap[m.batch_local_id]}) for m in o.movements
                    ],
                }
            )
        )
    diags.append(
        Diagnostic(
            code="resolution.unplaced_claims_covered",
            severity=Severity.info,
            message=f"{len(loose)} action claim(s) the model left out became occurrences",
            ids=[c.id for c in loose],
            stage=Stage.resolution,
        )
    )
    return proposal.model_copy(update={"entities": entities, "occurrences": occs})


BATCH_CLAIMS = 10
MAX_PARALLEL = 8


def batch_claims(recording: RecordingInput, claims: ClaimSet, size: int | None = None) -> list[list[Claim]]:
    """Claims in time order, cut into windows of about ``size`` at the widest pauses."""
    size = size or BATCH_CLAIMS
    start = {e.id: e.start_ms for e in recording.evidence}
    ordered = sorted(claims.claims, key=lambda c: (min(start.get(s.evidence_id, 0) for s in c.sources), c.id))
    if len(ordered) <= size + size // 2:
        return [ordered] if ordered else []
    t = [min(start.get(s.evidence_id, 0) for s in c.sources) for c in ordered]
    out, lo = [], 0
    while lo < len(ordered):
        hi = min(lo + size, len(ordered))
        if len(ordered) - hi < size // 2:
            hi = len(ordered)  # no tiny tail batch
        elif hi < len(ordered):
            cands = range(lo + (2 * size) // 3, min(lo + size + size // 3, len(ordered)) + 1)
            hi = max(
                cands, key=lambda i: (t[i] - t[i - 1] if 0 < i < len(ordered) else 0, -abs(i - lo - size))
            )
        # a correction stays with the claim it corrects
        ids = {c.id for c in ordered[lo:hi]}
        while hi < len(ordered) and ordered[hi].corrects in ids:
            hi += 1
        out.append(ordered[lo:hi])
        lo = hi
    return out


def _batch_recording(recording: RecordingInput, batches: list[list[Claim]], n: int) -> RecordingInput:
    """The evidence a batch sees: its time window, cut halfway between neighbouring batches."""
    start = {e.id: e.start_ms for e in recording.evidence}
    first = [min(start.get(s.evidence_id, 0) for c in b for s in c.sources) for b in batches]
    last = [max(start.get(s.evidence_id, 0) for c in b for s in c.sources) for b in batches]
    lo = -1 if n == 0 else (last[n - 1] + first[n]) // 2
    hi = 10**12 if n == len(batches) - 1 else (last[n] + first[n + 1]) // 2
    cited = {s.evidence_id for c in batches[n] for s in c.sources}
    keep = [e for e in recording.evidence if e.id in cited or lo < e.start_ms <= hi]
    return recording.model_copy(update={"evidence": keep})


def merge_proposals(parts: list[RGraph]) -> RGraph:
    """Merge batch proposals: local IDs are namespaced per batch, same-label entities are unified."""
    entities: list[REntity] = []
    by_label: dict[tuple[str, str], str] = {}
    occurrences, corrections, uncertainties = [], [], []
    for n, g in enumerate(parts):
        ent_map: dict[str, str] = {}
        for e in g.entities:
            key = (e.kind.value, _norm_name(e.label))
            if key in by_label:
                ent_map[e.local_id] = by_label[key]
                continue
            new = f"b{n}.{e.local_id}"
            ent_map[e.local_id] = by_label[key] = new
            entities.append(e.model_copy(update={"local_id": new}))
        for e in entities:  # parents and containers inside this batch
            if e.local_id.startswith(f"b{n}."):
                e.parent_local_ids = [ent_map.get(x, f"b{n}.{x}") for x in e.parent_local_ids]
                if e.container_local_id:
                    e.container_local_id = ent_map.get(e.container_local_id, f"b{n}.{e.container_local_id}")
        occ = {o.local_id: f"b{n}.{o.local_id}" for o in g.occurrences}

        def ent(x, m=ent_map, n=n):
            return None if x is None else m.get(x, f"b{n}.{x}")

        for o in g.occurrences:
            occurrences.append(
                o.model_copy(
                    update={
                        "local_id": occ[o.local_id],
                        "child_local_ids": [occ.get(x, f"b{n}.{x}") for x in o.child_local_ids],
                        "before_local_ids": [occ.get(x, f"b{n}.{x}") for x in o.before_local_ids],
                        "input_local_ids": [ent(x) for x in o.input_local_ids],
                        "output_local_ids": [ent(x) for x in o.output_local_ids],
                        "destination_local_id": ent(o.destination_local_id),
                        "movements": [
                            m.model_copy(
                                update={
                                    "batch_local_id": ent(m.batch_local_id),
                                    "source_local_id": ent(m.source_local_id),
                                    "destination_local_id": ent(m.destination_local_id),
                                    "amount": m.amount.model_copy(
                                        update={"batch_local_id": ent(m.amount.batch_local_id)}
                                    ),
                                }
                            )
                            for m in o.movements
                        ],
                    }
                )
            )
        corrections += g.corrections
        for u in g.uncertainties:
            uncertainties.append(
                u.model_copy(
                    update={
                        "affected_occurrence_local_ids": [
                            occ.get(x, f"b{n}.{x}") for x in u.affected_occurrence_local_ids
                        ],
                        "alternatives": [
                            a.model_copy(
                                update={
                                    "occurrence_local_ids": [
                                        occ.get(x, f"b{n}.{x}") for x in a.occurrence_local_ids
                                    ]
                                }
                            )
                            for a in u.alternatives
                        ],
                    }
                )
            )
    return RGraph(
        entities=entities, occurrences=occurrences, corrections=corrections, uncertainties=uncertainties
    )


def _resolve_batch(
    ctx: RunContext,
    recording: RecordingInput,
    claims: list[Claim],
    associations: list[Association],
    label: str,
    sample: int = 0,
):
    from dataclasses import replace

    from andaaz.structured_items import complete_items

    ids = {c.id for c in claims}
    assoc = [a for a in associations if set(a.claim_ids) & ids]
    request = build_request(recording, ClaimSet(claims=claims), assoc)
    if sample:
        request = replace(
            request,
            user_text=request.user_text + f"\n\n(Independent reading {sample + 1}.)",
            temperature=SAMPLE_TEMPERATURE,
        )
        label = f"{label} reading {sample + 1}"
    diags: list[Diagnostic] = []
    try:
        res = complete_items(ctx.model, request, RGraph)
    except ModelError as exc:
        diags.append(
            Diagnostic(
                code="resolution.failed",
                severity=Severity.error,
                message=f"resolution {label} failed: {str(exc)[:200]}",
                ids=sorted(ids),
                stage=Stage.resolution,
            )
        )
        return RGraph(), diags, None
    for x in res.dropped:
        diags.append(
            Diagnostic(
                code="resolution.item_dropped",
                severity=Severity.warning,
                message=f"{label} {x.path}: {x.error[:160]}",
                stage=Stage.resolution,
            )
        )
    if res.repaired:
        diags.append(
            Diagnostic(
                code="resolution.items_repaired",
                severity=Severity.info,
                message=f"{label}: {res.repaired} item(s) repaired",
                stage=Stage.resolution,
            )
        )
    if res.truncated:
        diags.append(
            Diagnostic(
                code="resolution.truncated",
                severity=Severity.warning,
                message=f"{label}: output was cut off; complete items kept",
                stage=Stage.resolution,
            )
        )
    return res.value, diags, res.model_id


SAMPLE_TEMPERATURE = 0.3


def resolution_samples() -> int:
    """Independent readings per batch (``ANDAAZ_RESOLUTION_SAMPLES``, default 2; 1 turns voting off)."""
    try:
        return max(1, min(3, int(os.environ.get("ANDAAZ_RESOLUTION_SAMPLES", "2"))))
    except ValueError:
        return 2


def _cited(g: RGraph, ids: set[str]) -> set[str]:
    return {cid for o in g.occurrences for cid in o.claim_ids if cid in ids}


def choose_reading(readings: list[RGraph], ids: set[str]) -> tuple[RGraph, int, int]:
    """The reading to build from: occurrences that readings agree on (same cited claims) are stable;
    where they disagree, the reading that places more of the batch's real claims wins, then the one
    agreeing most with the others, then the one with fewer occurrences no claim stands behind (a
    camera-only step comes and goes between readings; the cook's words do not), then the greedy one.
    Returns (graph, agreed, total occurrences)."""
    if len(readings) == 1:
        return readings[0], len(readings[0].occurrences), len(readings[0].occurrences)
    keys = [
        {frozenset(c for c in o.claim_ids if c in ids) for o in g.occurrences} - {frozenset()}
        for g in readings
    ]
    agree = [
        sum(1 for k in keys[i] if any(k in keys[j] for j in range(len(keys)) if j != i))
        for i in range(len(keys))
    ]
    bare = [
        sum(1 for o in g.occurrences if not (set(o.claim_ids) & ids) and not o.is_summary) for g in readings
    ]
    best = max(range(len(readings)), key=lambda i: (len(_cited(readings[i], ids)), agree[i], -bare[i], -i))
    return readings[best], agree[best], len(keys[best])


def resolve_graph(
    ctx: RunContext, recording: RecordingInput, claims: ClaimSet, associations: list[Association]
) -> Artifact[ActionGraph]:
    if ctx.model is None:
        raise ModelError("resolve_graph needs a model client (FixtureClient in offline mode)")
    prompt = load_prompt(PROMPT_NAME, PROMPT_VERSION)
    batches = batch_claims(recording, claims)
    jobs = [
        (_batch_recording(recording, batches, n) if len(batches) > 1 else recording, b, f"batch {n}")
        for n, b in enumerate(batches)
    ]
    parallel = getattr(ctx.model, "parallel_safe", True)
    n_samples = resolution_samples() if parallel else 1
    runs = [(j, k) for j in jobs for k in range(n_samples)]
    workers = min(MAX_PARALLEL, max(1, len(runs))) if parallel else 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        raw = list(
            pool.map(lambda r: _resolve_batch(ctx, r[0][0], r[0][1], associations, r[0][2], r[1]), runs)
        )
    diags: list[Diagnostic] = []
    results = []
    for n, (_, b, label) in enumerate(jobs):
        mine = raw[n * n_samples : (n + 1) * n_samples]
        ok = [
            r for k, r in enumerate(mine) if k == 0 or r[2] is not None
        ]  # a missing extra reading is skipped
        usable = [r for r in ok if r[2] is not None] or ok[:1]
        diags += [d for d in usable[0][1]]
        ids = {c.id for c in b}
        graph, agreed, total = choose_reading([r[0] for r in usable], ids)
        if len(usable) > 1:
            diags.append(
                Diagnostic(
                    code="resolution.consensus",
                    severity=Severity.info,
                    message=f"{label}: {len(usable)} readings, {agreed}/{total} occurrences agreed",
                    stage=Stage.resolution,
                )
            )
        results.append((graph, [], next((r[2] for r in usable if r[2]), None)))
    model_id = next((m for _, _, m in results if m), None)
    proposal = (
        merge_proposals([g for g, _, _ in results])
        if len(results) > 1
        else (results[0][0] if results else RGraph())
    )
    proposal = cover_unplaced_claims(proposal, claims, diags)
    if not proposal.occurrences and any(_is_occurrence_claim(c) for c in claims.claims):
        diags.append(
            Diagnostic(
                code="resolution.fallback_graph",
                severity=Severity.warning,
                message="model proposed no occurrences; built one per action claim in code",
                stage=Stage.resolution,
            )
        )
        proposal = fallback_proposal(claims)
    graph, d = build_graph(recording, claims, associations, proposal)
    env = ctx.envelope(Stage.resolution, model_id=model_id, prompt_version=prompt.id)
    return Artifact[ActionGraph](envelope=env, payload=graph, diagnostics=diags + d)

"""Field-level verification of candidate associations (plan sections 22, 29 and 30).

Each candidate is judged field by field (transfer, ingredient identity, occurrence, amount,
target state, pointing referent) against conflicts and unknowns. A contradiction rejects a link;
an unknown never does. Every query also keeps a missing-event / no-supported-clip alternative, and
a lone surviving candidate gains nothing from being alone: support must come from its own fields.
Justifications record evidence IDs and assumptions; evidence copied from the same utterance
(subtitle, translation, speech-assisted visual label) shares a root and is not an independent
witness.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from andaaz.alignment.index import ClaimRecord, RecordingIndex, VisualRecord
from andaaz.alignment.retrieval import Query, RetrievalConfig, RetrievalResult, build_queries, retrieve
from andaaz.schemas import (
    AlternativeExplanation,
    Association,
    Assumption,
    CandidateAssociation,
    Claim,
    ContextSnapshot,
    Coverage,
    Diagnostic,
    FieldDecision,
    InteractionRole,
    Justification,
    LinkStatus,
    Modality,
    PendingIntention,
    QApprox,
    QExact,
    QHouseholdCount,
    QQualitative,
    RecordingInput,
    Severity,
    SupportFact,
    UncertaintyRecord,
    VisualRequest,
)

S, NR, UN, RJ = LinkStatus.supported, LinkStatus.needs_review, LinkStatus.unresolved, LinkStatus.rejected
NO_CLIP = "no_supported_individual_clip"
NO_CLIP_REASON = (
    "no supported individual clip: the event may be off-camera, missed by sampling, in "
    "another preparation or never performed"
)
METHOD = "field_rules.v1"


@dataclass
class VerifyConfig:
    current_action_gap_ms: int = 2_500
    gesture_align_ms: int = 4_000
    gesture_margin_ms: int = 1_500


@dataclass
class FieldEval:
    field: str
    status: LinkStatus
    value: Any = None
    origin: str = "none"
    support: list[SupportFact] = field(default_factory=list)
    conflicts: list[SupportFact] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    assumption_ids: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    issue: str | None = None
    method: str = METHOD
    core: bool = True


@dataclass
class CandidateEval:
    cand: CandidateAssociation
    query: Query
    record: ClaimRecord | None
    fields: dict[str, FieldEval]
    status: LinkStatus = UN
    issues: list[str] = field(default_factory=list)
    strong_identity: bool = False
    ingredient: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def obs_ids(self) -> list[str]:
        return self.cand.observation_ids


@dataclass
class Verification:
    associations: list[Association]
    field_decisions: list[FieldDecision]
    coverage: list[Coverage]
    justifications: list[Justification]
    assumptions: list[Assumption]
    uncertainties: list[UncertaintyRecord]
    intentions: list[PendingIntention]
    review_requests: list[VisualRequest]
    diagnostics: list[Diagnostic]
    evals: list[CandidateEval]
    retrieval: RetrievalResult
    context_snapshot_id: str | None = None

    def supported_link(self, claim_id: str, question: str | None = None) -> list[str] | None:
        """Observation IDs of the claim's single supported specific link, else ``None``."""
        for fd in self.field_decisions:
            if (
                (
                    fd.subject_id == claim_id
                    and fd.field.startswith("demonstration")
                    and (question is None or fd.field == f"demonstration:{question}")
                )
                and fd.status == S
                and fd.value
            ):
                return list(fd.value)
        return None

    def decision(self, subject_id: str, field_name: str) -> FieldDecision | None:
        return next(
            (f for f in self.field_decisions if f.subject_id == subject_id and f.field == field_name), None
        )


def _fact(source_id: str, text: str) -> SupportFact:
    return SupportFact(source_id=source_id, fact=text)


# ---------------------------------------------------------------------------
# Field checks
# ---------------------------------------------------------------------------


def _transfer_field(v: VisualRecord, rec: ClaimRecord | None) -> FieldEval:
    fam = rec.family if rec else "transfer"
    o = v.obs
    if v.is_replay:
        return FieldEval(
            "transfer",
            RJ,
            "replay_not_new_execution",
            conflicts=[
                _fact(
                    o.id,
                    f"editorial role {o.editorial_role}: can illustrate, cannot establish a new execution",
                )
            ],
            evidence_ids=[o.id],
        )
    if v.family is None:
        return FieldEval(
            "transfer",
            NR,
            None,
            missing=["action not identified"],
            issue="action_unclear",
            evidence_ids=[o.id],
        )
    if rec is not None and fam is None:
        return FieldEval(
            "transfer",
            NR,
            v.family,
            evidence_ids=[o.id],
            issue="action_unclear",
            missing=["the claim names no recognisable action"],
        )
    if fam and v.family != fam:
        return FieldEval(
            "transfer",
            RJ,
            v.family,
            evidence_ids=[o.id],
            conflicts=[_fact(o.id, f"observed action is {v.family}, claim describes {fam}")],
        )
    if fam != "transfer":
        if o.visibility.value in {"occluded", "unavailable"}:
            return FieldEval(
                "action",
                NR,
                None,
                missing=["action not visible"],
                issue="brief_transfer",
                evidence_ids=[o.id],
            )
        return FieldEval(
            "action", S, v.family, "observed", [_fact(o.id, f"{v.family} visible")], evidence_ids=[o.id]
        )
    if o.count == 0:
        return FieldEval(
            "transfer",
            RJ,
            "no_release",
            evidence_ids=[o.id],
            conflicts=[_fact(o.id, "approach without a completed release")],
        )
    if o.count is None and (
        o.possible_count or o.visibility.value in {"occluded", "unavailable", "unknown"} or not o.support
    ):
        return FieldEval(
            "transfer",
            NR,
            None,
            evidence_ids=[o.id],
            issue="brief_transfer",
            missing=["release and arrival not confirmed"],
            support=[_fact(o.id, "possible transfer")],
        )
    loads = o.count if o.count is not None else 1
    return FieldEval(
        "transfer",
        S,
        "observed",
        "observed",
        evidence_ids=[o.id],
        support=[_fact(o.id, f"{loads} completed load(s) into {v.target or 'unseen destination'}")],
    )


def _closer_transfer(idx: RecordingIndex, rec: ClaimRecord, v: VisualRecord) -> ClaimRecord | None:
    """Prefer nearby explicit narration over a lookalike from a more distant step."""

    def gap(c: ClaimRecord) -> int:
        assert c.interval
        return max(0, v.obs.start_ms - c.interval[1], c.interval[0] - v.obs.end_ms)

    if not rec.interval:
        return None
    nearby = (
        c
        for c in idx.claim_records.values()
        if c.interval
        and c.family == "transfer"
        and c.executable
        and c.claim.modality in {Modality.reported_completed, Modality.observed}
        and any(a.role in {"ingredient", "mixture"} and not a.referring for a in c.claim.arguments)
        and gap(c) < gap(rec)
        and gap(c) <= 5000
    )
    return min(nearby, key=gap, default=None)


def _ingredient_field(idx: RecordingIndex, v: VisualRecord, rec: ClaimRecord) -> tuple[FieldEval, bool]:
    """Return the identity field and whether an independent identity route exists."""
    ing = rec.ingredients[0]
    o = v.obs
    support: list[SupportFact] = []
    conflicts: list[SupportFact] = []
    ev: list[str] = [o.id]
    strong_origin: str | None = None
    claim_roots = rec.roots

    # 1. independent visual label (speech-assisted labels are recorded but never count)
    if ing in v.visual_labels and not (v.roots & claim_roots):
        if len(v.visual_labels) == 1:
            strong_origin = "observed"
            support.append(_fact(o.id, f"visual identification names {ing}"))
        else:
            support.append(_fact(o.id, f"{ing} among visual candidates {sorted(v.visual_labels)}"))
    elif v.visual_labels and len(v.visual_labels) == 1 and ing not in v.visual_labels:
        other = next(iter(v.visual_labels))
        mixture = v.source and ing in idx.mixtures.get(v.source, [])
        if not mixture:
            conflicts.append(_fact(o.id, f"visually identified as {other}"))
    if ing in v.speech_labels:
        support.append(
            _fact(o.id, f"speech-assisted label {ing} (shares the narration's origin; not independent)")
        )
    # 2. tracked source bound to an ingredient
    for b_ing, b in idx.binding_for(v.source):
        roots = set().union(*(idx.roots(e) for e in b.evidence_ids))
        if b_ing == ing:
            if roots & claim_roots:
                support.append(
                    _fact(
                        b.evidence_ids[0],
                        f"source {v.source} bound to {ing} by the same utterance (not independent)",
                    )
                )
            else:
                strong_origin = strong_origin or "derived"
                ev += list(b.evidence_ids)
                support.append(_fact(b.evidence_ids[0], f"source {v.source} holds {ing}"))
        elif ing not in idx.mixtures.get(v.source or "", []):
            conflicts.append(_fact(b.evidence_ids[0], f"source {v.source} holds {b_ing}"))
    # 3. printed text in view (package marking); subtitles copied from speech are not witnesses
    for d in idx.timeline.displayed.values():
        if d.start_ms < o.end_ms and d.end_ms > o.start_ms and d.normalized_ingredient:
            from andaaz.alignment.lexicon import normalize_ingredient

            if normalize_ingredient(d.normalized_ingredient) == ing:
                if idx.roots(d.id) & claim_roots:
                    support.append(_fact(d.id, "on-screen text repeats the narration (shared origin)"))
                elif d.text_kind in {"package_marking", "ingredient_declaration"}:
                    strong_origin = strong_origin or "printed"
                    ev.append(d.id)
                    support.append(_fact(d.id, f"printed text names {ing}"))
    # 4. appearance
    m = idx.appearance(ing, o.id)
    if m == "conflict":
        conflicts.append(_fact(o.id, f"appearance '{o.material_description}' is incompatible with {ing}"))
    elif m in {"compatible", "weak"}:
        support.append(_fact(o.id, f"appearance '{o.material_description}' {m} with {ing}"))
    # 5. continuity from source to destination
    continuity = (
        v.source_visible
        if v.family == "transfer"
        else (bool(v.target) and o.visibility.value not in {"occluded", "unavailable"})
    )

    mixture_src = (
        v.family == "transfer"
        and v.source
        and any(
            x != o.id and idx.visual[x].family == "transfer" and idx.visual[x].obs.end_ms <= o.start_ms
            for x in idx.by_destination.get(v.source, ())
        )
    )
    if mixture_src and not conflicts and not strong_origin:
        support.append(_fact(o.id, f"{v.source} already holds a mixture prepared earlier"))
        return FieldEval(
            "ingredient",
            NR,
            None,
            support=support,
            evidence_ids=ev,
            issue="mixture_movement",
            missing=["moves an existing mixture; the individual addition is not shown"],
        ), False
    if conflicts and not strong_origin:
        return FieldEval("ingredient", RJ, None, support=support, conflicts=conflicts, evidence_ids=ev), False
    if conflicts and strong_origin:
        return FieldEval(
            "ingredient",
            NR,
            ing,
            strong_origin,
            support,
            conflicts,
            ev,
            issue="identity_conflict",
            missing=["conflicting identity evidence"],
        ), True
    if strong_origin:
        return FieldEval("ingredient", S, ing, strong_origin, support, conflicts, ev), True
    if m == "compatible" and continuity:
        support.append(_fact(o.id, "source visible continuously to the destination"))
        if rec.family == "transfer":
            nearby = _closer_transfer(idx, rec, v)
            competing = nearby is not None and ing not in nearby.ingredients
            planned = rec.claim.modality in {Modality.announced, Modality.intended}
            if competing or (planned and not nearby):
                # The pour is visible. Neither its colour nor continuity identifies its contents.
                reason = "planned ingredient has no independent identification"
                if nearby and competing:
                    reason = f"closer transfer {nearby.id} names a different material"
                    ev.extend(s.evidence_id for s in nearby.claim.sources)
                return FieldEval(
                    "ingredient", UN, support=support, evidence_ids=ev, missing=[reason], core=False
                ), False
        return FieldEval(
            "ingredient",
            S,
            ing,
            "spoken",
            support,
            conflicts,
            ev,
            method=f"{METHOD}:speech_with_compatible_visual_context",
        ), False
    if m == "compatible":
        return FieldEval(
            "ingredient",
            NR,
            None,
            support=support,
            evidence_ids=ev,
            issue="source_continuity",
            missing=[
                "source not traced continuously; colour, phase and uniqueness cannot establish identity"
            ],
        ), False
    if m == "weak":
        return FieldEval(
            "ingredient",
            NR,
            None,
            support=support,
            evidence_ids=ev,
            issue="appearance_weak",
            missing=["only the physical form agrees"],
        ), False
    return FieldEval(
        "ingredient",
        NR,
        None,
        support=support,
        evidence_ids=ev,
        issue="appearance_hidden",
        missing=["material not visible or not described"],
    ), False


def _occurrence_field(
    idx: RecordingIndex, v: VisualRecord, rec: ClaimRecord, cfg: VerifyConfig, stage_updates: dict[str, str]
) -> FieldEval:
    o = v.obs
    c = rec.claim
    pos: list[SupportFact] = []
    neg: list[SupportFact] = []
    missing: list[str] = []
    assumptions: list[str] = []
    ev = [o.id]
    issue = None
    # destination / vessel
    if rec.destination:
        hard = rec.destination_assumption is None or any(
            h.status == "supported" for h in idx.hypotheses.get((c.id, "vessel"), [])
        )
        if rec.destination_assumption:
            assumptions.append(rec.destination_assumption)
        if v.target is None:
            missing.append("destination not visible")
        elif v.target == rec.destination:
            pos.append(_fact(o.id, f"enters {v.target}, the claim's vessel"))
        elif hard:
            neg.append(_fact(o.id, f"enters {v.target}, not {rec.destination}"))
        else:
            missing.append(f"vessel assumption {rec.destination_assumption} unverified")
    # stage, verified against landmarks and neighbours (never a bare label)
    stage, state, cues = idx.grounded_stage(o.id, rec)
    for cue in cues:
        if cue.kind == "label" and cue.assumption_id:
            assumptions.append(cue.assumption_id)
            if state == "grounded":
                stage_updates[cue.assumption_id] = "supported" if cue.value == stage else "challenged"
            elif state == "disputed":
                stage_updates.setdefault(cue.assumption_id, "challenged")
    basis = sorted({b for cue in cues if cue.kind != "label" for b in cue.basis if b in idx.visual})
    if rec.stage:
        if state == "grounded":
            ev += basis
            if stage == rec.stage.value:
                pos.append(
                    _fact(
                        basis[0] if basis else o.id,
                        f"stage {stage} grounded by "
                        f"{', '.join(sorted({cu.kind for cu in cues if cu.value == stage}))}",
                    )
                )
            else:
                neg.append(
                    _fact(
                        basis[0] if basis else o.id,
                        f"grounded stage {stage} differs from claim stage {rec.stage.value}",
                    )
                )
        elif state == "disputed":
            missing.append("stage cues disagree")
            issue = "stage_disputed"
        else:
            missing.append("stage label not independently grounded")
            issue = issue or "stage_unverified"
    else:
        for cue in cues:
            if cue.kind == "neighbour":
                pos.append(_fact(cue.basis[0], f"adjacent to co-mentioned {cue.basis[1]}"))
                ev.append(cue.basis[0])
    # timing in the interaction context
    f = idx.timeline.features(c, o)
    if f is not None:
        retro = c.scope.temporal == "earlier"  # explicit "pehle hi"; edited narration lags freely
        future = (
            InteractionRole.future_intention in c.interactions
            or c.modality in {Modality.announced, Modality.intended}
        ) and InteractionRole.edited_narration not in c.interactions
        reported = c.modality in {Modality.reported_completed, Modality.observed}
        if retro and o.start_ms > f.speech_end_ms + f.uncertainty_ms:
            neg.append(_fact(o.id, "starts after a report of an earlier action"))
        if future and o.end_ms < f.speech_start_ms - f.uncertainty_ms:
            neg.append(_fact(o.id, "ends before an announced future action"))
        concurrent = {
            InteractionRole.current_action,
            InteractionRole.immediate_gesture,
            InteractionRole.demonstrated_amount,
        }
        if (
            concurrent & set(c.interactions) or c.modality == Modality.observed
        ) and f.gap_ms <= cfg.current_action_gap_ms:
            pos.append(_fact(o.id, f"speech accompanies the action (gap {f.gap_ms} ms)"))
        elif f.gap_ms <= cfg.current_action_gap_ms and (
            (future and o.start_ms >= f.speech_start_ms - f.uncertainty_ms)
            or (reported and o.start_ms <= f.speech_end_ms + f.uncertainty_ms)
        ):
            pos.append(
                _fact(
                    o.id,
                    f"adjoins the {'announcement' if future else 'report'} in the "
                    f"direction its tense implies (gap {f.gap_ms} ms)",
                )
            )
        if future and o.start_ms >= f.speech_start_ms - f.uncertainty_ms:
            between = [
                x
                for x in idx.by_family.get(v.family or "", ())
                if x != o.id
                and f.speech_start_ms <= idx.visual[x].obs.start_ms < o.start_ms
                and (v.target is None or idx.visual[x].target == v.target)
            ]
            if not between:
                pos.append(_fact(o.id, "first compatible action after the announcement"))
        hint = c.scope.event_time_hint_ms
        if hint is not None and o.start_ms - f.uncertainty_ms <= hint < o.end_ms + f.uncertainty_ms:
            pos.append(_fact(o.id, "matches the claim's event-time hint"))
    if neg:
        return FieldEval(
            "occurrence",
            RJ,
            None,
            support=pos,
            conflicts=neg,
            evidence_ids=ev,
            assumption_ids=assumptions,
            missing=missing,
        )
    if pos:
        return FieldEval("occurrence", S, o.id, "derived", pos, [], ev, assumptions, missing)
    return FieldEval(
        "occurrence",
        NR,
        None,
        evidence_ids=ev,
        assumption_ids=assumptions,
        missing=missing or ["no batch, vessel, stage or timing cue links this event"],
        issue=issue or "occurrence_ungrounded",
    )


def _amount_fields(idx: RecordingIndex, v: VisualRecord, rec: ClaimRecord) -> list[FieldEval]:
    q = rec.claim.quantity
    o = v.obs
    out: list[FieldEval] = []
    if q is None:
        return out
    if isinstance(q, QHouseholdCount):
        if o.count is None:
            out.append(
                FieldEval(
                    "amount",
                    UN,
                    None,
                    missing=["count not visible"],
                    core=False,
                    support=[_fact(rec.id, f"spoken {q.value} {q.unit}")],
                )
            )
        elif o.count == q.value and (not o.count_unit or o.count_unit[:4] == q.unit[:4]):
            out.append(
                FieldEval(
                    "amount",
                    S,
                    f"{q.value} {q.unit}",
                    "derived",
                    core=False,
                    support=[
                        _fact(rec.id, f"spoken {q.value} {q.unit}"),
                        _fact(o.id, f"{o.count} visible {o.count_unit or 'load(s)'}"),
                    ],
                    evidence_ids=[o.id],
                )
            )
        else:
            out.append(
                FieldEval(
                    "amount",
                    NR,
                    None,
                    core=False,
                    issue="amount_conflict",
                    conflicts=[_fact(o.id, f"{o.count} visible loads vs spoken {q.value}")],
                    evidence_ids=[o.id],
                    missing=["count disagreement"],
                )
            )
    elif isinstance(q, QQualitative):
        out.append(
            FieldEval("amount", S, q.phrase, "spoken", [_fact(rec.id, f"spoken '{q.phrase}'")], core=False)
        )
    elif isinstance(q, QExact | QApprox):
        out.append(
            FieldEval(
                "amount",
                S,
                f"{q.value} {q.unit}",
                "spoken",
                [_fact(rec.id, "spoken amount; not a physical measurement")],
                core=False,
            )
        )
    if o.count is not None:
        out.append(
            FieldEval(
                "visible_loads",
                S,
                o.count,
                "observed",
                [_fact(o.id, "counted loads")],
                evidence_ids=[o.id],
                core=False,
            )
        )
    cap = None
    for oid in idx.by_tool.get(v.tool or "", ()):
        meas = idx.visual[oid].obs.measurement
        if meas and meas.capacity_ml is not None and meas.calibration_refs:
            cap = (oid, meas)
    if cap:
        out.append(
            FieldEval(
                "utensil_capacity",
                S,
                f"{cap[1].capacity_ml} ml",
                "observed",
                [_fact(cap[0], "calibrated capacity")],
                evidence_ids=[cap[0]],
                core=False,
            )
        )
    else:
        out.append(FieldEval("utensil_capacity", UN, None, missing=["no calibration evidence"], core=False))
    out.append(FieldEval("mass_g", UN, None, missing=["no measurement"], core=False))
    return out


# ---------------------------------------------------------------------------
# Per-question evaluation
# ---------------------------------------------------------------------------


def _combine(fields: dict[str, FieldEval]) -> tuple[LinkStatus, list[str]]:
    core = [f for f in fields.values() if f.core]
    issues = [f.issue for f in fields.values() if f.issue and f.status in {NR, UN}]
    if any(f.status == RJ for f in core):
        return RJ, issues
    if all(f.status == S for f in core):
        if any(f.issue == "amount_conflict" for f in fields.values()):
            return NR, issues
        return S, []
    if any(f.status == NR for f in core):
        return NR, issues
    return UN, issues


TIMING_CUES = ("adjoins", "first compatible", "accompanies", "event-time")


def _eval_occurrence(idx, cand, q, rec, cfg, stage_updates) -> CandidateEval:
    v = idx.visual[cand.observation_ids[0]]
    fields: dict[str, FieldEval] = {}
    t = _transfer_field(v, rec)
    fields[t.field] = t
    strong = False
    if rec and rec.ingredients:
        fe, strong = _ingredient_field(idx, v, rec)
        fields["ingredient"] = fe
    if rec:
        occ = _occurrence_field(idx, v, rec, cfg, stage_updates)
        timing_only = all(any(k in f.fact for k in TIMING_CUES) for f in occ.support)
        if (
            not rec.ingredients
            and rec.family == "transfer"
            and occ.status == S
            and (len(occ.support) < 2 or timing_only)
        ):
            # nothing to check identity against: timing alone cannot pick the event
            occ = FieldEval(
                "occurrence",
                NR,
                None,
                support=occ.support,
                evidence_ids=occ.evidence_ids,
                assumption_ids=occ.assumption_ids,
                issue="occurrence_ungrounded",
                missing=["claim names no material; a single cue cannot identify the event"],
            )
        fields["occurrence"] = occ
        for a in _amount_fields(idx, v, rec):
            fields[a.field] = a
    else:  # visual-only: evaluate the physical change by itself
        fields["ingredient"] = FieldEval(
            "ingredient",
            UN,
            v.description,
            "observed" if v.description else "none",
            missing=["no claim names this material"],
            core=False,
        )
    status, issues = _combine(fields)
    if v.is_replay:
        status = UN
    return CandidateEval(
        cand, q, rec, fields, status, issues, strong, rec.ingredients[0] if rec and rec.ingredients else None
    )


def _eval_pointing(idx, cand, q, rec, cfg) -> CandidateEval:
    v = idx.visual[cand.observation_ids[0]]
    o = v.obs
    fields: dict[str, FieldEval] = {}
    fields["referent"] = (
        FieldEval(
            "referent", S, v.target, "observed", [_fact(o.id, f"gesture at {v.target}")], evidence_ids=[o.id]
        )
        if v.target
        else FieldEval("referent", NR, None, missing=["gesture target not visible"], issue="referent_hidden")
    )
    if rec.ingredients:
        fe, strong = _ingredient_field(idx, v, rec)
        if fe.status == S and fe.origin == "spoken":
            fe.method = f"{METHOD}:named_while_pointing"
        if fe.issue == "source_continuity":  # a pointed bowl has no transfer; appearance is the cue
            fe.status, fe.value, fe.origin, fe.issue = S, rec.ingredients[0], "spoken", None
        fields["ingredient"] = fe
    f = idx.timeline.features(rec.claim, o)
    aligned = f is not None and (f.overlap_ms > 0 or f.gap_ms <= cfg.gesture_align_ms)
    fields["timing"] = (
        FieldEval(
            "timing",
            S,
            f.signed_start_diff_ms if f else None,
            "observed",
            [_fact(o.id, f"gesture overlaps or adjoins the naming (gap {f.gap_ms if f else '?'} ms)")],
        )
        if aligned
        else FieldEval("timing", NR, None, missing=["gesture not near the naming"], issue="gesture_far")
    )
    status, issues = _combine(fields)
    return CandidateEval(
        cand, q, rec, fields, status, issues, False, rec.ingredients[0] if rec.ingredients else None
    )


def _eval_group(idx, cand, q, rec) -> CandidateEval:
    members = [idx.visual[o] for o in cand.observation_ids]
    fields: dict[str, FieldEval] = {}
    fields["transfer"] = FieldEval(
        "transfer",
        S,
        len(members),
        "observed",
        [_fact(m.id, "transfer in group") for m in members],
        evidence_ids=[m.id for m in members],
    )
    pos, neg, missing = [], [], []
    dest = members[0].target
    if rec.destination:
        (pos if dest == rec.destination else neg).append(
            _fact(
                members[0].id,
                f"group enters {dest}" + ("" if dest == rec.destination else f", not {rec.destination}"),
            )
        )
    if rec.ingredients:
        stray = [m.id for m in members if all(idx.appearance(i, m.id) == "conflict" for i in rec.ingredients)]
        if stray:
            neg.append(_fact(stray[0], f"{len(stray)} member(s) contradict every listed ingredient"))
    f = idx.timeline.features(rec.claim, members[0].obs)
    if not pos and f is not None and f.gap_ms <= 15_000:
        pos.append(_fact(members[0].id, "group adjoins the summary"))
    if not pos and not neg:
        missing.append("no vessel or timing cue")
    fields["group_membership"] = (
        FieldEval("group_membership", RJ, None, conflicts=neg, support=pos)
        if neg
        else FieldEval(
            "group_membership", S, cand.observation_ids, "derived", pos, evidence_ids=[m.id for m in members]
        )
        if pos
        else FieldEval("group_membership", NR, None, missing=missing, issue="occurrence_ungrounded")
    )
    fields["individual_assignment"] = FieldEval(
        "individual_assignment",
        UN,
        None,
        core=False,
        missing=["ingredients are not allocated to individual transfers by list position"],
    )
    status, issues = _combine(fields)
    return CandidateEval(cand, q, rec, fields, status, issues)


def _eval_state(idx, cand, q, rec) -> CandidateEval:
    v = idx.visual[cand.observation_ids[0]]
    o = v.obs
    fields: dict[str, FieldEval] = {}
    cue = rec.claim.cue
    if cue:
        fields["target_state"] = FieldEval(
            "target_state",
            S,
            cue.phrase,
            "spoken",
            [_fact(rec.id, f"{cue.status} {cue.channel} cue")],
            core=False,
        )
    same_vessel = rec.destination is None or v.target == rec.destination
    if o.state_description and same_vessel and o.visibility.value not in {"occluded", "unavailable"}:
        fields["observed_state"] = FieldEval(
            "observed_state",
            S,
            o.state_description,
            "observed",
            [_fact(o.id, o.state_description)],
            evidence_ids=[o.id],
        )
    elif not same_vessel:
        fields["observed_state"] = FieldEval(
            "observed_state", RJ, None, conflicts=[_fact(o.id, f"different vessel {v.target}")]
        )
    else:
        fields["observed_state"] = FieldEval(
            "observed_state", NR, None, missing=["state not visible"], issue="state_unclear"
        )
    fields["achieved"] = FieldEval(
        "achieved", UN, None, core=False, missing=["comparable before/after views and an attributed report"]
    )
    status, issues = _combine(fields)
    return CandidateEval(cand, q, rec, fields, status, issues)


# ---------------------------------------------------------------------------
# Query-level reconciliation
# ---------------------------------------------------------------------------


def _same_event(idx: RecordingIndex, a: CandidateEval, b: CandidateEval) -> bool:
    va, vb = idx.visual[a.obs_ids[0]], idx.visual[b.obs_ids[0]]
    overlap = min(va.obs.end_ms, vb.obs.end_ms) - max(va.obs.start_ms, vb.obs.start_ms)
    return (
        overlap > 0
        and va.target == vb.target
        and ("alternate_view" in {va.obs.editorial_role, vb.obs.editorial_role} or bool(va.roots & vb.roots))
    )


def _resolve_query(idx: RecordingIndex, evals: list[CandidateEval], cfg: VerifyConfig) -> None:
    supported = [e for e in evals if e.status == S]
    if len(supported) < 2:
        return
    q = supported[0].query
    if q.question == "pointing":

        def key(e: CandidateEval) -> int:
            c = e.cand
            return -(c.overlap_ms or 0) if (c.overlap_ms or 0) > 0 else (c.gap_ms or 0)

        ranked = sorted(supported, key=key)
        best, second = ranked[0], ranked[1]

        def dist(e):
            return 0 if (e.cand.overlap_ms or 0) > 0 else (e.cand.gap_ms or 0)

        clear = (
            (best.cand.overlap_ms or 0) > 0
            and (second.cand.overlap_ms or 0) == 0
            or dist(second) - dist(best) >= cfg.gesture_margin_ms
        )
        for e in ranked[(1 if clear else 0) :]:
            e.status = NR
            e.issues.append("competing_candidates")
        if clear:
            best.notes.append("timing separates tied pointing candidates")
        return
    # same physical event seen twice is not competition
    distinct: list[CandidateEval] = []
    for e in supported:
        if not any(_same_event(idx, e, d) for d in distinct):
            distinct.append(e)
    if len(distinct) < 2:
        return
    for e in supported:
        e.status = NR
        e.issues.append("competing_candidates")


def _contested_reuse(evals: list[CandidateEval]) -> None:
    """Two individual claims naming different ingredients cannot both own one transfer."""
    by_obs: dict[str, list[CandidateEval]] = defaultdict(list)
    for e in evals:
        if e.query.question == "occurrence" and e.status == S and e.ingredient and len(e.obs_ids) == 1:
            by_obs[e.obs_ids[0]].append(e)
    for oid, items in by_obs.items():
        ings = {e.ingredient for e in items}
        if len(ings) < 2:
            continue
        strong = [e for e in items if e.strong_identity]
        winners = {e.ingredient for e in strong}
        for e in items:
            if len(winners) == 1 and e.ingredient not in winners:
                e.status = RJ
                e.fields["ingredient"].status = RJ
                e.fields["ingredient"].conflicts.append(
                    _fact(oid, f"independently identified as {next(iter(winners))}")
                )
            elif len(winners) != 1:
                e.status = NR
                e.issues.append("contested_reuse")


# ---------------------------------------------------------------------------
# Output assembly
# ---------------------------------------------------------------------------


def _coverage(idx: RecordingIndex, assoc_id: str, fe: FieldEval, obs_ids: list[str]) -> Coverage:
    vis: dict[str, str] = {}
    phases = []
    intervals, frames, gaps = [], [], []
    for oid in obs_ids:
        v = idx.visual[oid]
        o = v.obs
        intervals.append((o.start_ms, o.end_ms))
        frames += [f.frame_id for f in o.support]
        gaps += [g.id for g in idx.timeline.gaps_overlapping(o.start_ms, o.end_ms)]
        if v.source_visible:
            phases.append("source")
        if v.target:
            phases.append("destination")
        if o.count or o.support:
            phases.append("interaction")
        vis["source"] = (
            "visible" if v.source_visible else ("occluded" if v.source_visible is False else "n/a")
        )
        vis["destination"] = "visible" if v.target else "unknown"
        vis["overall"] = o.visibility.value
    return Coverage(
        subject_id=assoc_id,
        field=fe.field,
        inspected_intervals=intervals,
        frames_supplied=frames,
        phases_seen=sorted(set(phases)),
        gap_ids=sorted(set(gaps)),
        visibility=vis,
    )


def _assoc_id(cand: CandidateAssociation) -> str:
    return f"A/{cand.id}"


def assemble(
    idx: RecordingIndex,
    retrieval: RetrievalResult,
    evals: list[CandidateEval],
    stage_updates: dict[str, str],
    requests: list[VisualRequest] | None = None,
    stop_reasons: dict[str, str] | None = None,
) -> Verification:
    requests = requests or []
    stop_reasons = stop_reasons or {}
    req_by_query: dict[str, list[str]] = defaultdict(list)
    for r in requests:
        for qid in _request_query_ids(r):
            req_by_query[qid].append(r.request_id)
    by_query: dict[str, list[CandidateEval]] = defaultdict(list)
    for e in evals:
        by_query[e.query.id].append(e)
    assocs, fds, covs, justs, uncs = [], [], [], [], []
    for qid, items in by_query.items():
        q = items[0].query
        live = [e for e in items if e.status in {S, NR}]
        for e in items:
            aid = _assoc_id(e.cand)
            alts = [
                AlternativeExplanation(observation_ids=o.obs_ids, reason=f"competing candidate ({o.status})")
                for o in live
                if o is not e
            ]
            alts.append(AlternativeExplanation(observation_ids=[], reason=NO_CLIP_REASON))
            status = e.status
            stop = stop_reasons.get(qid)
            if status == NR and stop:
                status = UN
            support, conflicts, unresolved, fields_out = [], [], [], {}
            for fe in e.fields.values():
                support += fe.support
                conflicts += fe.conflicts
                fstatus = UN if (fe.status == NR and stop) else fe.status
                if fstatus in {NR, UN}:
                    unresolved.append(fe.field)
                fields_out[fe.field] = (
                    fe.value if isinstance(fe.value, str | int) and fstatus == S else str(fstatus)
                )
                jids = []
                if fe.evidence_ids or fe.assumption_ids:
                    jid = f"J/{aid}/{fe.field}"
                    contra = sorted({c.source_id for c in fe.conflicts})
                    justs.append(
                        Justification(
                            id=jid,
                            evidence_ids=sorted(set(fe.evidence_ids)),
                            assumption_ids=sorted(set(fe.assumption_ids)),
                            contradicting_ids=contra,
                            method=fe.method,
                        )
                    )
                    jids.append(jid)
                fds.append(
                    FieldDecision(
                        subject_id=aid,
                        field=fe.field,
                        value=fe.value if fstatus == S else None,
                        status=fstatus,
                        value_origin=fe.origin if fstatus == S else "none",
                        justification_ids=jids,
                        missing_evidence=fe.missing,
                        review_request_id=(req_by_query.get(qid) or [None])[0] if fe.status == NR else None,
                        stop_reason=stop if fe.status == NR else None,
                    )
                )
                if e.obs_ids and fe.field in {
                    "transfer",
                    "ingredient",
                    "occurrence",
                    "referent",
                    "group_membership",
                    "observed_state",
                    "action",
                }:
                    covs.append(_coverage(idx, aid, fe, e.obs_ids))
            rec = e.record
            sp = rec.interval if rec else None
            vis = (
                min(idx.visual[o].obs.start_ms for o in e.obs_ids),
                max(idx.visual[o].obs.end_ms for o in e.obs_ids),
            )
            assocs.append(
                Association(
                    association_id=aid,
                    claim_ids=e.cand.claim_ids,
                    observation_ids=e.obs_ids,
                    relation=e.cand.proposed_relation,
                    speech_interval_ms=sp,
                    visual_interval_ms=vis,
                    visual_start_minus_speech_start_ms=e.cand.visual_start_minus_speech_start_ms,
                    retrieval_reasons=e.cand.retrieval_reasons + [f"search_pass:{e.cand.search_pass}"],
                    support=support,
                    conflicts=conflicts,
                    alternatives=alts,
                    status=status,
                    fields=fields_out,
                    unresolved=sorted(set(unresolved + e.issues)),
                    context_snapshot_id=idx.context.id,
                    verification_method=METHOD,
                    review_request_ids=req_by_query.get(qid, []),
                )
            )
        # claim-level demonstration decision (always keeps the no-clip alternative)
        if q.claim_ids and q.question != "reverse":
            sup = [e for e in items if e.status == S]
            alternatives = [e.obs_ids for e in live] + [NO_CLIP]
            stop = stop_reasons.get(qid)
            if len(sup) == 1:
                st, val = S, sup[0].obs_ids
            elif live:
                st, val = (UN if stop else NR), None
            else:
                st, val = UN, None
            fds.append(
                FieldDecision(
                    subject_id=q.claim_ids[0],
                    field=f"demonstration:{q.question}",
                    value=val,
                    alternatives=alternatives,
                    status=st,
                    value_origin="observed" if val else "none",
                    justification_ids=[f"J/{_assoc_id(sup[0].cand)}/occurrence"] if val else [],
                    missing_evidence=[] if val else [NO_CLIP_REASON],
                    uncertainty_id=f"U/{qid}" if len(live) != 1 or st != S else None,
                    review_request_id=(req_by_query.get(qid) or [None])[0],
                    stop_reason=stop,
                )
            )
            if st != S and q.question == "occurrence":
                live_obs = {o for e in live for o in e.obs_ids}
                for _gid, members in retrieval.groups.items():
                    if live_obs & set(members):
                        fds.append(
                            FieldDecision(
                                subject_id=q.claim_ids[0],
                                field="group_demonstration",
                                value=list(members),
                                status=S,
                                value_origin="observed",
                                missing_evidence=["individual identity within the group is unresolved"],
                            )
                        )
                        break
            if len(live) != 1 or st != S:
                uncs.append(
                    UncertaintyRecord(
                        id=f"U/{qid}",
                        description=f"which clip demonstrates {q.claim_ids[0]} ({q.question})",
                        alternatives=[{"observation_ids": e.obs_ids, "status": str(e.status)} for e in live]
                        + [{"observation_ids": [], "reason": NO_CLIP}],
                        dependent_ids=[_assoc_id(e.cand) for e in live],
                        resolvable_by=[
                            r.questions[0] for r in requests if r.request_id in req_by_query.get(qid, [])
                        ],
                    )
                )
    assumptions = _assumptions(idx, stage_updates)
    intentions = close_intentions(idx, retrieval.intentions, assocs)
    if stage_updates:
        idx.revise_context(stage_updates, "verification")
    return Verification(
        assocs,
        fds,
        covs,
        justs,
        assumptions,
        uncs,
        intentions,
        requests,
        [],
        evals,
        retrieval,
        idx.context.id,
    )


def _request_query_ids(r: VisualRequest) -> list[str]:
    return [
        p.provider.split("review:", 1)[1] for p in r.candidate_intervals if p.provider.startswith("review:")
    ]


def _assumptions(idx: RecordingIndex, updates: dict[str, str]) -> list[Assumption]:
    out: dict[str, Assumption] = {a.id: a for a in idx.context.assumptions}
    for (sid, attr), hyps in idx.hypotheses.items():
        for h in hyps:
            out.setdefault(
                h.assumption_id,
                Assumption(
                    id=h.assumption_id,
                    proposition=f"{sid} {attr} = {h.value}",
                    origin=",".join(h.origin_ids) or "context",
                    status=h.status,
                ),
            )
    for aid, st in updates.items():
        if aid in out and out[aid].status != st:
            a = out[aid]
            ch = list(a.challenging_ids)
            out[aid] = a.model_copy(update={"status": st, "version": a.version + 1, "challenging_ids": ch})
    return sorted(out.values(), key=lambda a: a.id)


def close_intentions(
    idx: RecordingIndex, intentions: list[PendingIntention], associations: list[Association]
) -> list[PendingIntention]:
    """Close each intention as fulfilled, superseded, cancelled or unresolved; never create actions."""
    out = []
    for it in intentions:
        rec = idx.claim_records[it.claim_id]
        start = rec.interval[0] if rec.interval else 0
        sup_by = [c for c in idx.claim_records.values() if c.claim.corrects == it.claim_id]
        cancel = [
            c
            for c in idx.claim_records.values()
            if c.interval
            and c.interval[0] > start
            and c.claim.modality in {Modality.negated, Modality.prohibited}
            and set(c.ingredients) & set(rec.ingredients)
            and c.family == rec.family
        ]
        fulfil = [
            a.association_id
            for a in associations
            if it.claim_id in a.claim_ids
            and a.status == S
            and "ingredient" not in a.unresolved
            and a.visual_interval_ms
            and a.visual_interval_ms[1] > start
        ]
        if sup_by:
            upd = {
                "status": "superseded",
                "superseding_claim_ids": [c.id for c in sup_by],
                "reason": "corrected by a later claim",
            }
        elif cancel and not fulfil:
            upd = {
                "status": "cancelled",
                "superseding_claim_ids": [c.id for c in cancel],
                "reason": "later negation of the same action",
            }
        elif fulfil:
            upd = {"status": "fulfilled", "fulfilled_by": fulfil, "reason": "supported later transfer"}
        else:
            upd = {
                "status": "unresolved",
                "reason": "no supported fulfilment; the plan is kept, not executed",
            }
        out.append(it.model_copy(update=upd))
    return out


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def evaluate(
    idx: RecordingIndex,
    retrieval: RetrievalResult,
    config: VerifyConfig | None = None,
    candidates: list[CandidateAssociation] | None = None,
) -> tuple[list[CandidateEval], dict[str, str]]:
    cfg = config or VerifyConfig()
    queries = {q.id: q for q in retrieval.queries}
    stage_updates: dict[str, str] = {}
    evals: list[CandidateEval] = []
    seen_pairs: set[tuple[str, str]] = set()
    cands = candidates if candidates is not None else retrieval.candidates
    for cand in cands:
        if cand.pruned:
            continue
        q = queries.get(cand.query_id)
        if q is None:
            continue
        if q.question == "reverse":
            rec = idx.claim_records[cand.claim_ids[0]] if cand.claim_ids else None
            if rec and (rec.id, cand.observation_ids[0]) in seen_pairs:
                continue
            evals.append(_eval_occurrence(idx, cand, q, rec, cfg, stage_updates))
            continue
        rec = q.record
        if q.question == "occurrence":
            seen_pairs.add((rec.id, cand.observation_ids[0]))
            evals.append(_eval_occurrence(idx, cand, q, rec, cfg, stage_updates))
        elif q.question == "pointing":
            evals.append(_eval_pointing(idx, cand, q, rec, cfg))
        elif q.question == "group":
            evals.append(_eval_group(idx, cand, q, rec))
        elif q.question == "state":
            evals.append(_eval_state(idx, cand, q, rec))
    by_query: dict[str, list[CandidateEval]] = defaultdict(list)
    for e in evals:
        by_query[e.query.id].append(e)
    _contested_reuse(evals)
    for items in by_query.values():
        _resolve_query(idx, items, cfg)
    return evals, stage_updates


def verify(
    ctx,
    recording: RecordingInput,
    claims: list[Claim],
    candidates: list[CandidateAssociation] | None = None,
    *,
    context: ContextSnapshot | None = None,
    retrieval_config: RetrievalConfig | None = None,
    config: VerifyConfig | None = None,
    inspector=None,
    reviewer=None,
) -> Verification:
    """Retrieve (if needed), verify, run one bounded review round per issue, and assemble."""
    from andaaz.alignment import review as review_mod

    retrieval = retrieve(recording, claims, context, retrieval_config)
    if candidates is not None:
        known = {q.id for q in retrieval.queries}
        extra = {c.query_id for c in candidates} - known
        if extra:
            retrieval.queries += [q for q in build_queries(retrieval.index) if q.id in extra]
    evals, updates = evaluate(retrieval.index, retrieval, config, candidates)
    return review_mod.review_round(
        ctx,
        recording,
        claims,
        context,
        retrieval,
        evals,
        updates,
        retrieval_config=retrieval_config,
        config=config,
        inspector=inspector,
        reviewer=reviewer,
    )


def verify_associations(
    ctx,
    recording: RecordingInput,
    claims: list[Claim],
    candidates: list[CandidateAssociation],
    *,
    context: ContextSnapshot | None = None,
    inspector=None,
    reviewer=None,
) -> list[Association]:
    """Public contract (docs/ARCHITECTURE.md): verified associations for the given candidates."""
    return verify(
        ctx, recording, claims, candidates, context=context, inspector=inspector, reviewer=reviewer
    ).associations


def diagnostics_for(v: Verification) -> list[Diagnostic]:
    out = []
    for fd in v.field_decisions:
        if fd.field.startswith("demonstration") and fd.status == NR:
            out.append(
                Diagnostic(
                    code="alignment.needs_review",
                    severity=Severity.info,
                    message="demonstration awaits targeted review",
                    ids=[fd.subject_id],
                )
            )
    return out

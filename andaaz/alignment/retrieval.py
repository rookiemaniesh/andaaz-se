"""Candidate retrieval (plan sections 21.2 and 30.1 steps 2-4).

``retrieve_candidates`` forms one query per question, unions temporal neighbours with
recording-wide semantic matches, histories, groups and intentions in both directions, runs a
reverse search for visual events nobody named, and repeats consequential searches from the
original index with disputed assumptions and their dependent filters suppressed. Every candidate
carries its retrieval reasons, the pass that found it and, when pruned, why.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from andaaz.alignment.index import ClaimRecord, RecordingIndex
from andaaz.schemas import (
    AssociationRelation,
    CandidateAssociation,
    Claim,
    ClaimKind,
    ContextSnapshot,
    InteractionRole,
    Modality,
    PendingIntention,
    RecordingInput,
    RetrievalTrace,
)


@dataclass
class RetrievalConfig:
    temporal_window_ms: int = 15_000
    gesture_window_ms: int = 4_000
    max_candidates: int = 8
    group_gap_ms: int = 2_500
    second_pass: str = "auto"  # auto | always | never


@dataclass
class Query:
    id: str
    question: str  # occurrence | pointing | group | state | reverse
    relation: AssociationRelation
    claim_ids: list[str]
    record: ClaimRecord | None = None
    observation_id: str | None = None


@dataclass
class RetrievalResult:
    index: RecordingIndex
    queries: list[Query]
    candidates: list[CandidateAssociation]
    traces: list[RetrievalTrace]
    intentions: list[PendingIntention]
    groups: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def by_query(self) -> dict[str, list[CandidateAssociation]]:
        out: dict[str, list[CandidateAssociation]] = defaultdict(list)
        for c in self.candidates:
            out[c.query_id].append(c)
        return out


# Reason categories and weights: one contribution per category so duplicated or correlated
# fields cannot inflate a rank (section 21.2 step 5).
_WEIGHTS = {
    "visual_label": ("entity", 3.0),
    "source_binding": ("entity", 3.0),
    "mixture_component": ("entity", 2.0),
    "speech_assisted_label": ("entity_speech", 0.5),
    "appearance_compatible": ("appearance", 2.0),
    "appearance_weak": ("appearance", 1.0),
    "destination": ("trajectory", 2.0),
    "tool": ("tool", 1.0),
    "action_family": ("action", 2.0),
    "material_hidden_action": ("action", 1.0),
    "group_run": ("group", 2.0),
    "listed_ingredients": ("appearance", 1.5),
    "state_change": ("state", 1.0),
    "intention_lookahead": ("interaction", 0.5),
    "gesture_overlap": ("interaction", 2.0),
    "temporal_overlap": ("timing", 1.5),
    "temporal_neighbour": ("timing", 1.0),
    "reverse": ("interaction", 1.0),
    "visual_only_unpaired": ("action", 0.1),
    "editorial_role": ("editorial", 0.0),
}
SEMANTIC_PREFIXES = (
    "visual_label",
    "source_binding",
    "mixture_component",
    "appearance_compatible",
    "appearance_weak",
    "destination",
    "tool",
    "listed_ingredients",
    "group_run",
)


IDENTITY_PREFIXES = (
    "visual_label",
    "source_binding",
    "mixture_component",
    "appearance_compatible",
    "appearance_weak",
    "gesture_overlap",
)


def _score(reasons: list[str], timing_closeness: float) -> float:
    best: dict[str, float] = {}
    for r in reasons:
        key = r.split(":", 1)[0]
        cat, w = _WEIGHTS.get(key, ("other", 0.0))
        if key == "temporal_neighbour":
            w *= timing_closeness
        best[cat] = max(best.get(cat, 0.0), w)
    return round(sum(best.values()), 3)


def _is_semantic(reasons: list[str]) -> bool:
    return any(r.startswith(SEMANTIC_PREFIXES) for r in reasons)


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def build_queries(index: RecordingIndex) -> list[Query]:
    queries: list[Query] = []
    recs = sorted(index.claim_records.values(), key=lambda r: (r.interval or (10**12, 0), r.id))
    for rec in recs:
        c = rec.claim
        gesture = InteractionRole.immediate_gesture in c.interactions or rec.family == "point"
        if gesture:
            queries.append(
                Query(f"Q:{c.id}:pointing", "pointing", AssociationRelation.points_to, [c.id], rec)
            )
            continue
        if not rec.executable:
            continue  # negated, prohibited, habitual or hypothetical: no demonstration search
        if c.kind == ClaimKind.inventory or InteractionRole.inventory_or_total in c.interactions:
            continue  # declared stock is not a transfer; kept as speech
        if c.kind == ClaimKind.summary or InteractionRole.repetition_or_summary in c.interactions:
            queries.append(Query(f"Q:{c.id}:group", "group", AssociationRelation.summarizes, [c.id], rec))
            continue
        if (
            c.kind in {ClaimKind.outcome, ClaimKind.condition}
            or InteractionRole.state_condition in c.interactions
        ):
            queries.append(
                Query(f"Q:{c.id}:state", "state", AssociationRelation.shows_state_before, [c.id], rec)
            )
            continue
        if rec.family:
            rel = (
                AssociationRelation.demonstrates_transfer
                if rec.family == "transfer"
                else AssociationRelation.demonstrates
            )
            queries.append(Query(f"Q:{c.id}:occurrence", "occurrence", rel, [c.id], rec))
    return queries


# ---------------------------------------------------------------------------
# Raw candidate generation (from the original index, never from a shortlist)
# ---------------------------------------------------------------------------


def _temporal(
    index: RecordingIndex,
    rec: ClaimRecord,
    window: int,
    reasons: dict[tuple[str, ...], list[str]],
    families: set[str] | None = None,
) -> None:
    if rec.interval is None:
        return
    s, e = rec.interval
    for oid in index.near(s, e, window):
        v = index.visual[oid]
        if families is not None and v.family not in families:
            continue
        f = index.timeline.features(rec.claim, v.obs)
        tag = (
            "temporal_overlap"
            if f and f.overlap_ms > 0
            else f"temporal_neighbour:{f.signed_start_diff_ms if f else '?'}"
        )
        reasons[(oid,)].append(tag)


def _semantic(
    index: RecordingIndex,
    rec: ClaimRecord,
    reasons: dict[tuple[str, ...], list[str]],
    families: set[str] | None = None,
) -> None:
    def ok(oid: str) -> bool:
        return families is None or index.visual[oid].family in families

    for ing in rec.ingredients:
        for oid in index.by_ingredient_visual.get(ing, ()):
            if ok(oid):
                reasons[(oid,)].append(f"visual_label:{ing}")
        for oid in index.by_ingredient_speech.get(ing, ()):
            if ok(oid):
                reasons[(oid,)].append(f"speech_assisted_label:{ing}")
        for oid, m in index.appearance_candidates(ing).items():
            if ok(oid):
                reasons[(oid,)].append(f"appearance_{m}:{ing}")
        for oid in index.by_source_binding.get(ing, ()):
            if ok(oid):
                reasons[(oid,)].append(f"source_binding:{ing}")
        for oid in index.by_mixture.get(ing, ()):
            if ok(oid):
                reasons[(oid,)].append(f"mixture_component:{ing}")
    if rec.destination:
        for oid in index.by_destination.get(rec.destination, ()):
            if ok(oid) and (rec.family is None or index.visual[oid].family == rec.family):
                reasons[(oid,)].append(f"destination:{rec.destination}")
    if rec.tool:
        for oid in index.by_tool.get(rec.tool, ()):
            if ok(oid):
                reasons[(oid,)].append(f"tool:{rec.tool}")


def _occurrence_raw(
    index: RecordingIndex, q: Query, cfg: RetrievalConfig
) -> dict[tuple[str, ...], list[str]]:
    rec = q.record
    assert rec is not None
    reasons: dict[tuple[str, ...], list[str]] = defaultdict(list)
    _temporal(index, rec, cfg.temporal_window_ms, reasons, families=None)
    _semantic(index, rec, reasons, families={rec.family} if rec.family else None)
    if rec.family:
        for oid in index.by_family.get(rec.family, ()):
            if (oid,) in reasons:
                reasons[(oid,)].append(f"action_family:{rec.family}")
            elif not index.raw_descriptions.get(oid):
                # material hidden: allow a broad action search (section 21.2 step 3)
                reasons[(oid,)].append(f"material_hidden_action:{rec.family}")
    if q.record and q.record.claim.id in index.pending and rec.interval:
        for key in reasons:
            if index.visual[key[0]].obs.start_ms >= rec.interval[0]:
                reasons[key].append("intention_lookahead")
    for key in list(reasons):
        v = index.visual[key[0]]
        if v.is_replay:
            reasons[key].append(f"editorial_role:{v.obs.editorial_role}")
        if (
            rec.family
            and v.family == rec.family
            and not any(r.startswith("action_family") for r in reasons[key])
        ):
            reasons[key].append(f"action_family:{rec.family}")
    return reasons


def _pointing_raw(index: RecordingIndex, q: Query, cfg: RetrievalConfig) -> dict[tuple[str, ...], list[str]]:
    rec = q.record
    assert rec is not None
    reasons: dict[tuple[str, ...], list[str]] = defaultdict(list)
    fams = {"point"}
    _temporal(index, rec, cfg.temporal_window_ms, reasons, families=fams)
    _semantic(index, rec, reasons, families=fams)
    for key in reasons:
        f = index.timeline.features(rec.claim, index.visual[key[0]].obs)
        if f and f.overlaps_within_uncertainty():
            reasons[key].append("gesture_overlap")
        reasons[key].append("action_family:point")
    return reasons


def build_groups(index: RecordingIndex, gap_ms: int) -> dict[str, tuple[str, ...]]:
    """Runs of adjacent transfers into one destination (fragments of a possible operation)."""
    by_dest: dict[str, list] = defaultdict(list)
    for v in index.visual.values():
        if v.family == "transfer" and v.target and not v.is_replay:
            by_dest[v.target].append(v)
    groups: dict[str, tuple[str, ...]] = {}
    for dest, items in by_dest.items():
        items.sort(key=lambda v: v.obs.start_ms)
        run = [items[0]]
        for v in items[1:]:
            cut = index.timeline.gaps_between(run[-1].obs.end_ms, v.obs.start_ms, ("cut",))
            if v.obs.start_ms - run[-1].obs.end_ms <= gap_ms and not cut:
                run.append(v)
            else:
                if len(run) > 1:
                    groups[f"G:{dest}:{run[0].obs.start_ms}"] = tuple(x.id for x in run)
                run = [v]
        if len(run) > 1:
            groups[f"G:{dest}:{run[0].obs.start_ms}"] = tuple(x.id for x in run)
    return groups


def _group_raw(
    index: RecordingIndex, q: Query, cfg: RetrievalConfig, groups: dict[str, tuple[str, ...]]
) -> dict[tuple[str, ...], list[str]]:
    rec = q.record
    assert rec is not None
    reasons: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for gid, members in groups.items():
        dest = index.visual[members[0]].target
        variants = [members]
        if rec.ingredients:
            # contiguous sub-run whose members do not contradict every listed ingredient
            def fits(oid: str) -> bool:
                return any(index.appearance(i, oid) != "conflict" for i in rec.ingredients)

            best: list[str] = []
            cur: list[str] = []
            for oid in members:
                if fits(oid):
                    cur.append(oid)
                    if len(cur) > len(best):
                        best = list(cur)
                else:
                    cur = []
            if len(best) > 1 and tuple(best) != members:
                variants.append(tuple(best))
        for var in variants:
            r = reasons[var]
            r.append(f"group_run:{gid}")
            if rec.destination and dest == rec.destination:
                r.append(f"destination:{dest}")
            if rec.ingredients:
                fit = sum(
                    1
                    for oid in var
                    if any(index.appearance(i, oid) in {"compatible", "weak"} for i in rec.ingredients)
                )
                if fit:
                    r.append(f"listed_ingredients:{fit}/{len(var)}")
            if rec.interval:
                s, e = rec.interval
                g0 = index.visual[var[0]].obs.start_ms
                g1 = index.visual[var[-1]].obs.end_ms
                if g0 < e + cfg.temporal_window_ms and g1 > s - cfg.temporal_window_ms:
                    r.append("temporal_neighbour:group")
    return {
        k: v
        for k, v in reasons.items()
        if any(x.startswith(("destination", "listed_ingredients", "temporal")) for x in v)
    }


def _state_raw(index: RecordingIndex, q: Query, cfg: RetrievalConfig) -> dict[tuple[str, ...], list[str]]:
    rec = q.record
    assert rec is not None
    reasons: dict[tuple[str, ...], list[str]] = defaultdict(list)
    _temporal(index, rec, cfg.temporal_window_ms, reasons)
    for key in list(reasons):
        if key[0] not in index.by_state_change:
            del reasons[key]
    if rec.destination:
        for oid in index.by_destination.get(rec.destination, ()):
            if oid in index.by_state_change:
                reasons[(oid,)].append(f"destination:{rec.destination}")
    for key in reasons:
        reasons[key].append("state_change")
    return reasons


# ---------------------------------------------------------------------------
# Filters and the second search
# ---------------------------------------------------------------------------


def _filter(
    index: RecordingIndex, rec: ClaimRecord | None, keys: list[tuple[str, ...]], suppressed: set[str]
) -> tuple[list[tuple[str, ...]], dict[str, str], set[str], list[str]]:
    """Apply state filters. Returns kept keys, exclusions, assumptions relied on and filter names."""
    if rec is None:
        return keys, {}, set(), []
    kept, excluded, used, names = [], {}, set(), []
    stage = rec.stage if rec.stage and rec.stage.assumption_id not in suppressed else None
    dest = (
        rec.destination
        if rec.destination_assumption and rec.destination_assumption not in suppressed
        else None
    )
    if stage:
        names.append(f"stage={stage.value} [{stage.assumption_id}]")
        used.add(stage.assumption_id)
    if dest:
        names.append(f"vessel={dest} [{rec.destination_assumption}]")
        used.add(rec.destination_assumption or "")
    for key in keys:
        reason = None
        for oid in key:
            v = index.visual[oid]
            if stage:
                labels = [h for h in index.stage_labels(oid) if h.assumption_id not in suppressed]
                used |= {h.assumption_id for h in labels}
                if labels and all(h.value != stage.value for h in labels):
                    reason = (
                        f"stage_filter:{'/'.join(h.value for h in labels)}!={stage.value} "
                        f"[{','.join(h.assumption_id for h in labels)}]"
                    )
            if dest and reason is None and v.target and v.target != dest:
                reason = f"vessel_filter:{v.target}!={dest} [{rec.destination_assumption}]"
            if reason:
                break
        if reason:
            excluded["/".join(key)] = reason
        else:
            kept.append(key)
    return kept, excluded, used, names


def _suppression(
    index: RecordingIndex,
    rec: ClaimRecord | None,
    raw: dict[tuple[str, ...], list[str]],
    excluded: dict[str, str],
    used: set[str],
    cfg: RetrievalConfig,
) -> set[str]:
    if rec is None or cfg.second_pass == "never" or not used:
        return set()
    disputed = index.disputed_assumptions()
    challenged_used = disputed & used
    semantic_excluded = [k for k in excluded if _is_semantic(raw[tuple(k.split("/"))])]
    if cfg.second_pass != "always" and not challenged_used and not semantic_excluded:
        return set()
    suppressed = set(challenged_used)
    if rec.stage and rec.stage.assumption_id in disputed:
        suppressed.add(rec.stage.assumption_id)
    for k in semantic_excluded if cfg.second_pass != "always" else excluded:
        for oid in k.split("/"):
            for h in index.stage_labels(oid):
                if h.status != "supported":
                    suppressed.add(h.assumption_id)
    if rec.destination_assumption and (rec.destination_assumption in disputed or cfg.second_pass == "always"):
        suppressed.add(rec.destination_assumption)
    return suppressed


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def _side(index: RecordingIndex, rec: ClaimRecord | None, key: tuple[str, ...]) -> str:
    if rec is None or rec.interval is None:
        return "n/a"
    s, e = rec.interval
    v0 = index.visual[key[0]].obs.start_ms
    return "before" if v0 < s else ("during" if v0 < e else "after")


def _closeness(index: RecordingIndex, rec: ClaimRecord | None, key: tuple[str, ...], window: int) -> float:
    if rec is None or rec.interval is None:
        return 0.0
    f = index.timeline.features(rec.claim, index.visual[key[0]].obs)
    if f is None:
        return 0.0
    return max(0.1, 1 - f.gap_ms / max(window, 1))


def _relation(q: Query, index: RecordingIndex, key: tuple[str, ...]) -> AssociationRelation:
    if len(key) == 1 and index.visual[key[0]].is_replay and q.question != "pointing":
        return AssociationRelation.possible_replay
    if q.question == "state" and q.record and q.record.interval:
        v = index.visual[key[0]]
        if v.obs.start_ms >= q.record.interval[1]:
            return AssociationRelation.shows_state_after
    return q.relation


def retrieve(
    recording: RecordingInput,
    claims: list[Claim],
    context: ContextSnapshot | None = None,
    config: RetrievalConfig | None = None,
    *,
    index: RecordingIndex | None = None,
) -> RetrievalResult:
    cfg = config or RetrievalConfig()
    idx = index or RecordingIndex(recording, claims, context)
    queries = build_queries(idx)
    groups = build_groups(idx, cfg.group_gap_ms)
    candidates: list[CandidateAssociation] = []
    traces: list[RetrievalTrace] = []
    semantic_hits: set[str] = set()

    def emit(q: Query, raw: dict[tuple[str, ...], list[str]]) -> None:
        rec = q.record
        keys = sorted(raw)
        kept1, excluded, used, names = _filter(idx, rec, keys, set())
        suppressed = _suppression(idx, rec, raw, excluded, used, cfg)
        kept2 = None
        if suppressed:
            kept2, _exc2, _u2, _n2 = _filter(idx, rec, keys, suppressed)
        origin = {k: "with_state" for k in kept1}
        for k in kept2 or []:
            origin.setdefault(k, "without_disputed")
        scored = sorted(
            origin,
            key=lambda k: (
                -_score(raw[k], _closeness(idx, rec, k, cfg.temporal_window_ms)),
                idx.visual[k[0]].obs.start_ms,
                k,
            ),
        )
        # diversity-preserving limit: best per (destination, side of speech, pass) first
        chosen: list[tuple[str, ...]] = []
        seen_buckets: set[tuple] = set()
        for k in scored:
            bucket = (idx.visual[k[0]].target, _side(idx, rec, k), origin[k])
            if bucket not in seen_buckets and len(chosen) < cfg.max_candidates:
                chosen.append(k)
                seen_buckets.add(bucket)
        for k in scored:
            if len(chosen) >= cfg.max_candidates:
                break
            if k not in chosen:
                chosen.append(k)
        top1 = next((k for k in scored if origin[k] == "with_state"), None)
        top_all = scored[0] if scored else None
        pruned_ids: list[str] = []
        for rank, k in enumerate(scored, start=1):
            obs0 = idx.visual[k[0]].obs
            f = idx.timeline.features(rec.claim, obs0) if rec else None
            pruned = k not in chosen
            if pruned:
                pruned_ids.append("/".join(k))
            reasons = list(dict.fromkeys(raw[k]))
            if len(k) == 1 and any(r.startswith(IDENTITY_PREFIXES) for r in reasons):
                semantic_hits.update(k)
            candidates.append(
                CandidateAssociation(
                    id=f"{q.id}/{'/'.join(k)}",
                    query_id=q.id,
                    claim_ids=list(q.claim_ids),
                    observation_ids=list(k),
                    proposed_relation=_relation(q, idx, k),
                    retrieval_reasons=reasons,
                    search_pass=origin[k],
                    suppressed_assumption_ids=sorted(suppressed) if origin[k] == "without_disputed" else [],
                    context_version=idx.context.id,
                    visual_start_minus_speech_start_ms=f.signed_start_diff_ms if f else None,
                    overlap_ms=f.overlap_ms if f else None,
                    gap_ms=f.gap_ms if f else None,
                    timing_uncertainty_ms=f.uncertainty_ms if f else None,
                    rank=rank,
                    pruned=pruned,
                    prune_reason=(
                        f"budget:max_candidates={cfg.max_candidates}; rank {rank} below kept "
                        f"candidates in its time/vessel bucket"
                    )
                    if pruned
                    else None,
                )
            )
        traces.append(
            RetrievalTrace(
                query_id=q.id,
                claim_ids=list(q.claim_ids),
                question=q.question,
                filters=names,
                with_state_ids=["/".join(k) for k in kept1],
                without_disputed_ids=["/".join(k) for k in kept2] if kept2 is not None else None,
                suppressed_assumption_ids=sorted(suppressed),
                only_in_second_pass=["/".join(k) for k in (kept2 or []) if k not in kept1],
                excluded=excluded,
                pruned_ids=pruned_ids,
                top_changed=(top1 != top_all) if kept2 is not None else None,
            )
        )

    for q in queries:
        if q.question == "occurrence":
            emit(q, _occurrence_raw(idx, q, cfg))
        elif q.question == "pointing":
            emit(q, _pointing_raw(idx, q, cfg))
        elif q.question == "group":
            emit(q, _group_raw(idx, q, cfg, groups))
        elif q.question == "state":
            emit(q, _state_raw(idx, q, cfg))

    # Reverse search: visual transfers that no claim named or resembled (section 21.2 step 6)
    for oid in sorted(idx.by_family.get("transfer", ()), key=lambda o: idx.visual[o].obs.start_ms):
        v = idx.visual[oid]
        if v.is_replay or oid in semantic_hits:
            continue
        q = Query(f"Q:rev:{oid}", "reverse", AssociationRelation.demonstrates_transfer, [], None, oid)
        queries.append(q)
        found: list[tuple[str, str]] = []

        def resembles(rec: ClaimRecord, v=v, oid=oid) -> bool:
            return (
                rec.family == "transfer"
                and rec.claim.kind != ClaimKind.summary
                and any(
                    i in v.visual_labels or idx.appearance(i, oid) in {"compatible", "weak"}
                    for i in rec.ingredients
                )
            )

        for cid in idx.pending:
            rec = idx.claim_records[cid]
            if rec.interval and v.obs.start_ms >= rec.interval[0] and resembles(rec):
                found.append((cid, "reverse:fulfils_intention"))
        for rec in idx.claim_records.values():
            c = rec.claim
            if (
                c.modality == Modality.reported_completed
                and rec.executable
                and rec.interval
                and rec.interval[0] >= v.obs.end_ms
                and resembles(rec)
            ):
                found.append((c.id, "reverse:later_report"))
        for cid, why in found:
            f = idx.timeline.features(idx.claims[cid], v.obs)
            candidates.append(
                CandidateAssociation(
                    id=f"{q.id}/{cid}",
                    query_id=q.id,
                    claim_ids=[cid],
                    observation_ids=[oid],
                    proposed_relation=AssociationRelation.demonstrates_transfer,
                    retrieval_reasons=[why],
                    context_version=idx.context.id,
                    visual_start_minus_speech_start_ms=f.signed_start_diff_ms if f else None,
                    overlap_ms=f.overlap_ms if f else None,
                    gap_ms=f.gap_ms if f else None,
                    timing_uncertainty_ms=f.uncertainty_ms if f else None,
                )
            )
        candidates.append(
            CandidateAssociation(
                id=f"{q.id}/visual_only",
                query_id=q.id,
                claim_ids=[],
                observation_ids=[oid],
                proposed_relation=AssociationRelation.demonstrates_transfer,
                retrieval_reasons=["visual_only_unpaired"],
                context_version=idx.context.id,
            )
        )
        traces.append(
            RetrievalTrace(
                query_id=q.id, question="reverse", with_state_ids=[oid], claim_ids=[c for c, _ in found]
            )
        )

    intentions = []
    by_claim: dict[str, list[str]] = defaultdict(list)
    for c in candidates:
        for cid in c.claim_ids:
            by_claim[cid].append(c.id)
    for cid, intent in idx.pending.items():
        intentions.append(intent.model_copy(update={"candidate_association_ids": by_claim.get(cid, [])}))
    return RetrievalResult(idx, queries, candidates, traces, intentions, groups)


def retrieve_candidates(
    recording: RecordingInput,
    claims: list[Claim],
    context: ContextSnapshot | None = None,
    config: RetrievalConfig | None = None,
) -> list[CandidateAssociation]:
    """Public contract (docs/ARCHITECTURE.md): candidate associations with reasons and passes."""
    return retrieve(recording, claims, context, config).candidates

"""Occurrence reconciliation proposals (plan section 23).

Turns verified associations into proposals Pass 2 can validate. Association IDs, visual track IDs
and proposal IDs stay distinct; the action graph owns final occurrence IDs.

- Many mentions of one physical change become one proposal (no extra movement).
- A summary becomes a group whose children own the movements; the group owns none.
- Contested reuse: mentions of the same thing share an occurrence; different ingredients competing
  for one transfer need evidence of a mixture or separate loads.
- A replay attaches to the occurrence it shows and never creates another addition.
- Separate loads stay separate even when they are close together or name the same ingredient.
"""

from __future__ import annotations

from collections import defaultdict

from andaaz.alignment.index import RecordingIndex
from andaaz.schemas import (
    AlternativeExplanation,
    Association,
    AssociationRelation,
    Claim,
    ClaimKind,
    GapEvidence,
    LinkStatus,
    Modality,
    OccurrenceProposal,
    RecordingInput,
)

_EXEC = {
    AssociationRelation.demonstrates,
    AssociationRelation.demonstrates_transfer,
    AssociationRelation.same_occurrence,
    AssociationRelation.part_of,
    AssociationRelation.reports,
}
_LIVE = {LinkStatus.supported, LinkStatus.needs_review}


def _pid(obs_ids: list[str]) -> str:
    return "O/" + "/".join(sorted(obs_ids))


def propose_occurrences(
    recording: RecordingInput,
    claims: list[Claim],
    associations: list[Association],
    index: RecordingIndex | None = None,
) -> list[OccurrenceProposal]:
    idx = index or RecordingIndex(recording, claims)
    claims_by_id = {c.id: c for c in claims}
    proposals: dict[str, OccurrenceProposal] = {}

    def ingredient_of(cid: str) -> str | None:
        rec = idx.claim_records.get(cid)
        return rec.ingredients[0] if rec and rec.ingredients else None

    replay_gaps = [
        g
        for g in idx.timeline.gaps.values()
        if isinstance(g, GapEvidence) and g.gap_kind == "possible_replay"
    ]

    def is_replay(oid: str) -> bool:
        v = idx.visual[oid]
        return v.is_replay or any(
            g.start_ms <= v.obs.start_ms and v.obs.end_ms <= g.end_ms for g in replay_gaps
        )

    # ---- groups from summaries: many mentions -> one group; children carry movements
    groups: list[tuple[set[str], list[Association]]] = []
    for a in associations:
        if a.relation != AssociationRelation.summarizes or a.status not in _LIVE:
            continue
        members = set(a.observation_ids)
        for g in groups:
            if len(g[0] & members) * 2 >= min(len(g[0]), len(members)):
                g[0].update(members)
                g[1].append(a)
                break
        else:
            groups.append((members, [a]))
    child_of: dict[str, str] = {}
    for members, assocs in groups:
        supported = [a for a in assocs if a.status == LinkStatus.supported]
        if not supported:
            continue
        gid = "OG/" + "/".join(sorted(members))
        cids = sorted({c for a in supported for c in a.claim_ids})
        children = []
        for oid in sorted(members, key=lambda o: idx.visual[o].obs.start_ms):
            pid = _pid([oid])
            child_of[oid] = gid
            children.append(pid)
            proposals[pid] = OccurrenceProposal(
                id=pid,
                kind="single",
                observation_ids=[oid],
                group_id=gid,
                contributes_movement=True,
                reasons=["child of a summarised group; ingredient not allocated by list position"],
            )
        proposals[gid] = OccurrenceProposal(
            id=gid,
            kind="group",
            observation_ids=sorted(members),
            claim_ids=cids,
            association_ids=[a.association_id for a in supported],
            child_ids=children,
            status="shared" if len(cids) > 1 else "proposed",
            contributes_movement=False,
            reasons=[
                f"{len(cids)} mention(s) describe one group of {len(members)} transfers; the group "
                "adds no movement beyond its children"
            ],
        )

    # ---- single observations: many mentions -> one occurrence; contested reuse
    by_obs: dict[str, list[Association]] = defaultdict(list)
    for a in associations:
        if a.relation in _EXEC and a.status in _LIVE and len(a.observation_ids) == 1 and a.claim_ids:
            by_obs[a.observation_ids[0]].append(a)
    for oid, assocs in by_obs.items():
        if is_replay(oid):
            continue
        supported = [a for a in assocs if a.status == LinkStatus.supported]
        use = supported or assocs
        cids = sorted({c for a in use for c in a.claim_ids})
        ings = sorted({i for c in cids if (i := ingredient_of(c))})
        v = idx.visual[oid]
        mixture = set(ings) <= v.visual_labels or (
            v.source and set(ings) <= set(idx.mixtures.get(v.source, []))
        )
        reasons, status, alts = [], "proposed", []
        if len(ings) > 1 and not mixture:
            status = "needs_evidence"
            reasons.append(
                f"{', '.join(ings)} compete for one transfer; needs a mixture, separate loads or "
                "another explanation"
            )
            alts = [
                AlternativeExplanation(observation_ids=[oid], reason=f"transfer carries {i} only")
                for i in ings
            ]
        elif len(cids) > 1:
            status = "shared"
            reasons.append(f"{len(cids)} mentions describe one physical change; one movement")
        if not supported:
            status = "needs_evidence" if status == "needs_evidence" else "unresolved"
            reasons.append("link not yet supported")
        base = proposals.get(_pid([oid]))
        proposals[_pid([oid])] = OccurrenceProposal(
            id=_pid([oid]),
            kind="single",
            observation_ids=[oid],
            claim_ids=cids,
            association_ids=[a.association_id for a in use],
            group_id=base.group_id if base else None,
            status=status,
            contributes_movement=v.family == "transfer",
            ingredients=ings,
            reasons=(base.reasons if base else []) + reasons,
            alternatives=alts,
        )

    # ---- replays attach to what they show; never a new addition
    for oid in sorted(idx.visual):
        if not is_replay(oid):
            continue
        v = idx.visual[oid]
        target = None
        replay_claims = {c for a in associations if oid in a.observation_ids for c in a.claim_ids}
        for p in proposals.values():
            if p.kind == "single" and (set(p.claim_ids) & replay_claims):
                target = p
                break
        if target is None:
            for p in proposals.values():
                if p.kind != "single":
                    continue
                o = idx.visual[p.observation_ids[0]]
                if (
                    o.target == v.target
                    and o.source == v.source
                    and o.obs.start_ms < v.obs.start_ms
                    and (o.description or "") == (v.description or "")
                ):
                    target = p
                    break
        if target is not None:
            target.replay_observation_ids.append(oid)
            target.reasons.append(f"{oid} replays this occurrence")
        else:
            proposals[_pid([oid])] = OccurrenceProposal(
                id=_pid([oid]),
                kind="visual_only",
                observation_ids=[oid],
                status="unresolved",
                contributes_movement=False,
                replay_observation_ids=[oid],
                reasons=["possible replay without an identified original; no new addition"],
            )

    # ---- visual-only transfers preserved
    for oid in sorted(idx.by_family.get("transfer", ())):
        if _pid([oid]) in proposals or is_replay(oid):
            continue
        v = idx.visual[oid]
        if v.obs.count == 0:
            continue
        proposals[_pid([oid])] = OccurrenceProposal(
            id=_pid([oid]),
            kind="visual_only",
            observation_ids=[oid],
            status="proposed",
            contributes_movement=True,
            reasons=["visible transfer without a supported spoken partner; material and amount stay unknown"],
        )

    # ---- speech-only executable claims keep their words; no clip attached
    linked = {c for p in proposals.values() for c in p.claim_ids}
    for c in claims:
        rec = idx.claim_records[c.id]
        if c.id in linked or not rec.executable or rec.family != "transfer":
            continue
        if c.kind in {ClaimKind.summary, ClaimKind.inventory}:
            continue
        proposals[f"O/speech/{c.id}"] = OccurrenceProposal(
            id=f"O/speech/{c.id}",
            kind="speech_only",
            claim_ids=[c.id],
            status="unresolved",
            contributes_movement=claims_by_id[c.id].modality == Modality.reported_completed,
            ingredients=rec.ingredients,
            reasons=[
                "no supported individual clip; the spoken instruction is kept; section 7 decides "
                "whether a report changes state"
            ],
        )
    return sorted(proposals.values(), key=lambda p: (p.kind != "group", p.id))


def movement_count(proposals: list[OccurrenceProposal]) -> int:
    """Material movements that may change stock: leaf transfers only, never a group parent, a
    replay or an in-place transformation such as straining."""
    return sum(1 for p in proposals if p.contributes_movement and p.kind in {"single", "visual_only"})

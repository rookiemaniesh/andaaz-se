"""Merge speech-claim questions and discovery candidates into ``VisualRequest``s (section 12.3, 13.1).

- Speech questions keep their own request IDs and questions even when their media overlaps a
  discovery candidate; overlapping media is fetched once (``plan_fetches``).
- Candidate intervals come from an alignment provider when supplied; otherwise a speech-neighbourhood
  window around the cited speech spans (a retrieval proposal, labelled as such). A question with
  neither stays ``pending_alignment``: no arbitrary timestamp is substituted.
- Discovery candidates (transfers, possible loads, review flags) become ``visual_discovery`` requests
  with neutral questions. A share of the budget is reserved for them so silent actions keep coverage.
- Requests beyond the budget are kept with status ``budget_exhausted``, never dropped.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from andaaz.runtime import RunContext
from andaaz.schemas import (
    CandidateInterval,
    ClaimSet,
    FrameIndex,
    ObservationEvidence,
    SpeechEvidence,
    VisualRequest,
)
from andaaz.video.discovery import REVIEW_PREFIX, TRANSFER_ACTIONS

PRIORITY_RANK = {"recipe_critical": 0, "important": 1, "coverage": 2, "cosmetic": 3}
SPEECH_WINDOW = (-4000, 12000)  # ms around a speech span: actions often lag or lead the words

NEUTRAL_DISCOVERY_QUESTIONS = [
    "What visibly moves, from which vessel to which vessel, and with what tool or hand?",
    "How many separate loads or pours are completed, and how many are possible but not confirmed?",
    "What does the destination look like before and after?",
]


@dataclass
class FetchGroup:
    start_ms: int
    end_ms: int
    request_ids: list[str]


def _speech_window(spans: list[SpeechEvidence], duration_ms: int | None) -> CandidateInterval | None:
    if not spans:
        return None
    s = max(0, min(x.start_ms for x in spans) + SPEECH_WINDOW[0])
    e = max(x.end_ms for x in spans) + SPEECH_WINDOW[1]
    if duration_ms:
        e = min(e, duration_ms)
    return CandidateInterval(start_ms=s, end_ms=e, provider="speech_neighbourhood") if e > s else None


def _discovery_needs_request(o: ObservationEvidence) -> bool:
    return (o.action_hint in TRANSFER_ACTIONS or bool(o.possible_count)
            or any(lim.startswith(REVIEW_PREFIX) for lim in o.limitations))


def build_requests(ctx: RunContext, claims: ClaimSet | None, discovery: list[ObservationEvidence],
                   index: FrameIndex | None = None, *, speech: list[SpeechEvidence] | None = None,
                   alignment: dict[str, list[CandidateInterval]] | None = None,
                   max_requests: int | None = None, coverage_share: float = 0.25,
                   duration_ms: int | None = None) -> list[VisualRequest]:
    rid = ctx.recording_id
    alignment = alignment or {}
    spans = {s.id: s for s in speech or []}
    if duration_ms is None and index is not None and index.frames:
        duration_ms = index.frames[-1].pts_ms + int(1000 / index.rate_fps)
    out: list[VisualRequest] = []

    # Speech path.
    claim_by_id = {c.id: c for c in (claims.claims if claims else [])}
    for q in (claims.questions if claims else []):
        intervals = list(alignment.get(q.id, []))
        for cid in q.claim_ids:
            intervals += alignment.get(cid, [])
        status = "pending"
        if not intervals:
            cited = [spans[src.evidence_id] for cid in q.claim_ids if cid in claim_by_id
                     for src in claim_by_id[cid].sources if src.evidence_id in spans]
            w = _speech_window(cited, duration_ms)
            if w is not None:
                intervals = [w]
            else:
                status = "pending_alignment"
        out.append(VisualRequest(
            recording_id=rid, request_id=f"Q-{q.id}", origin="speech_claim", claim_ids=list(q.claim_ids),
            candidate_intervals=intervals, questions=list(q.questions),
            requested_evidence=["before", "interaction", "after", "full_scene"], priority=q.priority,
            status=status))

    # Visual path: independent of speech.
    for o in discovery:
        if o.origin != "visual_discovery" or not _discovery_needs_request(o):
            continue
        questions = list(NEUTRAL_DISCOVERY_QUESTIONS)
        questions += [lim[len(REVIEW_PREFIX):] for lim in o.limitations if lim.startswith(REVIEW_PREFIX)]
        transfer = o.action_hint in TRANSFER_ACTIONS or bool(o.possible_count)
        out.append(VisualRequest(
            recording_id=rid, request_id=f"R-{o.id}", origin="visual_discovery", observation_ids=[o.id],
            candidate_intervals=[CandidateInterval(start_ms=o.start_ms, end_ms=o.end_ms,
                                                   provider="visual_discovery")],
            questions=questions, requested_evidence=["before", "interaction", "after", "full_scene"],
            priority="important" if transfer else "coverage"))

    return apply_budget(out, max_requests if max_requests is not None else ctx.budget.max_inspection_requests,
                        coverage_share)


def apply_budget(requests: list[VisualRequest], max_requests: int, coverage_share: float = 0.25
                 ) -> list[VisualRequest]:
    """Order by priority then time; reserve a share for visual-discovery requests; mark the rest
    ``budget_exhausted`` (kept, so uninspected candidates stay visible)."""

    def key(r: VisualRequest):
        t = min((c.start_ms for c in r.candidate_intervals), default=10**12)
        return (PRIORITY_RANK[r.priority], t, r.request_id)

    ready = sorted([r for r in requests if r.status == "pending"], key=key)
    waiting = [r for r in requests if r.status != "pending"]
    reserve = min(math.ceil(coverage_share * max_requests),
                  sum(1 for r in ready if r.origin == "visual_discovery"))
    visual = [r for r in ready if r.origin == "visual_discovery"]
    chosen = {r.request_id for r in visual[:reserve]}
    for r in ready:
        if len(chosen) >= max_requests:
            break
        chosen.add(r.request_id)
    result = []
    for r in ready:
        result.append(r if r.request_id in chosen else r.model_copy(update={"status": "budget_exhausted"}))
    return sorted(result, key=key) + waiting


def plan_fetches(requests: list[VisualRequest], pad_before_ms: int = 1000, pad_after_ms: int = 1500
                 ) -> list[FetchGroup]:
    """Merge overlapping padded intervals of pending requests so shared media is fetched once.
    Request IDs and questions stay separate; a shared interval does not imply a shared action."""
    items = sorted((max(0, c.start_ms - pad_before_ms), c.end_ms + pad_after_ms, r.request_id)
                   for r in requests if r.status == "pending" for c in r.candidate_intervals)
    groups: list[FetchGroup] = []
    for s, e, rid in items:
        if groups and s <= groups[-1].end_ms:
            g = groups[-1]
            g.end_ms = max(g.end_ms, e)
            if rid not in g.request_ids:
                g.request_ids.append(rid)
        else:
            groups.append(FetchGroup(s, e, [rid]))
    return groups

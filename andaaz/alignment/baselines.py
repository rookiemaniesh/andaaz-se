"""Evaluation baselines on identical inputs (plan sections 19.2, 25.1, 26.3).

- ``nearest_midpoint``: always forces the observation whose midpoint is closest to the speech.
- ``fixed_window``: nearest observation inside a symmetric window around the speech, else abstain.
- ``guarded_proxy``: recording-wide; requires the same action family plus another shared field,
  rejects known conflicts, optionally filters by stage label, abstains on top ties; optional
  overlap tie-break for pointing.

They answer the same queries as the pipeline (``build_queries``) so counts are comparable.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from andaaz.alignment.index import RecordingIndex
from andaaz.alignment.retrieval import build_queries
from andaaz.schemas import Claim, ContextSnapshot, RecordingInput

Prediction = dict[str, str | None]  # claim id -> observation id or None (abstain)


def _execution_queries(idx: RecordingIndex):
    return [q for q in build_queries(idx) if q.question in {"occurrence", "pointing"}]


def nearest_midpoint(
    recording: RecordingInput, claims: list[Claim], context: ContextSnapshot | None = None
) -> Prediction:
    idx = RecordingIndex(recording, claims, context)
    out: Prediction = {}
    for q in _execution_queries(idx):
        iv = q.record.interval
        if iv is None or not idx.visual:
            out[q.claim_ids[0]] = None
            continue
        mid = (iv[0] + iv[1]) / 2
        out[q.claim_ids[0]] = min(idx.visual.values(), key=lambda v: (abs(v.midpoint - mid), v.id)).id
    return out


def fixed_window(
    recording: RecordingInput,
    claims: list[Claim],
    context: ContextSnapshot | None = None,
    window_ms: int = 5000,
) -> Prediction:
    idx = RecordingIndex(recording, claims, context)
    out: Prediction = {}
    for q in _execution_queries(idx):
        iv = q.record.interval
        near = idx.near(iv[0], iv[1], window_ms) if iv else []
        if not near:
            out[q.claim_ids[0]] = None
            continue
        mid = (iv[0] + iv[1]) / 2
        out[q.claim_ids[0]] = min(near, key=lambda o: (abs(idx.visual[o].midpoint - mid), o))
    return out


def window_availability(
    recording: RecordingInput, claims: list[Claim], gold: Prediction, window_ms: int
) -> tuple[int, int]:
    """How many gold targets fall inside the window at all (candidate recall, not correctness)."""
    idx = RecordingIndex(recording, claims)
    hit = total = 0
    for cid, target in gold.items():
        if target is None or cid not in idx.claim_records:
            continue
        iv = idx.claim_records[cid].interval
        total += 1
        if iv and target in idx.near(iv[0], iv[1], window_ms):
            hit += 1
    return hit, total


def guarded_proxy(
    recording: RecordingInput,
    claims: list[Claim],
    context: ContextSnapshot | None = None,
    *,
    use_stage: bool = True,
    overlap_tiebreak: bool = False,
) -> Prediction:
    idx = RecordingIndex(recording, claims, context)
    out: Prediction = {}
    for q in _execution_queries(idx):
        rec = q.record
        fam = "point" if q.question == "pointing" else rec.family
        scored: list[tuple[int, str]] = []
        for v in idx.visual.values():
            if v.family != fam or v.is_replay:
                continue
            shared, conflict = 0, False
            for ing in rec.ingredients:
                if ing in v.visual_labels or ing in v.speech_labels:
                    shared += 1
                m = idx.appearance(ing, v.id)
                if m in {"compatible", "weak"}:
                    shared += 1
                elif m == "conflict":
                    conflict = True
            if rec.destination and v.target:
                if v.target == rec.destination:
                    shared += 1
                else:
                    conflict = True
            if rec.tool and v.tool == rec.tool:
                shared += 1
            if use_stage and rec.stage:
                labels = {h.value for h in idx.stage_labels(v.id)}
                if labels and rec.stage.value not in labels:
                    conflict = True
                elif rec.stage.value in labels:
                    shared += 1
            if not conflict and shared >= 1:
                scored.append((shared, v.id))
        if not scored:
            out[q.claim_ids[0]] = None
            continue
        best = max(s for s, _ in scored)
        top = sorted(o for s, o in scored if s == best)
        if len(top) == 1:
            out[q.claim_ids[0]] = top[0]
        elif overlap_tiebreak:
            over = [
                o
                for o in top
                if (f := idx.timeline.features(rec.claim, idx.visual[o].obs)) and f.overlap_ms > 0
            ]
            out[q.claim_ids[0]] = over[0] if len(over) == 1 else None
        else:
            out[q.claim_ids[0]] = None
    return out


@dataclass
class Score:
    eligible: int = 0  # claims with a justified unique target
    correct: int = 0
    wrong: int = 0
    missed: int = 0  # abstained on an eligible claim
    open_total: int = 0  # claims with no justified unique target
    open_kept: int = 0  # correctly left open
    open_forced: int = 0  # a clip was forced onto an open case
    wrong_ids: list[str] = field(default_factory=list)

    def row(self) -> str:
        return (
            f"correct {self.correct}/{self.eligible}, wrong {self.wrong}/{self.eligible}, "
            f"missed {self.missed}/{self.eligible}, open kept {self.open_kept}/{self.open_total}, "
            f"open forced {self.open_forced}/{self.open_total}"
        )


def score(pred: Prediction, gold: Prediction) -> Score:
    s = Score()
    for cid, target in gold.items():
        got = pred.get(cid)
        if target is None:
            s.open_total += 1
            if got is None:
                s.open_kept += 1
            else:
                s.open_forced += 1
                s.wrong_ids.append(cid)
        else:
            s.eligible += 1
            if got == target:
                s.correct += 1
            elif got is None:
                s.missed += 1
            else:
                s.wrong += 1
                s.wrong_ids.append(cid)
    return s

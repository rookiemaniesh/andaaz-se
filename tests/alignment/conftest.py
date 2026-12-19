"""Load compact hand-authored alignment fixtures into contract types.

Fixture JSON keeps inputs (speech, observations, gaps, displayed text, claims, context) apart from
``expected``; tests never pass ``expected`` into retrieval or verification.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from andaaz.runtime import Budget, LocalStore, RunContext
from andaaz.schemas import (
    Argument,
    Claim,
    ContextHypothesis,
    ContextSnapshot,
    RecordingInput,
    SourceSpan,
)

FIX = Path(__file__).parent / "fixtures"


@dataclass
class Case:
    recording: RecordingInput
    claims: list[Claim]
    context: ContextSnapshot
    expected: dict = field(default_factory=dict)

    def without(self, *obs_ids: str) -> Case:
        ev = [e for e in self.recording.evidence if e.id not in obs_ids]
        return Case(
            self.recording.model_copy(update={"evidence": ev}), self.claims, self.context, self.expected
        )

    def with_obs(self, **fields) -> Case:
        from andaaz.schemas import ObservationEvidence

        ev = [*self.recording.evidence, ObservationEvidence(**fields)]
        return Case(
            self.recording.model_copy(update={"evidence": ev}), self.claims, self.context, self.expected
        )

    def replace_obs(self, obs_id: str, **update) -> Case:
        ev = [e.model_copy(update=update) if e.id == obs_id else e for e in self.recording.evidence]
        return Case(
            self.recording.model_copy(update={"evidence": ev}), self.claims, self.context, self.expected
        )


def _claim(c: dict) -> Claim:
    args = []
    ings = c.get("ingredient") or []
    for ing in [ings] if isinstance(ings, str) else ings:
        args.append(Argument(role="ingredient", text=ing))
    if c.get("dest"):
        args.append(Argument(role="destination", text=c["dest"], ref=c["dest"]))
    return Claim(
        id=c["id"],
        sources=[SourceSpan(evidence_id=s) for s in c["src"]],
        original_text=c.get("text", ""),
        context=c.get("context", "current_batch"),
        kind=c.get("kind", "action_mention"),
        modality=c.get("modality", "reported_completed"),
        predicate=c.get("predicate"),
        arguments=args,
        quantity=c.get("quantity"),
        interactions=c.get("interactions", []),
        scope=c.get("scope", {}),
        cue=c.get("cue"),
    )


def load_case(name: str) -> Case:
    raw = json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))
    ev: list[dict] = []
    for sid, s, e, text in raw.get("speech", []):
        ev.append({"kind": "speech", "id": sid, "start_ms": s, "end_ms": e, "text": text, "speaker": "cook"})
    for o in raw.get("observations", []):
        ev.append({"kind": "observation", "origin": "manual_fixture", **o})
    for g in raw.get("gaps", []):
        ev.append({"kind": "gap", **g})
    for d in raw.get("displayed", []):
        ev.append({"kind": "displayed_text", **d})
    rec = RecordingInput.model_validate(
        {"recording_id": raw["recording_id"], "duration_ms": raw.get("duration_ms"), "evidence": ev}
    )
    claims = [_claim(c) for c in raw["claims"]]
    ctx = dict(raw.get("context", {}))
    ctx.setdefault("id", f"ctx-{raw['recording_id']}")
    hyps = list(ctx.pop("hypotheses", []))
    for c in raw["claims"]:
        if c.get("stage"):
            hyps.append(
                {
                    "subject_id": c["id"],
                    "attribute": "stage",
                    "value": c["stage"],
                    "assumption_id": f"A:claim-stage:{c['id']}",
                    "status": "supported",
                }
            )
        if c.get("vessel"):
            hyps.append(
                {
                    "subject_id": c["id"],
                    "attribute": "vessel",
                    "value": c["vessel"],
                    "assumption_id": f"A:claim-vessel:{c['id']}",
                    "status": c.get("vessel_status", "supported"),
                }
            )
    context = ContextSnapshot.model_validate({**ctx, "hypotheses": [ContextHypothesis(**h) for h in hyps]})
    return Case(rec, claims, context, raw.get("expected", {}))


@pytest.fixture
def ctx(tmp_path):
    return RunContext(recording_id="fixture", run_id="test", store=LocalStore(tmp_path), budget=Budget())


def no_new_evidence(_request):
    return []

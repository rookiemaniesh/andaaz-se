"""Per-recording in-memory indexes for retrieval (plan section 21.1).

One ``RecordingIndex`` covers one recording. It holds an interval-sorted list and inverted maps
over observations (action family, visual ingredient labels, speech-assisted labels kept apart,
appearance words with the raw description, tools, source and destination tracks, mixtures, stage
hypotheses, state changes) plus claim-side records (pending intentions, claims by ingredient) and
versioned context snapshots. Nothing here decides a link.
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import dataclass

from andaaz.alignment import lexicon
from andaaz.alignment.timeline import Timeline
from andaaz.schemas import (
    Assumption,
    Claim,
    ClaimContext,
    ClaimKind,
    ContextHypothesis,
    ContextSnapshot,
    InteractionRole,
    Modality,
    ObservationEvidence,
    PendingIntention,
    RecordingInput,
)

REPLAY_ROLES = {"replay", "recap", "preview", "outcome_illustration"}
NON_EXECUTION_CONTEXTS = {
    ClaimContext.habitual,
    ClaimContext.hypothetical,
    ClaimContext.other_recipe,
    ClaimContext.anecdote,
}
NON_EXECUTION_MODALITIES = {Modality.negated, Modality.prohibited}


@dataclass
class VisualRecord:
    obs: ObservationEvidence
    family: str | None
    source: str | None
    target: str | None
    tool: str | None
    description: str | None
    visual_labels: set[str]
    speech_labels: set[str]
    roots: set[str]
    is_replay: bool
    source_visible: bool | None  # None = no source expected/known

    @property
    def id(self) -> str:
        return self.obs.id

    @property
    def interval(self) -> tuple[int, int]:
        return (self.obs.start_ms, self.obs.end_ms)

    @property
    def midpoint(self) -> float:
        return (self.obs.start_ms + self.obs.end_ms) / 2


@dataclass
class ClaimRecord:
    claim: Claim
    family: str | None
    ingredients: list[str]
    raw_ingredients: list[str]
    destination: str | None
    destination_assumption: str | None  # set when the destination is a context hypothesis
    tool: str | None
    stage: ContextHypothesis | None
    interval: tuple[int, int] | None
    co_mentioned: set[str]
    roots: set[str]
    executable: bool

    @property
    def id(self) -> str:
        return self.claim.id


@dataclass(frozen=True)
class StageCue:
    value: str
    kind: str  # label | landmark | neighbour
    origins: frozenset[str]
    assumption_id: str | None = None
    basis: tuple[str, ...] = ()


_SOURCE_HIDDEN = ("outside", "occluded", "hidden", "not visible", "unseen", "off-camera", "off camera")


def _source_visible(obs: ObservationEvidence) -> bool | None:
    for lim in obs.limitations:
        low = lim.lower()
        if "source" in low and any(k in low for k in _SOURCE_HIDDEN):
            return False
    if obs.source_track:
        return obs.visibility.value not in {"occluded", "unavailable"}
    return False if lexicon.action_family(obs.action_hint) == "transfer" else None


class RecordingIndex:
    def __init__(
        self, recording: RecordingInput, claims: list[Claim], context: ContextSnapshot | None = None
    ):
        self.recording = recording
        self.timeline = Timeline.build(recording)
        self.claims: dict[str, Claim] = {c.id: c for c in claims}
        self.snapshots: list[ContextSnapshot] = [context or ContextSnapshot(id="ctx-empty")]
        ctx = self.context
        self.aliases = dict(ctx.track_aliases)
        self.hints = {lexicon.normalize_ingredient(k) or k: v for k, v in ctx.appearance_hints.items()}

        # ---- observations
        self.visual: dict[str, VisualRecord] = {}
        self.intervals: list[tuple[int, int, str]] = []
        self.by_family: dict[str, set[str]] = defaultdict(set)
        self.by_ingredient_visual: dict[str, set[str]] = defaultdict(set)
        self.by_ingredient_speech: dict[str, set[str]] = defaultdict(set)
        self.by_appearance: dict[str, set[str]] = defaultdict(set)
        self.raw_descriptions: dict[str, str] = {}
        self.by_tool: dict[str, set[str]] = defaultdict(set)
        self.by_source: dict[str, set[str]] = defaultdict(set)
        self.by_destination: dict[str, set[str]] = defaultdict(set)
        self.by_mixture: dict[str, set[str]] = defaultdict(set)
        self.by_stage: dict[str, set[str]] = defaultdict(set)
        self.by_state_change: set[str] = set()
        self.replays: set[str] = set()
        for obs in self.timeline.observations.values():
            self._add_observation(obs)
        self.intervals.sort()
        self._starts = [s for s, _, _ in self.intervals]

        # ---- context hypotheses
        self.hypotheses: dict[tuple[str, str], list[ContextHypothesis]] = defaultdict(list)
        for h in ctx.hypotheses:
            if h.status != "retired":
                self.hypotheses[(h.subject_id, h.attribute)].append(h)
        for (sid, attr), hyps in self.hypotheses.items():
            if attr == "stage" and sid in self.visual:
                for h in hyps:
                    self.by_stage[h.value].add(sid)
        for obs in self.timeline.observations.values():
            if obs.phase and not self.hypotheses.get((obs.id, "stage")):
                h = ContextHypothesis(
                    subject_id=obs.id,
                    attribute="stage",
                    value=obs.phase,
                    assumption_id=f"A:stage:{obs.id}",
                    origin_ids=[f"phase:{obs.id}"],
                )
                self.hypotheses[(obs.id, "stage")].append(h)
                self.by_stage[obs.phase].add(obs.id)
        self.bindings: dict[str, list] = defaultdict(list)  # track -> bindings
        self.by_source_binding: dict[str, set[str]] = defaultdict(set)  # ingredient -> obs ids
        for b in ctx.track_bindings:
            track = self.canon(b.track)
            ing = lexicon.normalize_ingredient(b.ingredient) or b.ingredient
            self.bindings[track].append((ing, b))
            for oid in self.by_source.get(track, ()):
                self.by_source_binding[ing].add(oid)
        self.mixtures = {
            self.canon(k): [lexicon.normalize_ingredient(x) or x for x in v] for k, v in ctx.mixtures.items()
        }
        for track, comps in self.mixtures.items():
            for comp in comps:
                self.by_mixture[comp].update(self.by_source.get(track, set()))

        # ---- claims
        self.claim_records: dict[str, ClaimRecord] = {}
        self.claims_by_ingredient: dict[str, set[str]] = defaultdict(set)
        self.claims_by_family: dict[str, set[str]] = defaultdict(set)
        speech_to_claims: dict[str, set[str]] = defaultdict(set)
        for c in claims:
            for s in c.sources:
                speech_to_claims[s.evidence_id].add(c.id)
        for c in claims:
            rec = self._claim_record(c, speech_to_claims)
            self.claim_records[c.id] = rec
            for ing in rec.ingredients:
                self.claims_by_ingredient[ing].add(c.id)
            if rec.family:
                self.claims_by_family[rec.family].add(c.id)
        self.pending: dict[str, PendingIntention] = {}
        for rec in self.claim_records.values():
            c = rec.claim
            future = (
                c.modality in {Modality.announced, Modality.intended}
                or InteractionRole.future_intention in c.interactions
            )
            if future and c.context not in NON_EXECUTION_CONTEXTS:
                self.pending[c.id] = PendingIntention(
                    claim_id=c.id,
                    proposed_action=c.predicate,
                    ingredients=rec.ingredients,
                    expected_destination=rec.destination,
                )

    # ------------------------------------------------------------------ build helpers

    @property
    def context(self) -> ContextSnapshot:
        return self.snapshots[-1]

    def canon(self, track: str | None) -> str | None:
        if track is None:
            return None
        seen = set()
        while track in self.aliases and track not in seen:
            seen.add(track)
            track = self.aliases[track]
        return track

    def _add_observation(self, obs: ObservationEvidence) -> None:
        fam = lexicon.action_family(obs.action_hint)
        if obs.editorial_role == "ingredient_display" and fam is None:
            fam = "point"
        labels = {lexicon.normalize_ingredient(x) or x for x in obs.ingredient_candidates}
        visual_labels = set() if obs.speech_assisted else labels
        speech_labels = labels if obs.speech_assisted else set()
        roots = {f"frame:{f.frame_id}" for f in obs.support} or {obs.id}
        rec = VisualRecord(
            obs=obs,
            family=fam,
            source=self.canon(obs.source_track),
            target=self.canon(obs.target_track),
            tool=self.canon(obs.tool_track),
            description=obs.material_description,
            visual_labels=visual_labels,
            speech_labels=speech_labels,
            roots=roots,
            is_replay=obs.editorial_role in REPLAY_ROLES,
            source_visible=_source_visible(obs),
        )
        self.visual[obs.id] = rec
        self.intervals.append((obs.start_ms, obs.end_ms, obs.id))
        if fam:
            self.by_family[fam].add(obs.id)
        for lab in visual_labels:
            self.by_ingredient_visual[lab].add(obs.id)
        for lab in speech_labels:
            self.by_ingredient_speech[lab].add(obs.id)
        if obs.material_description:
            self.raw_descriptions[obs.id] = obs.material_description
            for tok in lexicon.tokens(obs.material_description):
                self.by_appearance[tok].add(obs.id)
        for track, idx in (
            (rec.tool, self.by_tool),
            (rec.source, self.by_source),
            (rec.target, self.by_destination),
        ):
            if track:
                idx[track].add(obs.id)
        if obs.state_description or fam in {"heat", "mix", "squeeze", "rest"}:
            self.by_state_change.add(obs.id)
        if rec.is_replay:
            self.replays.add(obs.id)

    def _claim_record(self, c: Claim, speech_to_claims: dict[str, set[str]]) -> ClaimRecord:
        ings, raw = [], []
        dest = tool = None
        dest_assumption = None
        for a in c.arguments:
            if a.role == "ingredient":
                raw.append(a.text)
                ing = lexicon.normalize_ingredient(a.normalized or a.text)
                if ing:
                    ings.append(ing)
            elif a.role in {"destination", "container"} and a.ref and dest is None:
                dest = self.canon(a.ref)
            elif a.role == "tool":
                tool = self.canon(a.ref) if a.ref else None
        if dest is None:
            vessel = self.hypotheses.get((c.id, "vessel"))
            if vessel:
                dest = self.canon(vessel[0].value)
                dest_assumption = vessel[0].assumption_id
        stage = (self.hypotheses.get((c.id, "stage")) or [None])[0]
        co: set[str] = set()
        for s in c.sources:
            for other in speech_to_claims.get(s.evidence_id, ()):
                if other != c.id:
                    for a in self.claims[other].arguments:
                        if a.role == "ingredient":
                            n = lexicon.normalize_ingredient(a.normalized or a.text)
                            if n and n not in ings:
                                co.add(n)
        roots: set[str] = set()
        for s in c.sources:
            roots |= self.roots(s.evidence_id)
        executable = (
            c.context not in NON_EXECUTION_CONTEXTS
            and c.modality not in NON_EXECUTION_MODALITIES
            and c.kind not in {ClaimKind.prohibition}
        )
        family = lexicon.action_family(c.predicate) or lexicon.action_family(c.translation_en)
        if family not in lexicon.ACTION_FAMILIES:
            family = None
        if family is None and ings and c.kind in {ClaimKind.action_mention, ClaimKind.instruction}:
            family = "transfer"  # an ingredient named in an action mention without a usable verb
        return ClaimRecord(
            claim=c,
            family=family,
            ingredients=ings,
            raw_ingredients=raw,
            destination=dest,
            destination_assumption=dest_assumption,
            tool=tool,
            stage=stage,
            interval=self.timeline.disclosure_interval(c),
            co_mentioned=co,
            roots=roots,
            executable=executable,
        )

    # ------------------------------------------------------------------ queries

    def overlapping(self, start_ms: int, end_ms: int) -> list[str]:
        hi = bisect.bisect_left(self._starts, end_ms)
        return [oid for s, e, oid in self.intervals[:hi] if e > start_ms]

    def near(self, start_ms: int, end_ms: int, window_ms: int) -> list[str]:
        return self.overlapping(max(0, start_ms - window_ms), end_ms + window_ms)

    def appearance_candidates(self, ingredient: str) -> dict[str, str]:
        words = lexicon.appearance_words(ingredient, self.hints)
        ids: set[str] = set()
        for w in words:
            ids |= self.by_appearance.get(w, set())
        out = {}
        for oid in ids:
            m = lexicon.appearance_match(ingredient, self.raw_descriptions.get(oid), self.hints)
            if m in {"compatible", "weak"}:
                out[oid] = m
        return out

    def appearance(self, ingredient: str, obs_id: str) -> str:
        return lexicon.appearance_match(ingredient, self.raw_descriptions.get(obs_id), self.hints)

    def roots(self, evidence_id: str) -> set[str]:
        """Provenance roots: copies of one utterance (subtitle, translation) share its root."""
        tl = self.timeline
        if evidence_id in tl.speech:
            return {evidence_id}
        if evidence_id in tl.displayed:
            d = tl.displayed[evidence_id]
            if d.derived_from_speech or d.text_kind == "subtitle":
                overl = [s.id for s in tl.speech.values() if s.start_ms < d.end_ms and s.end_ms > d.start_ms]
                return set(overl) or {evidence_id}
            return {f"frame:{f}" for f in d.frame_ids} or {evidence_id}
        if evidence_id in self.visual:
            return set(self.visual[evidence_id].roots)
        if evidence_id in self.claims:
            out: set[str] = set()
            for s in self.claims[evidence_id].sources:
                out |= self.roots(s.evidence_id)
            return out
        return {evidence_id}

    def binding_for(self, track: str | None) -> list[tuple[str, object]]:
        return self.bindings.get(track or "", [])

    # ------------------------------------------------------------------ stage cues

    def stage_labels(self, obs_id: str) -> list[ContextHypothesis]:
        return list(self.hypotheses.get((obs_id, "stage"), []))

    def landmark_stages(self, obs_id: str) -> tuple[set[str], set[str], list[str]]:
        """Stages allowed and excluded for ``obs_id`` by landmarks; returns (allowed, excluded, ids)."""
        rec = self.visual[obs_id]
        excluded: set[str] = set()
        used: list[str] = []
        for lm in self.context.landmarks:
            anchor = self.visual.get(lm.observation_id)
            if anchor is None or anchor.id == obs_id:
                continue
            # a landmark splits stages: those wholly before it and those wholly after it
            if rec.obs.end_ms <= anchor.obs.start_ms:
                bad = set(lm.stages_after) - set(lm.stages_before)
            elif rec.obs.start_ms >= anchor.obs.end_ms:
                bad = set(lm.stages_before) - set(lm.stages_after)
            else:
                continue
            if rec.is_replay or self.timeline.gaps_between(
                rec.obs.start_ms, anchor.obs.start_ms, ("possible_replay",)
            ):
                continue
            used.append(lm.observation_id)
            excluded |= bad
        if not used:
            return set(), set(), []
        return self.known_stages() - excluded, excluded, used

    def known_stages(self) -> set[str]:
        """Stage vocabulary that landmarks can speak about."""
        out: set[str] = set()
        for lm in self.context.landmarks:
            out |= set(lm.stages_before) | set(lm.stages_after)
        return out

    def stage_cues(
        self, obs_id: str, claim: ClaimRecord | None = None, neighbour_window_ms: int = 6000
    ) -> list[StageCue]:
        cues: list[StageCue] = []
        for h in self.stage_labels(obs_id):
            origins = frozenset(h.origin_ids or [h.assumption_id])
            cues.append(StageCue(h.value, "label", origins, h.assumption_id))
        if claim is not None and claim.stage is not None and claim.co_mentioned:
            rec = self.visual[obs_id]
            for nid in self.near(rec.obs.start_ms, rec.obs.end_ms, neighbour_window_ms):
                if nid == obs_id:
                    continue
                n = self.visual[nid]
                if n.family != "transfer" or n.target != rec.target or n.is_replay:
                    continue
                for ing in claim.co_mentioned:
                    hits = ing in n.visual_labels or self.appearance(ing, nid) == "compatible"
                    lookalike = any(
                        self.appearance(q, nid) in {"compatible", "weak"} for q in claim.ingredients
                    )
                    if hits and not lookalike:
                        cues.append(
                            StageCue(
                                claim.stage.value, "neighbour", frozenset({f"obs:{nid}"}), basis=(nid, ing)
                            )
                        )
                        break
        return cues

    def grounded_stage(
        self, obs_id: str, claim: ClaimRecord | None = None
    ) -> tuple[str | None, str, list[StageCue]]:
        """Return (stage, state, cues). ``state`` is grounded, disputed, provisional or none.

        Labels and neighbour cues support one stage; a landmark supports every stage it allows and
        contradicts the stages it excludes. A stage is grounded when cues with at least two disjoint
        origins support it, no independent cue contradicts it, and no other stage does as well.
        Labels copied from one origin count once.
        """
        cues = self.stage_cues(obs_id, claim)
        allowed, excluded, used = self.landmark_stages(obs_id)
        lm = frozenset(f"obs:{u}" for u in used)
        if used:
            cues.append(StageCue("/".join(sorted(allowed)) or "-", "landmark", lm, basis=tuple(used)))
        values = {c.value for c in cues if c.kind != "landmark"}
        if claim is not None and claim.stage is not None:
            values.add(claim.stage.value)
        if not values or not (cues):
            return None, "none", cues
        support: dict[str, list[frozenset[str]]] = {}
        for v in values:
            groups: list[frozenset[str]] = []
            for c in cues:
                if c.kind != "landmark" and c.value == v and not any(c.origins & g for g in groups):
                    groups.append(c.origins)
            if used and v in allowed and not any(lm & g for g in groups):
                groups.append(lm)
            support[v] = groups
        eligible = sorted(((len(g), v) for v, g in support.items() if v not in excluded), reverse=True)
        asserted = {c.value for c in cues if c.kind != "landmark"}
        if eligible:
            top_n, top_v = eligible[0]
            runner = eligible[1][0] if len(eligible) > 1 else 0
            if top_n >= 2 and top_n > runner:
                return top_v, "grounded", cues
        if (asserted & excluded) or len(asserted) > 1:
            return None, "disputed", cues
        if eligible and eligible[0][0] >= 1 and asserted:
            return eligible[0][1], "provisional", cues
        return None, "none", cues

    def disputed_assumptions(self) -> set[str]:
        """Context assumptions already challenged, plus stage labels that landmarks contradict."""
        out = {a.id for a in self.context.assumptions if a.status == "challenged"}
        for (sid, attr), hyps in self.hypotheses.items():
            for h in hyps:
                if h.status == "challenged":
                    out.add(h.assumption_id)
                if attr == "stage" and sid in self.visual:
                    _allowed, excluded, _ = self.landmark_stages(sid)
                    if h.value in excluded:
                        out.add(h.assumption_id)
        return out

    # ------------------------------------------------------------------ snapshots

    def revise_context(self, assumption_updates: dict[str, str], reason: str) -> ContextSnapshot:
        """Append a new context version with updated assumption statuses; never edits in place."""
        cur = self.context
        known = {a.id: a for a in cur.assumptions}
        for (_sid, _attr), hyps in self.hypotheses.items():
            for h in hyps:
                known.setdefault(
                    h.assumption_id,
                    Assumption(
                        id=h.assumption_id,
                        proposition=f"{h.subject_id} {h.attribute} = {h.value}",
                        origin=",".join(h.origin_ids) or "context",
                        status=h.status,
                    ),
                )
        new_assumptions = []
        for aid, a in known.items():
            if aid in assumption_updates and assumption_updates[aid] != a.status:
                a = a.model_copy(update={"status": assumption_updates[aid], "version": a.version + 1})
            new_assumptions.append(a)
        snap = cur.model_copy(
            update={
                "id": f"{cur.id.split(':v')[0]}:v{cur.version + 1}",
                "version": cur.version + 1,
                "parent_id": cur.id,
                "assumptions": new_assumptions,
            }
        )
        self.snapshots.append(snap)
        return snap

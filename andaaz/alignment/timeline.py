"""Media time, disclosure time and cooking time (plan section 20.1).

- *Media time* is the recording-relative half-open millisecond interval of a piece of evidence.
- *Disclosure time* is where the words are: a claim keeps its speech interval even when the chosen
  demonstration is elsewhere.
- *Cooking time* is supported order and dependency, never edited runtime.

Temporal features are computed per (speech, visual) pair: signed start difference
(visual start minus speech start; negative means the visual starts first), overlap and gap
distance, with an explicit boundary uncertainty. There is deliberately no narration offset and no
clock-drift estimate from narrated ingredient additions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from andaaz.schemas import (
    Claim,
    DisplayedTextEvidence,
    GapEvidence,
    ObservationEvidence,
    RecordingInput,
    SpeechEvidence,
)

# Boundary uncertainty defaults (ms). Segment-level ASR is coarser than word timings; discovery
# passes sample sparsely; inspected and hand-labelled intervals are tighter.
SPEECH_SEGMENT_UNCERTAINTY_MS = 300
SPEECH_WORD_UNCERTAINTY_MS = 100
VISUAL_UNCERTAINTY_MS = {"visual_discovery": 1000, "inspection": 200, "manual_fixture": 200}


def speech_uncertainty_ms(span: SpeechEvidence) -> int:
    return SPEECH_WORD_UNCERTAINTY_MS if span.words else SPEECH_SEGMENT_UNCERTAINTY_MS


def visual_uncertainty_ms(obs: ObservationEvidence) -> int:
    """Boundary uncertainty from how the interval was found; frame-backed bounds are tighter."""
    base = VISUAL_UNCERTAINTY_MS.get(obs.origin, 500)
    if obs.support:
        pts = [f.pts_ms for f in obs.support]
        # distance from the labelled bounds to the nearest supporting frame
        edge = max(min(pts) - obs.start_ms, obs.end_ms - max(pts), 0)
        return max(min(base, 500), min(edge, 2000))
    return base


@dataclass(frozen=True)
class TemporalFeatures:
    speech_start_ms: int
    speech_end_ms: int
    visual_start_ms: int
    visual_end_ms: int
    signed_start_diff_ms: int  # visual start - speech start
    overlap_ms: int
    gap_ms: int  # 0 when the intervals overlap
    uncertainty_ms: int

    @property
    def direction(self) -> Literal["visual_first", "speech_first", "simultaneous"]:
        if abs(self.signed_start_diff_ms) <= self.uncertainty_ms:
            return "simultaneous"
        return "visual_first" if self.signed_start_diff_ms < 0 else "speech_first"

    @property
    def signed_start_diff_bounds(self) -> tuple[int, int]:
        return (
            self.signed_start_diff_ms - self.uncertainty_ms,
            self.signed_start_diff_ms + self.uncertainty_ms,
        )

    def overlaps_within_uncertainty(self) -> bool:
        return self.overlap_ms > 0 or self.gap_ms <= self.uncertainty_ms


def pair_features(
    speech: tuple[int, int],
    visual: tuple[int, int],
    *,
    speech_unc: int = SPEECH_SEGMENT_UNCERTAINTY_MS,
    visual_unc: int = 200,
) -> TemporalFeatures:
    s0, s1 = speech
    v0, v1 = visual
    overlap = max(0, min(s1, v1) - max(s0, v0))
    gap = 0 if overlap > 0 else max(v0 - s1, s0 - v1, 0)
    return TemporalFeatures(s0, s1, v0, v1, v0 - s0, overlap, gap, speech_unc + visual_unc)


@dataclass
class Timeline:
    """Media intervals for every evidence item plus disclosure intervals for claims."""

    recording: RecordingInput
    speech: dict[str, SpeechEvidence] = field(default_factory=dict)
    observations: dict[str, ObservationEvidence] = field(default_factory=dict)
    displayed: dict[str, DisplayedTextEvidence] = field(default_factory=dict)
    gaps: dict[str, GapEvidence] = field(default_factory=dict)

    @classmethod
    def build(cls, recording: RecordingInput) -> Timeline:
        tl = cls(recording)
        for ev in recording.evidence:
            if isinstance(ev, SpeechEvidence):
                tl.speech[ev.id] = ev
            elif isinstance(ev, ObservationEvidence):
                tl.observations[ev.id] = ev
            elif isinstance(ev, DisplayedTextEvidence):
                tl.displayed[ev.id] = ev
            elif isinstance(ev, GapEvidence):
                tl.gaps[ev.id] = ev
        return tl

    # -- disclosure time ---------------------------------------------------------------

    def claim_speech_ids(self, claim: Claim) -> list[str]:
        return [s.evidence_id for s in claim.sources if s.evidence_id in self.speech]

    def disclosure_interval(self, claim: Claim) -> tuple[int, int] | None:
        """Union of the claim's speech spans. Never replaced by inferred execution time."""
        spans = [self.speech[i] for i in self.claim_speech_ids(claim)]
        if not spans:
            return None
        return (min(s.start_ms for s in spans), max(s.end_ms for s in spans))

    def claim_uncertainty_ms(self, claim: Claim) -> int:
        spans = [self.speech[i] for i in self.claim_speech_ids(claim)]
        return max((speech_uncertainty_ms(s) for s in spans), default=SPEECH_SEGMENT_UNCERTAINTY_MS)

    def features(self, claim: Claim, obs: ObservationEvidence) -> TemporalFeatures | None:
        interval = self.disclosure_interval(claim)
        if interval is None:
            return None
        return pair_features(
            interval,
            (obs.start_ms, obs.end_ms),
            speech_unc=self.claim_uncertainty_ms(claim),
            visual_unc=visual_uncertainty_ms(obs),
        )

    # -- media and cooking time --------------------------------------------------------

    def gaps_between(
        self, a_ms: int, b_ms: int, kinds: tuple[str, ...] = ("cut", "missing_video", "unavailable")
    ) -> list[GapEvidence]:
        lo, hi = min(a_ms, b_ms), max(a_ms, b_ms)
        return [g for g in self.gaps.values() if g.gap_kind in kinds and g.start_ms < hi and g.end_ms > lo]

    def gaps_overlapping(self, start_ms: int, end_ms: int) -> list[GapEvidence]:
        return [g for g in self.gaps.values() if g.start_ms < end_ms and g.end_ms > start_ms]

    def elapsed(self, a_ms: int, b_ms: int) -> ElapsedTime:
        """Media elapsed time between two points. A cut makes the cooking duration unknown."""
        cuts = self.gaps_between(a_ms, b_ms)
        return ElapsedTime(
            media_ms=abs(b_ms - a_ms), cooking_duration_known=not cuts, cut_ids=[g.id for g in cuts]
        )

    def cooking_order(
        self, a_id: str, b_id: str, supported_order: list[tuple[str, str]] | None = None
    ) -> str:
        """Relative cooking order of two observations: before / after / unknown.

        Supported ordering edges win. Otherwise uninterrupted media order is used; a cut or
        possible replay between them leaves the order unknown.
        """
        for x, y in supported_order or []:
            if (x, y) == (a_id, b_id):
                return "before"
            if (x, y) == (b_id, a_id):
                return "after"
        a, b = self.observations.get(a_id), self.observations.get(b_id)
        if a is None or b is None:
            return "unknown"
        replay = {"replay", "recap", "preview", "outcome_illustration"}
        if a.editorial_role in replay or b.editorial_role in replay:
            return "unknown"
        if self.gaps_between(a.start_ms, b.start_ms, ("cut", "possible_replay")):
            return "unknown"
        if a.end_ms <= b.start_ms:
            return "before"
        if b.end_ms <= a.start_ms:
            return "after"
        return "unknown"


@dataclass(frozen=True)
class ElapsedTime:
    media_ms: int
    cooking_duration_known: bool
    cut_ids: list[str]


# ---------------------------------------------------------------------------
# Chunk mapping (ASR / inspection chunks back to source time)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChunkSpan:
    chunk_id: str
    chunk_offset_ms: int
    start_ms: int  # chunk-relative
    end_ms: int
    text: str


def map_chunk_spans(spans: list[ChunkSpan], *, dedupe_tolerance_ms: int = 250) -> list[dict]:
    """Map chunk-relative spans to source time and drop duplicates from chunk overlaps.

    Two spans are duplicates when their text matches and their source intervals agree within the
    tolerance. Each output keeps the originating chunk IDs and offsets for audit.
    """
    mapped: list[dict] = []
    for sp in sorted(spans, key=lambda s: (s.chunk_offset_ms + s.start_ms, s.chunk_id)):
        src = (sp.chunk_offset_ms + sp.start_ms, sp.chunk_offset_ms + sp.end_ms)
        for m in mapped:
            if (
                m["text"].strip().lower() == sp.text.strip().lower()
                and abs(m["start_ms"] - src[0]) <= dedupe_tolerance_ms
                and abs(m["end_ms"] - src[1]) <= dedupe_tolerance_ms
            ):
                m["chunks"].append({"chunk_id": sp.chunk_id, "offset_ms": sp.chunk_offset_ms})
                break
        else:
            mapped.append(
                {
                    "start_ms": src[0],
                    "end_ms": src[1],
                    "text": sp.text,
                    "chunks": [{"chunk_id": sp.chunk_id, "offset_ms": sp.chunk_offset_ms}],
                }
            )
    return mapped


# ---------------------------------------------------------------------------
# Stream clock assessment (section 20.1): never from narrated additions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SyncAnchor:
    """A pair of times for one physical event heard and seen (clap, lid whistle, knock)."""

    audio_ms: int
    video_ms: int
    kind: Literal["audible_visible_event", "container_metadata", "narrated_action"]
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClockAssessment:
    status: Literal["no_correction", "constant_offset", "clock_uncertain"]
    offset_ms: int | None
    residual_ms: int | None
    anchors_used: int
    rejected_anchors: int
    reason: str


def assess_stream_clock(
    anchors: list[SyncAnchor], *, min_anchors: int = 3, tolerance_ms: int = 80
) -> ClockAssessment:
    """Detect a genuine audio/video stream offset from physical anchors only.

    Narrated ingredient additions are rejected as anchors: an edited voiceover can lead and lag in
    the same minute, so speech-to-action lags say nothing about the stream clock.
    """
    usable = [a for a in anchors if a.kind != "narrated_action"]
    rejected = len(anchors) - len(usable)
    if len(usable) < min_anchors:
        return ClockAssessment(
            "clock_uncertain",
            None,
            None,
            len(usable),
            rejected,
            f"need >= {min_anchors} audible+visible anchors, have {len(usable)}",
        )
    diffs = sorted(a.video_ms - a.audio_ms for a in usable)
    median = diffs[len(diffs) // 2]
    residual = max(abs(d - median) for d in diffs)
    if residual > tolerance_ms:
        return ClockAssessment(
            "clock_uncertain",
            None,
            residual,
            len(usable),
            rejected,
            "anchors disagree: drift, cuts or discontinuity; no global correction",
        )
    if abs(median) <= tolerance_ms:
        return ClockAssessment("no_correction", 0, residual, len(usable), rejected, "streams agree")
    return ClockAssessment(
        "constant_offset",
        median,
        residual,
        len(usable),
        rejected,
        "consistent offset across physical anchors",
    )

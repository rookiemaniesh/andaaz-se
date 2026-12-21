"""Shared contracts for every Andaaz Se stage.

All times are recording-relative integer milliseconds, start inclusive, end exclusive.
Quantities use Decimal. External inputs (fixtures, model output) must supply JSON numbers;
strings are accepted only when validating our own persisted artifacts
(``model_validate(..., context={"trusted_artifact": True})``).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Any, Generic, Literal, TypeVar, Union

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    ValidationInfo,
    WrapValidator,
    model_validator,
)

SCHEMA_VERSION = "1.0"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, use_enum_values=False)


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------


def _decimal_in(value: Any, handler: Any, info: ValidationInfo) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("boolean is not a number")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        result = Decimal(repr(value))
    elif isinstance(value, str):
        trusted = bool(info.context and info.context.get("trusted_artifact"))
        if not trusted:
            raise ValueError("numeric fields must be JSON numbers, not strings")
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"invalid decimal string {value!r}") from exc
    else:
        raise ValueError(f"expected a number, got {type(value).__name__}")
    if not result.is_finite():
        raise ValueError("number must be finite")
    return result


def _nonneg(value: Decimal) -> Decimal:
    if value < 0:
        raise ValueError("number must be non-negative")
    return value


Dec = Annotated[
    Decimal,
    WrapValidator(_decimal_in),
    PlainSerializer(lambda d: format(d, "f"), return_type=str, when_used="json"),
]
NonNegDec = Annotated[Dec, AfterValidator(_nonneg)]
Ms = Annotated[int, Field(ge=0, strict=True)]
Id = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.:\-/]+$")]


class Interval(Strict):
    start_ms: Ms
    end_ms: Ms

    @model_validator(mode="after")
    def _check_range(self) -> Interval:
        if self.end_ms <= self.start_ms:
            raise ValueError(f"end_ms ({self.end_ms}) must be greater than start_ms ({self.start_ms})")
        return self


# ---------------------------------------------------------------------------
# Envelope, diagnostics, artifacts
# ---------------------------------------------------------------------------


class Stage(StrEnum):
    ingest = "ingest"
    transcribe = "transcribe"
    frame_index = "frame_index"
    discovery = "discovery"
    extraction = "extraction"
    requests = "requests"
    inspection = "inspection"
    retrieval = "retrieval"
    verification = "verification"
    resolution = "resolution"
    replay = "replay"
    validation = "validation"
    render = "render"
    evaluation = "evaluation"


class Envelope(Strict):
    schema_version: str = SCHEMA_VERSION
    recording_id: Id
    run_id: Id
    stage: Stage
    artifact_id: Id
    input_artifact_ids: list[Id] = []
    content_hashes: dict[str, str] = {}
    model_id: str | None = None
    prompt_version: str | None = None
    created_at: str | None = None


class Severity(StrEnum):
    error = "error"
    warning = "warning"
    info = "info"


class Diagnostic(Strict):
    code: str
    severity: Severity = Severity.error
    message: str
    ids: list[str] = []
    stage: Stage | None = None


T = TypeVar("T")


class Artifact(BaseModel, Generic[T]):
    """Persisted stage output: envelope plus a typed payload."""

    model_config = ConfigDict(extra="forbid")
    envelope: Envelope
    payload: T
    diagnostics: list[Diagnostic] = []


class ModelRun(Strict):
    stage: Stage
    model_id: str
    prompt_version: str | None = None
    calls: int = 0
    retries: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None
    failures: list[str] = []


# ---------------------------------------------------------------------------
# Evidence (section 4, 13.3, 27.2)
# ---------------------------------------------------------------------------


class Visibility(StrEnum):
    clear = "clear"
    partial = "partial"
    occluded = "occluded"
    unavailable = "unavailable"
    unknown = "unknown"


class AsrAlternative(Strict):
    text: str
    score: float | None = None


class Word(Strict):
    text: str
    start_ms: Ms
    end_ms: Ms
    confidence: float | None = None
    language: str | None = None


class SpeechEvidence(Interval):
    kind: Literal["speech"] = "speech"
    id: Id
    text: str
    speaker: str | None = None
    language: str | None = None
    words: list[Word] = []
    asr_alternatives: list[AsrAlternative] = []
    translation_en: str | None = None
    transcript_version: str | None = None
    confidence: float | None = None


class FrameSupport(Strict):
    frame_id: Id
    pts_ms: Ms
    claim: str


class Measurement(Strict):
    method: str | None = None
    capacity_ml: NonNegDec | None = None
    mass_g: NonNegDec | None = None
    volume_ml: NonNegDec | None = None
    fill_level: Literal["level", "heaped", "partial", "uncertain"] | None = None
    readout: str | None = None
    calibration_refs: list[Id] = []


class Crop(Strict):
    parent_frame_id: Id
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class ObservationEvidence(Interval):
    kind: Literal["observation"] = "observation"
    id: Id
    origin: Literal["visual_discovery", "inspection", "manual_fixture"] = "manual_fixture"
    request_ids: list[Id] = []
    source_ref: str | None = None
    scene_id: Id | None = None
    action_hint: str | None = None
    phase: str | None = None
    source_track: str | None = None
    target_track: str | None = None
    tool_track: str | None = None
    material_description: str | None = None
    ingredient_candidates: list[str] = []
    count: int | None = Field(default=None, ge=0)
    possible_count: int | None = Field(default=None, ge=0)
    count_unit: str | None = None
    measurement: Measurement | None = None
    state_description: str | None = None
    editorial_role: (
        Literal[
            "current_action",
            "preview",
            "alternate_view",
            "replay",
            "recap",
            "outcome_illustration",
            "ingredient_display",
            "recipe_card",
            "unrelated",
            "unknown",
        ]
        | None
    ) = None
    visibility: Visibility = Visibility.unknown
    support: list[FrameSupport] = []
    limitations: list[str] = []
    speech_assisted: bool = False
    model_id: str | None = None
    prompt_version: str | None = None


class BBox(Strict):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class DisplayedTextEvidence(Interval):
    kind: Literal["displayed_text"] = "displayed_text"
    id: Id
    text: str
    language: str | None = None
    script: str | None = None
    frame_ids: list[Id] = []
    region: BBox | None = None
    panel: str | None = None
    heading: str | None = None
    text_kind: Literal[
        "ingredient_declaration", "package_marking", "subtitle", "end_card", "title", "other"
    ] = "other"
    normalized_ingredient: str | None = None
    quantity: Quantity | None = None
    derived_from_speech: bool = False
    model_id: str | None = None


class GapEvidence(Interval):
    kind: Literal["gap"] = "gap"
    id: Id
    gap_kind: Literal[
        "cut",
        "occlusion",
        "missing_audio",
        "missing_video",
        "blur",
        "steam",
        "exposure",
        "camera_motion",
        "possible_replay",
        "unavailable",
    ]
    affects: Literal["audio", "video", "both"] = "video"
    note: str | None = None


Evidence = Annotated[
    Union[SpeechEvidence, ObservationEvidence, DisplayedTextEvidence, GapEvidence],
    Field(discriminator="kind"),
]


class RecordingInput(Strict):
    """Input to the understanding engine: every modality as immutable evidence."""

    schema_version: str = SCHEMA_VERSION
    recording_id: Id
    title: str | None = None
    language_hint: str | None = None
    duration_ms: Ms | None = None
    media_ref: str | None = None
    evidence: list[Evidence]


# ---------------------------------------------------------------------------
# Quantities (section 7, 14.3)
# ---------------------------------------------------------------------------


class QuantityRole(StrEnum):
    starting_stock = "starting_stock"
    refill = "refill"
    use = "use"
    reserve = "reserve"
    release = "release"
    remaining = "remaining"
    total_used = "total_used"
    declared_total = "declared_total"
    habit = "habit"
    other = "other"
    unknown = "unknown"


class _Q(Strict):
    sources: list[Id] = []


class QExact(_Q):
    kind: Literal["exact"] = "exact"
    value: NonNegDec
    unit: str


class QApprox(_Q):
    kind: Literal["approximate"] = "approximate"
    value: NonNegDec
    unit: str
    qualifier: str | None = None


class QInterval(_Q):
    kind: Literal["interval"] = "interval"
    low: NonNegDec
    high: NonNegDec
    unit: str

    @model_validator(mode="after")
    def _ordered(self) -> QInterval:
        if self.high < self.low:
            raise ValueError("interval high must be >= low")
        return self


class QLowerBound(_Q):
    kind: Literal["lower_bound"] = "lower_bound"
    value: NonNegDec
    unit: str


class QUpperBound(_Q):
    kind: Literal["upper_bound"] = "upper_bound"
    value: NonNegDec
    unit: str


class QHouseholdCount(_Q):
    kind: Literal["household_count"] = "household_count"
    value: NonNegDec
    unit: str  # spoonful, katori, glass, pinch, fistful, ladle, cup...
    tool_ref: str | None = None
    fill: Literal["level", "heaped", "partial", "unknown"] | None = None
    qualifier: str | None = None
    verified_capacity: QExact | None = None  # only with calibration evidence


class QQualitative(_Q):
    kind: Literal["qualitative"] = "qualitative"
    phrase: str  # "thoda sa", "a little"


class QCondition(_Q):
    kind: Literal["condition"] = "condition"
    condition: str  # "until the carrots are submerged"
    target_ref: str | None = None


class QUnknown(_Q):
    kind: Literal["unknown"] = "unknown"
    reason: str | None = None


class QRelative(_Q):
    kind: Literal["relative"] = "relative"
    expr: QExpr


# Safe expression tree for relative amounts. Never executable strings.
class ExprQuantity(Strict):
    op: Literal["quantity"] = "quantity"
    quantity: Annotated[
        Union[QExact, QApprox, QInterval, QLowerBound, QUpperBound, QHouseholdCount],
        Field(discriminator="kind"),
    ]


class ExprRef(Strict):
    op: Literal["ref"] = "ref"
    batch_ref: Id
    version: Literal["original", "before_action", "after_action", "current"] = "original"
    action_ref: Id | None = None
    portion: Literal["free", "reserved", "total"] = "free"


class ExprRemainder(Strict):
    op: Literal["remainder"] = "remainder"
    batch_ref: Id
    before_action: Id | None = None


class ExprScale(Strict):
    op: Literal["scale"] = "scale"
    factor: NonNegDec
    operand: QExpr


class ExprAdd(Strict):
    op: Literal["add"] = "add"
    operands: list[QExpr] = Field(min_length=2)


class ExprSub(Strict):
    op: Literal["sub"] = "sub"
    left: QExpr
    right: QExpr


class ExprUnresolved(Strict):
    op: Literal["unresolved"] = "unresolved"
    note: str | None = None
    alternatives: list[QExpr] = []


QExpr = Annotated[
    Union[ExprQuantity, ExprRef, ExprRemainder, ExprScale, ExprAdd, ExprSub, ExprUnresolved],
    Field(discriminator="op"),
]

Quantity = Annotated[
    Union[
        QExact,
        QApprox,
        QInterval,
        QLowerBound,
        QUpperBound,
        QHouseholdCount,
        QQualitative,
        QCondition,
        QUnknown,
        QRelative,
    ],
    Field(discriminator="kind"),
]


class QuantityResolution(Strict):
    absolute_measurement: Literal["resolved", "unresolved", "not_applicable"] = "unresolved"
    household_measurement: Literal["resolved", "unresolved", "not_applicable"] = "unresolved"
    visual_reference: Literal["available", "unavailable", "not_applicable"] = "unavailable"
    target_condition: Literal["stated", "not_stated"] = "not_stated"
    instructional_status: Literal["actionable", "usable_with_reference", "partial", "unresolved"] = (
        "unresolved"
    )


# ---------------------------------------------------------------------------
# Claims (sections 5, 20.2, 27.3, 27.7)
# ---------------------------------------------------------------------------


class ClaimContext(StrEnum):
    current_batch = "current_batch"
    habitual = "habitual"
    hypothetical = "hypothetical"
    other_recipe = "other_recipe"
    anecdote = "anecdote"
    unclear = "unclear"


class ClaimKind(StrEnum):
    action_mention = "action_mention"
    measurement = "measurement"
    outcome = "outcome"
    condition = "condition"
    correction = "correction"
    summary = "summary"
    initial_state = "initial_state"
    inventory = "inventory"
    instruction = "instruction"
    prohibition = "prohibition"
    unknown = "unknown"


class Modality(StrEnum):
    reported_completed = "reported_completed"
    observed = "observed"
    announced = "announced"
    intended = "intended"
    optional = "optional"
    conditional = "conditional"
    negated = "negated"
    prohibited = "prohibited"
    unclear = "unclear"


class InteractionRole(StrEnum):
    immediate_gesture = "immediate_gesture"
    demonstrated_amount = "demonstrated_amount"
    current_action = "current_action"
    future_intention = "future_intention"
    retrospective_report = "retrospective_report"
    edited_narration = "edited_narration"
    repetition_or_summary = "repetition_or_summary"
    inventory_or_total = "inventory_or_total"
    state_condition = "state_condition"
    alternative_or_prohibition = "alternative_or_prohibition"
    correction = "correction"
    unclear = "unclear"


class SourceSpan(Strict):
    evidence_id: Id
    char_start: int | None = Field(default=None, ge=0)
    char_end: int | None = Field(default=None, ge=0)
    quote: str | None = None


class Referent(Strict):
    """How a referring expression ("ussi ko", "ye", "it") was resolved; never a name by itself."""

    basis: Literal["coreference", "visual", "unresolved"]
    claim_id: Id | None = None  # coreference: the claim that named the referent
    observation_id: Id | None = None  # visual: the observation that showed it
    at_ms: Ms | None = None  # the moment the cook pointed at it


class Argument(Strict):
    role: Literal[
        "ingredient", "tool", "container", "mixture", "destination", "source", "portion", "other"
    ]
    text: str
    normalized: str | None = None
    ref: Id | None = None
    referring: bool = False  # the words point at something ("उसी", "ye", "it") rather than name it
    referent: Referent | None = None
    candidates: list[str] = []


class SensoryCue(Strict):
    channel: Literal["sight", "sound", "smell", "taste", "touch", "unknown"]
    phrase: str
    interpretation: str | None = None
    status: Literal["desired", "cook_reported", "observed", "suggested_check"]
    reporter: Literal["cook", "camera", "system", "unknown"] = "cook"
    state_anchor: Id | None = None
    beginner_check: str | None = None


class Scope(Strict):
    negated: bool = False
    negation_scope: str | None = None
    condition: str | None = None
    temporal: Literal["before", "after", "during", "now", "later", "earlier", "unknown"] | None = None
    relation_target: str | None = None
    event_time_hint_ms: Ms | None = None
    applies_to: str | None = None  # e.g. "gravy only"


class ClaimUncertainty(Strict):
    missing_arguments: list[str] = []
    competing_meanings: list[str] = []
    unsupported_conversions: list[str] = []
    notes: str | None = None


class Guidance(Strict):
    status: Literal["required", "optional", "conditional", "prohibited", "comparison", "unclear"]
    purpose: str | None = None
    target_action: str | None = None
    scope: str | None = None
    condition: str | None = None
    branch_group_id: Id | None = None


class Claim(Strict):
    id: Id
    sources: list[SourceSpan] = Field(min_length=1)
    original_text: str
    translation_en: str | None = None
    context: ClaimContext
    kind: ClaimKind
    modality: Modality
    predicate: str | None = None
    arguments: list[Argument] = []
    quantity: Quantity | None = None
    quantity_role: QuantityRole | None = None
    scope: Scope = Scope()
    cue: SensoryCue | None = None
    guidance: Guidance | None = None
    interactions: list[InteractionRole] = []
    corrects: Id | None = None
    correction_field: str | None = None
    uncertainty: ClaimUncertainty = ClaimUncertainty()


class VisualQuestion(Strict):
    """A question Pass 1 raises for visual inspection (section 12.3)."""

    id: Id
    claim_ids: list[Id] = Field(min_length=1)
    trigger: str
    questions: list[str] = Field(min_length=1)
    priority: Literal["recipe_critical", "important", "coverage", "cosmetic"] = "important"


class ClaimSet(Strict):
    claims: list[Claim]
    # Minority readings are hints, never executable claims.
    preparation_candidates: dict[Id, str] = {}
    questions: list[VisualQuestion] = []
    failed_spans: list[Id] = []


# ---------------------------------------------------------------------------
# Media manifest and frame index (section 12.1, 13.3)
# ---------------------------------------------------------------------------


class StreamInfo(Strict):
    index: int
    codec_type: Literal["video", "audio", "subtitle", "data", "other"]
    codec_name: str | None = None
    time_base: str | None = None
    start_pts: int | None = None
    duration_ms: Ms | None = None
    width: int | None = None
    height: int | None = None
    rotation: int = 0
    avg_fps: float | None = None
    variable_frame_rate: bool | None = None


class SourceManifest(Strict):
    recording_id: Id
    original_ref: str
    content_sha256: str
    working_ref: str | None = None
    duration_ms: Ms
    has_audio: bool
    has_video: bool = True
    origin_offset_ms: int = 0
    display_width: int | None = None
    display_height: int | None = None
    rotation: int = 0
    streams: list[StreamInfo] = []


class FrameRef(Strict):
    frame_id: Id
    stream_index: int = 0
    pts: int | None = None
    time_base: str | None = None
    pts_ms: Ms
    requested_ms: Ms | None = None
    scene_id: Id | None = None
    ref: str | None = None  # local path or s3 key of the stored image
    width: int | None = None
    height: int | None = None
    crop: Crop | None = None
    quality: list[str] = []
    duplicate_of: Id | None = None


class SceneSegment(Interval):
    scene_id: Id
    boundary_kind: Literal["start", "cut", "dissolve", "unknown"] = "unknown"


class FrameIndex(Strict):
    recording_id: Id
    rate_fps: float
    frames: list[FrameRef]
    scenes: list[SceneSegment] = []
    gaps: list[GapEvidence] = []


# ---------------------------------------------------------------------------
# Visual requests (section 13.1, 22.3)
# ---------------------------------------------------------------------------


class CandidateInterval(Interval):
    provider: str


class VisualRequest(Strict):
    recording_id: Id
    request_id: Id
    origin: Literal["speech_claim", "visual_discovery", "review"]
    claim_ids: list[Id] = []
    observation_ids: list[Id] = []
    candidate_intervals: list[CandidateInterval] = []
    questions: list[str] = Field(min_length=1)
    requested_evidence: list[
        Literal["before", "interaction", "after", "tool_marking", "full_scene", "state"]
    ] = []
    priority: Literal["recipe_critical", "important", "coverage", "cosmetic"] = "important"
    status: Literal[
        "pending", "inspected", "pending_alignment", "unavailable", "budget_exhausted"
    ] = "pending"


# ---------------------------------------------------------------------------
# Alignment and verification (sections 21, 22, 29)
# ---------------------------------------------------------------------------


class AssociationRelation(StrEnum):
    demonstrates = "demonstrates"
    demonstrates_transfer = "demonstrates_transfer"
    points_to = "points_to"
    reports = "reports"
    announces = "announces"
    summarizes = "summarizes"
    same_occurrence = "same_occurrence"
    part_of = "part_of"
    shows_state_before = "shows_state_before"
    shows_state_after = "shows_state_after"
    possible_replay = "possible_replay"


class LinkStatus(StrEnum):
    supported = "supported"
    needs_review = "needs_review"
    unresolved = "unresolved"
    rejected = "rejected"


class CandidateAssociation(Strict):
    id: Id
    query_id: Id
    claim_ids: list[Id]
    observation_ids: list[Id]
    proposed_relation: AssociationRelation
    retrieval_reasons: list[str]
    search_pass: Literal["with_state", "without_disputed"] = "with_state"
    suppressed_assumption_ids: list[Id] = []
    context_version: str | None = None
    visual_start_minus_speech_start_ms: int | None = None
    overlap_ms: int | None = None
    gap_ms: int | None = None
    rank: int | None = None
    pruned: bool = False
    prune_reason: str | None = None
    timing_uncertainty_ms: int | None = None  # combined speech + visual boundary uncertainty


class SupportFact(Strict):
    source_id: Id
    fact: str


class AlternativeExplanation(Strict):
    observation_ids: list[Id] = []
    reason: str


class Association(Strict):
    association_id: Id
    claim_ids: list[Id]
    observation_ids: list[Id]
    relation: AssociationRelation
    speech_interval_ms: tuple[int, int] | None = None
    visual_interval_ms: tuple[int, int] | None = None
    visual_start_minus_speech_start_ms: int | None = None
    retrieval_reasons: list[str] = []
    support: list[SupportFact] = []
    conflicts: list[SupportFact] = []
    alternatives: list[AlternativeExplanation] = []
    status: LinkStatus
    fields: dict[str, str | int | None] = {}
    unresolved: list[str] = []
    context_snapshot_id: Id | None = None
    verification_method: str | None = None
    review_request_ids: list[Id] = []
    version: int = 1
    supersedes: Id | None = None


class Assumption(Strict):
    id: Id
    proposition: str
    scope: str | None = None
    origin: str
    supporting_ids: list[Id] = []
    challenging_ids: list[Id] = []
    status: Literal["provisional", "supported", "challenged", "retired"] = "provisional"
    version: int = 1
    superseded_by: Id | None = None


class Justification(Strict):
    id: Id
    evidence_ids: list[Id] = []
    prerequisite_fact_ids: list[Id] = []
    assumption_ids: list[Id] = []
    contradicting_ids: list[Id] = []
    method: str | None = None


class Coverage(Strict):
    subject_id: Id
    field: str
    inspected_intervals: list[tuple[int, int]] = []
    frames_supplied: list[Id] = []
    phases_seen: list[Literal["before", "interaction", "after", "source", "destination"]] = []
    gap_ids: list[Id] = []
    visibility: dict[str, str] = {}


class FieldDecision(Strict):
    subject_id: Id
    field: str
    value: Any = None
    alternatives: list[Any] = []
    status: LinkStatus
    value_origin: Literal["spoken", "printed", "observed", "derived", "none"] = "none"
    justification_ids: list[Id] = []
    missing_evidence: list[str] = []
    uncertainty_id: Id | None = None
    review_request_id: Id | None = None
    stop_reason: str | None = None


class UncertaintyRecord(Strict):
    id: Id
    description: str
    alternatives: list[dict[str, Any]] = Field(min_length=1)
    dependent_ids: list[Id] = []
    constraints: list[str] = []
    resolvable_by: list[str] = []
    revision: int = 1


# ---------------------------------------------------------------------------
# Alignment context and results (sections 21.1, 21.2, 23.1, 29.2)
# ---------------------------------------------------------------------------


class ContextHypothesis(Strict):
    """A revisable attribute of a claim or observation (stage, vessel or batch) used as a filter.

    ``origin_ids`` name the roots this label was derived from, so two labels copied from the same
    source are not counted as independent cues.
    """

    subject_id: Id
    attribute: Literal["stage", "vessel", "batch"]
    value: str
    assumption_id: Id
    origin_ids: list[Id] = []
    status: Literal["provisional", "supported", "challenged", "retired"] = "provisional"


class StageLandmark(Strict):
    """An independently grounded observation that separates preparation stages in time."""

    observation_id: Id
    stages_before: list[str] = []
    stages_after: list[str] = []
    evidence_ids: list[Id] = []


class TrackBinding(Strict):
    """Evidence that a source track holds a named ingredient (label, earlier pointing...)."""

    track: str
    ingredient: str
    evidence_ids: list[Id] = Field(min_length=1)
    assumption_id: Id | None = None


class ContextSnapshot(Strict):
    """Versioned context used by retrieval: stage/vessel hypotheses, landmarks, tracks."""

    id: Id
    version: int = 1
    parent_id: Id | None = None
    hypotheses: list[ContextHypothesis] = []
    landmarks: list[StageLandmark] = []
    track_aliases: dict[str, str] = {}
    track_bindings: list[TrackBinding] = []
    mixtures: dict[str, list[str]] = {}
    appearance_hints: dict[str, list[str]] = {}
    assumptions: list[Assumption] = []
    supported_order: list[tuple[Id, Id]] = []


class PendingIntention(Strict):
    claim_id: Id
    proposed_action: str | None = None
    ingredients: list[str] = []
    expected_destination: str | None = None
    status: Literal["open", "fulfilled", "superseded", "cancelled", "unresolved"] = "open"
    candidate_association_ids: list[Id] = []
    fulfilled_by: list[Id] = []
    superseding_claim_ids: list[Id] = []
    reason: str | None = None


class RetrievalTrace(Strict):
    """Both retrieval paths for one query, with filters, exclusions and pruning."""

    query_id: Id
    claim_ids: list[Id] = []
    question: str
    filters: list[str] = []
    with_state_ids: list[Id] = []
    without_disputed_ids: list[Id] | None = None
    suppressed_assumption_ids: list[Id] = []
    only_in_second_pass: list[Id] = []
    excluded: dict[str, str] = {}
    pruned_ids: list[Id] = []
    top_changed: bool | None = None


class OccurrenceProposal(Strict):
    """A proposed physical occurrence; Pass 2 owns final action IDs (section 23.1)."""

    id: Id
    kind: Literal["single", "group", "visual_only", "speech_only"]
    observation_ids: list[Id] = []
    claim_ids: list[Id] = []
    association_ids: list[Id] = []
    child_ids: list[Id] = []
    group_id: Id | None = None
    replay_observation_ids: list[Id] = []
    status: Literal["proposed", "shared", "needs_evidence", "unresolved"] = "proposed"
    contributes_movement: bool = True
    ingredients: list[str] = []
    reasons: list[str] = []
    alternatives: list[AlternativeExplanation] = []


class AlignmentResult(Strict):
    recording_id: Id
    context_snapshot_id: Id | None = None
    candidates: list[CandidateAssociation] = []
    traces: list[RetrievalTrace] = []
    associations: list[Association] = []
    field_decisions: list[FieldDecision] = []
    coverage: list[Coverage] = []
    justifications: list[Justification] = []
    assumptions: list[Assumption] = []
    uncertainties: list[UncertaintyRecord] = []
    intentions: list[PendingIntention] = []
    occurrences: list[OccurrenceProposal] = []
    review_requests: list[VisualRequest] = []
    diagnostics: list[Diagnostic] = []


# ---------------------------------------------------------------------------
# Action graph (sections 6, 23, 27.4, 27.5)
# ---------------------------------------------------------------------------


class EntityKind(StrEnum):
    ingredient_batch = "ingredient_batch"
    portion = "portion"
    mixture = "mixture"
    container = "container"
    tool = "tool"
    material_version = "material_version"


class Entity(Strict):
    id: Id
    kind: EntityKind
    label: str
    raw_terms: list[str] = []
    parent_ids: list[Id] = []
    container_ref: Id | None = None
    version: int = 1
    preparation_state: str | None = None
    sources: list[Id] = []


class ExecutionStatus(StrEnum):
    observed = "observed"
    reported_completed = "reported_completed"
    planned = "planned"
    optional = "optional"
    conditional = "conditional"
    negated = "negated"
    unknown = "unknown"
    disputed = "disputed"


class EdgeType(StrEnum):
    supports = "supports"
    same_occurrence = "same_occurrence"
    part_of = "part_of"
    supersedes = "supersedes"
    uses = "uses"
    produces = "produces"
    reserved_from = "reserved_from"
    before = "before"
    during = "during"
    depends_on = "depends_on"


class Edge(Strict):
    src: Id
    dst: Id
    type: EdgeType
    sources: list[Id] = []


class Movement(Strict):
    """One material movement inside a validated physical occurrence (27.5)."""

    id: Id
    batch_ref: Id
    input_version: int | None = None
    source_ref: Id | None = None
    destination_ref: Id | None = None
    amount: Quantity
    role: QuantityRole
    portion: Literal["free", "reserved"] = "free"  # which part of the batch the movement draws on
    claim_ids: list[Id] = []
    evidence_ids: list[Id] = []
    output_version: int | None = None
    revision: int = 1


class Action(Strict):
    """A physical occurrence. Mentions and observations attach to it; it owns stock effects."""

    id: Id
    predicate: str
    claim_ids: list[Id] = []
    evidence_ids: list[Id] = []
    association_ids: list[Id] = []
    execution_status: ExecutionStatus
    execution_basis: list[Literal["observed", "reported", "planned", "denied", "unknown"]] = []
    input_entity_ids: list[Id] = []
    destination_id: Id | None = None
    output_entity_ids: list[Id] = []
    movements: list[Movement] = []
    is_summary: bool = False
    group_id: Id | None = None
    child_ids: list[Id] = []
    before_ids: list[Id] = []  # actions this one must precede
    intended_outcome: str | None = None
    reported_outcome: str | None = None
    observed_outcome: str | None = None
    uncertainty_ids: list[Id] = []
    event_bounds_ms: tuple[int, int] | None = None
    display_order: int | None = None
    revision: int = 1
    predecessor_ids: list[Id] = []


class ActionGraph(Strict):
    recording_id: Id
    entities: list[Entity] = []
    actions: list[Action] = []
    edges: list[Edge] = []
    uncertainties: list[UncertaintyRecord] = []
    assumptions: list[Assumption] = []
    justifications: list[Justification] = []
    field_decisions: list[FieldDecision] = []


# ---------------------------------------------------------------------------
# Ledger (section 7)
# ---------------------------------------------------------------------------


class BatchState(Strict):
    batch_id: Id
    version: int
    after_action: Id | None = None
    free: Quantity
    reserved: Quantity
    used_total: Quantity
    derivation: str
    input_refs: list[Id] = []
    alternative_id: Id | None = None


class LedgerResult(Strict):
    recording_id: Id
    states: list[BatchState] = []
    applied_movement_ids: list[Id] = []
    movement_amounts: dict[str, Quantity] = {}  # evaluated amount per applied movement
    skipped_action_ids: dict[str, str] = {}
    unresolved_fields: list[str] = []
    conflicts: list[Diagnostic] = []
    diagnostics: list[Diagnostic] = []


# ---------------------------------------------------------------------------
# Output (sections 8, 14.3, 15)
# ---------------------------------------------------------------------------


Provenance = Literal["spoken", "printed", "observed", "derived", "suggested", "unresolved", "conflict"]


class ClipRef(Interval):
    kind: Literal["demonstration", "state_before", "state_after", "pointing", "group", "speech"]
    label: str
    focus_ms: Ms | None = None
    association_id: Id | None = None
    evidence_ids: list[Id] = []


class MilestoneFrame(Strict):
    frame_id: Id
    pts_ms: Ms
    label: str
    ref: str | None = None
    crop: Crop | None = None
    gap_warning: str | None = None
    evidence_ids: list[Id] = []


class OriginalWording(Strict):
    evidence_id: Id
    text: str
    translation_en: str | None = None


class IngredientUse(Strict):
    name: str
    batch_id: Id | None = None
    quantity: Quantity
    display: str
    provenance: Provenance
    resolution: QuantityResolution = QuantityResolution()
    evidence_ids: list[Id] = []


class RecipeStep(Strict):
    id: Id
    order: int
    branch_group_id: Id | None = None
    original_wording: list[OriginalWording] = []
    beginner_wording: str
    action_ids: list[Id] = []
    ingredients: list[IngredientUse] = []
    prerequisites: list[Id] = []
    stop_condition: SensoryCue | None = None
    status: Literal["required", "optional", "conditional", "prohibited"] = "required"
    # whether the cook did it, planned it, or the camera saw it: shown as a badge, not as step text
    execution_status: ExecutionStatus | None = None
    execution_basis: list[Literal["observed", "reported", "planned", "denied", "unknown"]] = []
    intended_outcome: str | None = None
    reported_outcome: str | None = None
    observed_outcome: str | None = None
    field_evidence: dict[str, list[Id]] = {}
    replay: list[ClipRef] = []
    milestones: list[MilestoneFrame] = []
    beginner_checks: list[str] = []
    unresolved: list[str] = []
    unavailable_reasons: list[str] = []


class IngredientLine(Strict):
    batch_id: Id
    name: str
    raw_terms: list[str] = []
    total: Quantity
    display: str
    provenance: Provenance
    evidence_ids: list[Id] = []
    notes: list[str] = []


class OpenIssue(Strict):
    id: Id
    subject_id: Id | None = None
    field: str | None = None
    description: str
    alternatives: list[str] = []
    evidence_ids: list[Id] = []


class HistoryEntry(Strict):
    action_id: Id
    summary: str
    execution_status: ExecutionStatus
    event_bounds_ms: tuple[int, int] | None = None
    evidence_ids: list[Id] = []


class SourceIndexEntry(Strict):
    kind: Literal["speech", "observation", "displayed_text", "gap"]
    start_ms: Ms
    end_ms: Ms
    text: str | None = None


class RecipeOutput(Strict):
    recording_id: Id
    title: str | None = None
    language: str | None = None
    ingredients: list[IngredientLine] = []
    steps: list[RecipeStep] = []
    history: list[HistoryEntry] = []
    ledger: LedgerResult | None = None
    open_issues: list[OpenIssue] = []
    source_index: dict[str, SourceIndexEntry] = {}
    diagnostics: list[Diagnostic] = []
    model_runs: list[ModelRun] = []
    partial: bool = False


# ---------------------------------------------------------------------------
# Cloud run status
# ---------------------------------------------------------------------------


class RunStatus(Strict):
    recording_id: Id
    run_id: Id
    status: Literal["queued", "running", "succeeded", "partial", "failed"]
    stage: Stage | None = None
    message: str | None = None
    started_at: str | None = None
    updated_at: str | None = None
    progress: float | None = Field(default=None, ge=0, le=1)


# Resolve forward references for recursive and later-declared types.
for _model in (
    DisplayedTextEvidence,
    QRelative,
    ExprScale,
    ExprAdd,
    ExprSub,
    ExprUnresolved,
    Claim,
    Movement,
    BatchState,
    LedgerResult,
    IngredientUse,
    IngredientLine,
):
    _model.model_rebuild()

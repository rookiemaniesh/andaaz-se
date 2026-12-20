// TypeScript mirror of the output contracts in andaaz/schemas.py.
// Times are recording-relative integer milliseconds (start inclusive, end exclusive).
// Decimal fields arrive as JSON numbers from fixtures, or as strings when the backend
// serialises its own artifacts, so both are accepted.

export type Dec = number | string
export type Id = string

export type Stage =
  | 'ingest'
  | 'transcribe'
  | 'frame_index'
  | 'discovery'
  | 'extraction'
  | 'requests'
  | 'inspection'
  | 'retrieval'
  | 'verification'
  | 'resolution'
  | 'replay'
  | 'validation'
  | 'render'
  | 'evaluation'

export type Severity = 'error' | 'warning' | 'info'

export interface Diagnostic {
  code: string
  severity?: Severity
  message: string
  ids?: string[]
  stage?: Stage | null
}

export interface ModelRun {
  stage: Stage
  model_id: string
  prompt_version?: string | null
  calls?: number
  retries?: number
  input_tokens?: number | null
  output_tokens?: number | null
  latency_ms?: number | null
  failures?: string[]
}

export interface Crop {
  parent_frame_id: Id
  x: number
  y: number
  w: number
  h: number
}

// ---------------------------------------------------------------------------
// Quantities
// ---------------------------------------------------------------------------

export type QuantityRole =
  | 'starting_stock'
  | 'refill'
  | 'use'
  | 'reserve'
  | 'release'
  | 'remaining'
  | 'total_used'
  | 'declared_total'
  | 'habit'
  | 'other'
  | 'unknown'

interface QBase {
  sources?: Id[]
}

export interface QExact extends QBase {
  kind: 'exact'
  value: Dec
  unit: string
}

export interface QApprox extends QBase {
  kind: 'approximate'
  value: Dec
  unit: string
  qualifier?: string | null
}

export interface QInterval extends QBase {
  kind: 'interval'
  low: Dec
  high: Dec
  unit: string
}

export interface QLowerBound extends QBase {
  kind: 'lower_bound'
  value: Dec
  unit: string
}

export interface QUpperBound extends QBase {
  kind: 'upper_bound'
  value: Dec
  unit: string
}

export interface QHouseholdCount extends QBase {
  kind: 'household_count'
  value: Dec
  unit: string
  tool_ref?: string | null
  fill?: 'level' | 'heaped' | 'partial' | 'unknown' | null
  qualifier?: string | null
  verified_capacity?: QExact | null
}

export interface QQualitative extends QBase {
  kind: 'qualitative'
  phrase: string
}

export interface QCondition extends QBase {
  kind: 'condition'
  condition: string
  target_ref?: string | null
}

export interface QUnknown extends QBase {
  kind: 'unknown'
  reason?: string | null
}

export interface QRelative extends QBase {
  kind: 'relative'
  expr: QExpr
}

export type MeasurableQuantity =
  | QExact
  | QApprox
  | QInterval
  | QLowerBound
  | QUpperBound
  | QHouseholdCount

export type Quantity =
  | MeasurableQuantity
  | QQualitative
  | QCondition
  | QUnknown
  | QRelative

export interface ExprQuantity {
  op: 'quantity'
  quantity: MeasurableQuantity
}

export interface ExprRef {
  op: 'ref'
  batch_ref: Id
  version?: 'original' | 'before_action' | 'after_action' | 'current'
  action_ref?: Id | null
  portion?: 'free' | 'reserved' | 'total'
}

export interface ExprRemainder {
  op: 'remainder'
  batch_ref: Id
  before_action?: Id | null
}

export interface ExprScale {
  op: 'scale'
  factor: Dec
  operand: QExpr
}

export interface ExprAdd {
  op: 'add'
  operands: QExpr[]
}

export interface ExprSub {
  op: 'sub'
  left: QExpr
  right: QExpr
}

export interface ExprUnresolved {
  op: 'unresolved'
  note?: string | null
  alternatives?: QExpr[]
}

export type QExpr = ExprQuantity | ExprRef | ExprRemainder | ExprScale | ExprAdd | ExprSub | ExprUnresolved

export interface QuantityResolution {
  absolute_measurement?: 'resolved' | 'unresolved' | 'not_applicable'
  household_measurement?: 'resolved' | 'unresolved' | 'not_applicable'
  visual_reference?: 'available' | 'unavailable' | 'not_applicable'
  target_condition?: 'stated' | 'not_stated'
  instructional_status?: 'actionable' | 'usable_with_reference' | 'partial' | 'unresolved'
}

export interface SensoryCue {
  channel: 'sight' | 'sound' | 'smell' | 'taste' | 'touch' | 'unknown'
  phrase: string
  interpretation?: string | null
  status: 'desired' | 'cook_reported' | 'observed' | 'suggested_check'
  reporter?: 'cook' | 'camera' | 'system' | 'unknown'
  state_anchor?: Id | null
  beginner_check?: string | null
}

export type ExecutionStatus =
  | 'observed'
  | 'reported_completed'
  | 'planned'
  | 'optional'
  | 'conditional'
  | 'negated'
  | 'unknown'
  | 'disputed'

// ---------------------------------------------------------------------------
// Action graph movements (andaaz/schemas.py Movement)
// ---------------------------------------------------------------------------

export interface Movement {
  id: Id
  batch_ref: Id
  input_version?: number | null
  source_ref?: Id | null
  destination_ref?: Id | null
  amount: Quantity
  role: QuantityRole
  /** Which part of the batch the movement draws on. */
  portion?: 'free' | 'reserved'
  claim_ids?: Id[]
  evidence_ids?: Id[]
  output_version?: number | null
  revision?: number
}

// ---------------------------------------------------------------------------
// Ledger
// ---------------------------------------------------------------------------

export interface BatchState {
  batch_id: Id
  version: number
  after_action?: Id | null
  free: Quantity
  reserved: Quantity
  used_total: Quantity
  derivation: string
  input_refs?: Id[]
  alternative_id?: Id | null
}

export interface LedgerResult {
  recording_id: Id
  states?: BatchState[]
  applied_movement_ids?: Id[]
  /** Evaluated amount per applied movement, keyed by movement ID. */
  movement_amounts?: Record<string, Quantity>
  skipped_action_ids?: Record<string, string>
  unresolved_fields?: string[]
  conflicts?: Diagnostic[]
  diagnostics?: Diagnostic[]
}

// ---------------------------------------------------------------------------
// Output
// ---------------------------------------------------------------------------

export type Provenance = 'spoken' | 'printed' | 'observed' | 'derived' | 'suggested' | 'unresolved' | 'conflict'

export interface ClipRef {
  kind: 'demonstration' | 'state_before' | 'state_after' | 'pointing' | 'group' | 'speech'
  label: string
  start_ms: number
  end_ms: number
  focus_ms?: number | null
  association_id?: Id | null
  evidence_ids?: Id[]
}

export interface MilestoneFrame {
  frame_id: Id
  pts_ms: number
  label: string
  ref?: string | null
  crop?: Crop | null
  gap_warning?: string | null
  evidence_ids?: Id[]
}

export interface OriginalWording {
  evidence_id: Id
  text: string
  translation_en?: string | null
}

export interface IngredientUse {
  name: string
  batch_id?: Id | null
  quantity: Quantity
  display: string
  provenance: Provenance
  resolution?: QuantityResolution
  evidence_ids?: Id[]
}

export type StepStatus = 'required' | 'optional' | 'conditional' | 'prohibited'

export interface RecipeStep {
  id: Id
  order: number
  branch_group_id?: Id | null
  original_wording?: OriginalWording[]
  beginner_wording: string
  action_ids?: Id[]
  ingredients?: IngredientUse[]
  prerequisites?: Id[]
  stop_condition?: SensoryCue | null
  status?: StepStatus
  execution_status?: ExecutionStatus | null
  execution_basis?: ('observed' | 'reported' | 'planned' | 'denied' | 'unknown')[]
  intended_outcome?: string | null
  reported_outcome?: string | null
  observed_outcome?: string | null
  field_evidence?: Record<string, Id[]>
  replay?: ClipRef[]
  milestones?: MilestoneFrame[]
  beginner_checks?: string[]
  unresolved?: string[]
  unavailable_reasons?: string[]
}

export interface IngredientLine {
  batch_id: Id
  name: string
  raw_terms?: string[]
  total: Quantity
  display: string
  provenance: Provenance
  evidence_ids?: Id[]
  notes?: string[]
}

export interface OpenIssue {
  id: Id
  subject_id?: Id | null
  field?: string | null
  description: string
  alternatives?: string[]
  evidence_ids?: Id[]
}

export interface HistoryEntry {
  action_id: Id
  summary: string
  execution_status: ExecutionStatus
  event_bounds_ms?: [number, number] | null
  evidence_ids?: Id[]
}

export type SourceKind = 'speech' | 'observation' | 'displayed_text' | 'gap'

export interface SourceIndexEntry {
  kind: SourceKind
  start_ms: number
  end_ms: number
  text?: string | null
}

/** An amount the family added by hand. Never from the video; always shown with its own badge. */
export interface FamilyNote {
  batch_id: Id
  amount: string
  note?: string | null
}

export interface RecipeOutput {
  recording_id: Id
  title?: string | null
  language?: string | null
  ingredients?: IngredientLine[]
  steps?: RecipeStep[]
  history?: HistoryEntry[]
  ledger?: LedgerResult | null
  open_issues?: OpenIssue[]
  source_index?: Record<string, SourceIndexEntry>
  diagnostics?: Diagnostic[]
  model_runs?: ModelRun[]
  partial?: boolean
  family_notes?: FamilyNote[]
}

// ---------------------------------------------------------------------------
// Cloud API (docs/ARCHITECTURE.md, "HTTP API")
// ---------------------------------------------------------------------------

export type RunState = 'queued' | 'running' | 'succeeded' | 'partial' | 'failed'

export interface RunStatus {
  recording_id: Id
  run_id: Id
  status: RunState
  stage?: Stage | null
  message?: string | null
  started_at?: string | null
  updated_at?: string | null
  progress?: number | null
}

export interface DemoRef {
  recording_id: Id
  run_id: Id
  title: string
}

export interface RecordingSummary {
  recording_id: Id
  title: string
  created_at: string
  latest_run_id: Id | null
  status: RunState | null
}

export interface UploadTarget {
  url: string
  method: 'PUT'
  headers: Record<string, string>
}

export interface CreatedRecording {
  recording_id: Id
  upload: UploadTarget
}

export interface MediaInfo {
  /** Null when the recording has no playable video (e.g. text-only fixtures). */
  video_url: string | null
  poster_url: string | null
  duration_ms: number | null
}

import type { ExecutionStatus, Provenance, RecipeOutput, RecipeStep, SensoryCue, SourceKind, StepStatus } from '../types'

/** mm:ss (or h:mm:ss) from milliseconds. */
export function formatTime(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  const ss = String(s).padStart(2, '0')
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`
}

export function formatRange(startMs: number, endMs: number): string {
  return `${formatTime(startMs)}–${formatTime(endMs)}`
}

export interface ProvenanceMeta {
  label: string
  description: string
  tone: 'said' | 'seen' | 'printed' | 'derived' | 'suggested' | 'unresolved' | 'conflict'
}

export const PROVENANCE: Record<Provenance, ProvenanceMeta> = {
  spoken: { label: 'Said', description: 'Dadi said this.', tone: 'said' },
  observed: { label: 'Seen', description: 'Visible in the video.', tone: 'seen' },
  printed: { label: 'Printed', description: 'Written on a pack or label in the video.', tone: 'printed' },
  derived: {
    label: 'Derived',
    description: 'Worked out from other amounts Dadi gave, without adding any new number.',
    tone: 'derived',
  },
  suggested: { label: 'Suggested', description: 'Our suggestion for beginners, not Dadi’s.', tone: 'suggested' },
  unresolved: { label: 'Unresolved', description: 'The recording doesn’t establish this.', tone: 'unresolved' },
  conflict: { label: 'Conflict', description: 'What Dadi said and what the video shows disagree.', tone: 'conflict' },
}

export const STEP_STATUS: Record<Exclude<StepStatus, 'required'>, { label: string; hint: string }> = {
  optional: { label: 'Optional', hint: 'Dadi does this, but you can skip it.' },
  conditional: { label: 'Only if needed', hint: 'Do this only when the condition applies.' },
  prohibited: { label: 'Don’t do this yet', hint: 'Dadi warns against this at this point.' },
}

export const EXECUTION: Record<ExecutionStatus, { label: string; tone: 'done' | 'plan' | 'neutral' | 'warn' }> = {
  observed: { label: 'Seen', tone: 'done' },
  reported_completed: { label: 'Dadi says done', tone: 'done' },
  planned: { label: 'Planned, not shown', tone: 'plan' },
  optional: { label: 'Optional', tone: 'plan' },
  conditional: { label: 'If needed', tone: 'plan' },
  negated: { label: 'Not done', tone: 'neutral' },
  unknown: { label: 'Unknown', tone: 'neutral' },
  disputed: { label: 'Unclear', tone: 'warn' },
}

export const CUE_CHANNEL: Record<SensoryCue['channel'], string> = {
  sight: 'Look',
  sound: 'Listen',
  smell: 'Smell',
  taste: 'Taste',
  touch: 'Feel',
  unknown: 'Cue',
}

export const CUE_STATUS: Record<SensoryCue['status'], string> = {
  desired: 'Dadi’s target',
  cook_reported: 'Dadi says she reached it',
  observed: 'Seen on camera',
  suggested_check: 'Suggested check, not Dadi’s words',
}

export const SOURCE_KIND: Record<SourceKind, string> = {
  speech: 'Said',
  observation: 'Seen',
  displayed_text: 'Printed',
  gap: 'Gap',
}

const DEVANAGARI = /[\u0900-\u097F]/

/** BCP 47 tag for Hindi text: Devanagari, or Hindi in Latin script. */
export function langOf(text: string): string {
  return DEVANAGARI.test(text) ? 'hi' : 'hi-Latn'
}

/** Every evidence ID a step points at, for timeline highlighting. */
export function stepEvidenceIds(step: RecipeStep): Set<string> {
  const ids = new Set<string>()
  step.original_wording?.forEach((w) => ids.add(w.evidence_id))
  step.ingredients?.forEach((i) => i.evidence_ids?.forEach((id) => ids.add(id)))
  Object.values(step.field_evidence ?? {}).forEach((list) => list.forEach((id) => ids.add(id)))
  step.replay?.forEach((c) => c.evidence_ids?.forEach((id) => ids.add(id)))
  step.milestones?.forEach((m) => m.evidence_ids?.forEach((id) => ids.add(id)))
  return ids
}

/** Speech translations keyed by evidence ID, gathered from the steps. */
export function translationsById(recipe: RecipeOutput): Record<string, string> {
  const out: Record<string, string> = {}
  for (const step of recipe.steps ?? []) {
    for (const w of step.original_wording ?? []) {
      if (w.translation_en && !out[w.evidence_id]) {
        const full = recipe.source_index?.[w.evidence_id]?.text
        // Only reuse a translation for the whole span when the step quoted all of it.
        if (!full || full === w.text) out[w.evidence_id] = w.translation_en
      }
    }
  }
  return out
}

export function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

/** Stable key for a step's replay clip, used to mark the clip that is looping. */
export function clipKey(stepId: string, index: number): string {
  return `${stepId}#${index}`
}

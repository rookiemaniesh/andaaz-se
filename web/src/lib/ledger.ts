import type { Quantity, RecipeOutput } from '../types'
import { formatQuantity, type BatchNames } from './quantity'
import { usesByBatch } from './uses'

export interface LedgerLine {
  label: string
  text: string
}

export interface LedgerNode {
  key: string
  kind: 'start' | 'state' | 'planned' | 'use'
  title: string
  lines: LedgerLine[]
  note?: string
  timeMs?: number
  stepOrder?: number
}

function isZero(q: Quantity): boolean {
  return (q.kind === 'exact' || q.kind === 'approximate') && Number(q.value) === 0
}

function isSilent(q: Quantity): boolean {
  return isZero(q) || (q.kind === 'unknown' && !q.reason)
}

/** The story of one batch: starting amount, each applied change, then planned-but-unshown uses. */
export function batchChain(recipe: RecipeOutput, batchId: string, batches: BatchNames): LedgerNode[] {
  const states = (recipe.ledger?.states ?? []).filter((s) => s.batch_id === batchId).sort((a, b) => a.version - b.version)
  const history = new Map((recipe.history ?? []).map((h) => [h.action_id, h]))
  const skipped = recipe.ledger?.skipped_action_ids ?? {}
  const uses = usesByBatch(recipe.steps)[batchId] ?? []
  const nodes: LedgerNode[] = []

  for (const s of states) {
    if (!s.after_action) {
      nodes.push({
        key: `${batchId}-v${s.version}`,
        kind: 'start',
        title: 'Starting amount',
        lines: [{ label: 'Set aside', text: formatQuantity(s.free, batches) }],
        note: s.derivation,
      })
      continue
    }
    const h = history.get(s.after_action)
    const lines: LedgerLine[] = []
    if (!isSilent(s.used_total)) lines.push({ label: 'Used so far', text: formatQuantity(s.used_total, batches) })
    if (!isSilent(s.reserved)) lines.push({ label: 'Kept for later', text: formatQuantity(s.reserved, batches) })
    if (!isSilent(s.free)) lines.push({ label: 'Left', text: formatQuantity(s.free, batches) })
    nodes.push({
      key: `${batchId}-v${s.version}`,
      kind: 'state',
      title: h?.summary ?? s.after_action,
      lines,
      note: s.derivation,
      timeMs: h?.event_bounds_ms?.[0],
    })
  }

  for (const { step, use } of uses) {
    const skippedAction = (step.action_ids ?? []).find((a) => a in skipped)
    if (skippedAction) {
      const h = history.get(skippedAction)
      nodes.push({
        key: `${batchId}-${step.id}-planned`,
        kind: 'planned',
        title: use.display,
        lines: [],
        note: skipped[skippedAction],
        stepOrder: step.order,
        timeMs: h?.event_bounds_ms?.[0],
      })
    } else if (states.length === 0) {
      nodes.push({
        key: `${batchId}-${step.id}-use`,
        kind: 'use',
        title: use.display,
        lines: [],
        stepOrder: step.order,
      })
    }
  }
  return nodes
}

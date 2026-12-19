import type { Dec, IngredientLine, QExpr, Quantity, QuantityResolution } from '../types'

const FRACTIONS: Record<string, string> = { '0.5': '½', '0.25': '¼', '0.75': '¾' }

/**
 * Formats a decimal exactly as given. Only exact halves and quarters are shown as
 * fraction glyphs; nothing is rounded, so no digit appears that the data doesn't hold.
 */
export function formatNumber(value: Dec): string {
  const raw = typeof value === 'number' ? String(value) : value.trim()
  const n = Number(raw)
  if (!Number.isFinite(n)) return raw
  const whole = Math.trunc(n)
  const frac = Number((n - whole).toFixed(10)).toString()
  const glyph = FRACTIONS[frac]
  if (glyph) return whole === 0 ? glyph : `${whole}${glyph}`
  // Strip trailing zeros from strings like "100.00" without changing the value.
  return raw.includes('.') ? raw.replace(/\.?0+$/, '') : raw
}

const COUNTABLE = new Set(['spoonful', 'cup', 'glass', 'pinch', 'fistful', 'ladle', 'pod', 'piece', 'clove', 'handful', 'bowl'])

export function formatUnit(value: Dec, unit: string): string {
  const n = Number(value)
  if (COUNTABLE.has(unit) && n !== 1) return `${unit}s`
  return unit
}

/** The vessel behind a household unit: a spoonful is measured with a spoon. */
export function toolName(unit: string): string {
  if (unit.endsWith('ful')) return unit.slice(0, -3)
  return unit
}

function amount(value: Dec, unit: string): string {
  return `${formatNumber(value)} ${formatUnit(value, unit)}`.trim()
}

export type BatchNames = Record<string, { name: string; display?: string }>

export function batchNames(lines: IngredientLine[] = []): BatchNames {
  return Object.fromEntries(lines.map((l) => [l.batch_id, { name: l.name, display: l.display }]))
}

function batchLabel(batches: BatchNames, id: string): string {
  return batches[id]?.name.toLowerCase() ?? id
}

/** Renders a quantity expression as plain words. Unknowns stay unknown. */
export function formatExpr(expr: QExpr, batches: BatchNames = {}): string {
  switch (expr.op) {
    case 'quantity':
      return formatQuantity(expr.quantity, batches)
    case 'ref': {
      const b = batches[expr.batch_ref]
      const portion = expr.portion ?? 'free'
      if ((expr.version ?? 'original') === 'original' && portion === 'total') {
        return b?.display ? `the original ${b.display}` : `all of the ${batchLabel(batches, expr.batch_ref)}`
      }
      const what = portion === 'reserved' ? 'the set-aside' : portion === 'free' ? 'the available' : 'all of the'
      return `${what} ${batchLabel(batches, expr.batch_ref)}`
    }
    case 'remainder': {
      const b = batches[expr.batch_ref]
      return b?.display ? `the rest of the ${b.display}` : `the rest of the ${batchLabel(batches, expr.batch_ref)}`
    }
    case 'scale':
      return `${formatNumber(expr.factor)} × ${formatExpr(expr.operand, batches)}`
    case 'add':
      return expr.operands.map((o) => formatExpr(o, batches)).join(' plus ')
    case 'sub':
      if (expr.left.op === 'unresolved') return 'not established'
      if (expr.right.op === 'unresolved') return `${formatExpr(expr.left, batches)} minus an unknown amount`
      return `${formatExpr(expr.left, batches)} minus ${formatExpr(expr.right, batches)}`
    case 'unresolved':
      return 'not established'
  }
}

/** Plain-language rendering of any quantity variant. */
export function formatQuantity(q: Quantity, batches: BatchNames = {}): string {
  switch (q.kind) {
    case 'exact':
      return amount(q.value, q.unit)
    case 'approximate':
      return `${q.qualifier ?? 'about'} ${amount(q.value, q.unit)}`
    case 'interval':
      return `${formatNumber(q.low)}–${formatNumber(q.high)} ${formatUnit(q.high, q.unit)}`
    case 'lower_bound':
      return `at least ${amount(q.value, q.unit)}`
    case 'upper_bound':
      return `up to ${amount(q.value, q.unit)}`
    case 'household_count': {
      const base = amount(q.value, q.unit)
      const fill = q.fill && q.fill !== 'unknown' ? `${q.fill} ` : ''
      if (q.verified_capacity) return `${fill}${base} (each ${amount(q.verified_capacity.value, q.verified_capacity.unit)}, measured)`
      return `${fill}${base} (${toolName(q.unit)} size unknown)`
    }
    case 'qualitative':
      return `“${q.phrase}”`
    case 'condition':
      return `until ${q.condition}`
    case 'unknown':
      return 'unknown'
    case 'relative':
      return formatExpr(q.expr, batches)
  }
}

/** A short, honest note about what kind of amount this is, for the evidence panel. */
export function quantityNote(q: Quantity): string | null {
  switch (q.kind) {
    case 'exact':
      return null
    case 'approximate':
      return 'An approximate amount.'
    case 'interval':
      return 'A range, as given.'
    case 'lower_bound':
    case 'upper_bound':
      return 'Only a bound is known.'
    case 'household_count':
      return q.verified_capacity
        ? 'Counted in household units with a measured size.'
        : `Counted with Dadi’s ${toolName(q.unit)}. Its size is unknown, so this can’t be converted to grams or millilitres.`
    case 'qualitative':
      return 'Dadi’s own words. No number was given, so none is shown.'
    case 'condition':
      return 'An amount judged by a condition, not a measure.'
    case 'unknown':
      return q.reason ? `Unknown: ${q.reason}.` : 'The recording does not establish this amount.'
    case 'relative':
      return 'A relationship to another amount, kept as a relationship instead of a guessed number.'
  }
}

export const INSTRUCTIONAL_STATUS: Record<NonNullable<QuantityResolution['instructional_status']>, string> = {
  actionable: 'You can follow this as written',
  usable_with_reference: 'Follow it with Dadi’s video as your reference',
  partial: 'Partly known: use your judgement',
  unresolved: 'Not known from the recording',
}

/** Collects every number in a quantity, to check that nothing was added in rendering. */
export function quantityNumbers(q: Quantity): string[] {
  const out: string[] = []
  const walk = (e: QExpr): void => {
    if (e.op === 'quantity') out.push(...quantityNumbers(e.quantity))
    else if (e.op === 'scale') {
      out.push(String(e.factor))
      walk(e.operand)
    } else if (e.op === 'add') e.operands.forEach(walk)
    else if (e.op === 'sub') {
      walk(e.left)
      walk(e.right)
    } else if (e.op === 'unresolved') (e.alternatives ?? []).forEach(walk)
  }
  switch (q.kind) {
    case 'exact':
    case 'approximate':
    case 'lower_bound':
    case 'upper_bound':
      out.push(String(q.value))
      break
    case 'household_count':
      out.push(String(q.value))
      if (q.verified_capacity) out.push(String(q.verified_capacity.value))
      break
    case 'interval':
      out.push(String(q.low), String(q.high))
      break
    case 'relative':
      walk(q.expr)
      break
    default:
      break
  }
  return out
}

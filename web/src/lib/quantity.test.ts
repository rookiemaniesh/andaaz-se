import { describe, expect, it } from 'vitest'
import type { Quantity } from '../types'
import { formatNumber, formatQuantity, quantityNote, quantityNumbers } from './quantity'

const batches = { 'b-ghee': { name: 'Ghee', display: '100 g' } }

describe('formatQuantity', () => {
  it('renders exact amounts as given, including backend decimal strings', () => {
    expect(formatQuantity({ kind: 'exact', value: 100, unit: 'g' })).toBe('100 g')
    expect(formatQuantity({ kind: 'exact', value: '100.00', unit: 'g' })).toBe('100 g')
    expect(formatNumber(0.5)).toBe('½')
  })

  it('keeps household counts in household units and flags unknown size', () => {
    const q: Quantity = { kind: 'household_count', value: 2, unit: 'spoonful', fill: 'unknown' }
    expect(formatQuantity(q)).toBe('2 spoonfuls (spoon size unknown)')
    expect(quantityNote(q)).toMatch(/can’t be converted to grams/)
  })

  it('renders remainders and differences as relationships, not numbers', () => {
    expect(formatQuantity({ kind: 'relative', expr: { op: 'remainder', batch_ref: 'b-ghee' } }, batches)).toBe(
      'the rest of the 100 g',
    )
    const sub: Quantity = {
      kind: 'relative',
      expr: {
        op: 'sub',
        left: { op: 'ref', batch_ref: 'b-ghee', version: 'original', portion: 'total' },
        right: { op: 'quantity', quantity: { kind: 'household_count', value: 2, unit: 'spoonful' } },
      },
    }
    expect(formatQuantity(sub, batches)).toBe('the original 100 g minus 2 spoonfuls (spoon size unknown)')
  })

  it('never leaks internal notes for unresolved expressions', () => {
    const q: Quantity = { kind: 'relative', expr: { op: 'unresolved', note: 'opening stock of halwa-01:milk-1' } }
    expect(formatQuantity(q)).toBe('not established')
  })

  it('shows qualitative and unknown amounts without inventing a number', () => {
    const cases: Quantity[] = [
      { kind: 'qualitative', phrase: 'thoda sa' },
      { kind: 'unknown', reason: 'label not readable' },
      { kind: 'condition', condition: 'the carrots are submerged' },
    ]
    for (const q of cases) {
      expect(formatQuantity(q)).not.toMatch(/\d/)
      expect(quantityNumbers(q)).toEqual([])
    }
    expect(formatQuantity(cases[0])).toBe('“thoda sa”')
  })
})

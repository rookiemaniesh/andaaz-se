import type { SourceIndexEntry } from '../types'

export interface Seg extends SourceIndexEntry {
  id: string
  row: number
}

/** Greedy interval packing so overlapping spans in one lane sit on separate rows. */
export function packRows(entries: (SourceIndexEntry & { id: string })[]): { segs: Seg[]; rows: number } {
  const sorted = [...entries].sort((a, b) => a.start_ms - b.start_ms || b.end_ms - a.end_ms)
  const rowEnds: number[] = []
  const segs = sorted.map((e) => {
    let row = rowEnds.findIndex((end) => end <= e.start_ms)
    if (row === -1) {
      row = rowEnds.length
      rowEnds.push(e.end_ms)
    } else rowEnds[row] = e.end_ms
    return { ...e, row }
  })
  return { segs, rows: Math.max(rowEnds.length, 1) }
}

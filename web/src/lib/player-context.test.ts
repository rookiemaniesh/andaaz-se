import { describe, expect, it } from 'vitest'
import { loopAction } from './player-context'

describe('loopAction', () => {
  const loop = { key: 'k', label: 'clip', start_ms: 70800, end_ms: 75400 }
  it('does nothing without a loop or inside the range', () => {
    expect(loopAction(72000, null)).toBeNull()
    expect(loopAction(72000, loop)).toBeNull()
  })
  it('restarts at the end of the clip', () => {
    expect(loopAction(75400, loop)).toBe('restart')
  })
  it('exits when the playhead is moved well before the clip', () => {
    expect(loopAction(10000, loop)).toBe('exit')
  })
})

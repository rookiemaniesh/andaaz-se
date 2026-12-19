import { createContext, useContext } from 'react'
import type { ClipRef } from '../types'

export interface LoopRange {
  key: string
  label: string
  start_ms: number
  end_ms: number
}

export type LoopAction = 'restart' | 'exit' | null

/** Decides what a looping clip should do at the current playhead. */
export function loopAction(currentMs: number, loop: LoopRange | null): LoopAction {
  if (!loop) return null
  if (currentMs >= loop.end_ms) return 'restart'
  if (currentMs < loop.start_ms - 250) return 'exit'
  return null
}

export interface PlayerActions {
  attach: (el: HTMLVideoElement | null) => void
  seek: (ms: number, opts?: { play?: boolean }) => void
  playClip: (clip: ClipRef, key: string) => void
  stopLoop: () => void
  toggle: () => void
  nudge: (deltaMs: number) => void
  setRate: (rate: number) => void
}

export interface PlayerState {
  /** False when the recording has no video: replays and jumps are shown but disabled. */
  available: boolean
  ready: boolean
  failed: boolean
  playing: boolean
  rate: number
  durationMs: number
  loop: LoopRange | null
}

const noop = () => {}
export const ActionsCtx = createContext<PlayerActions>({
  attach: noop,
  seek: noop,
  playClip: noop,
  stopLoop: noop,
  toggle: noop,
  nudge: noop,
  setRate: noop,
})
export const StateCtx = createContext<PlayerState>({ available: true, ready: false, failed: false, playing: false, rate: 1, durationMs: 0, loop: null })
export const TimeCtx = createContext<number>(0)

export const usePlayer = () => useContext(ActionsCtx)
export const usePlayerState = () => useContext(StateCtx)
export const usePlayerTime = () => useContext(TimeCtx)

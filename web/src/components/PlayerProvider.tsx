import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ActionsCtx, StateCtx, TimeCtx, loopAction, type LoopRange, type PlayerActions, type PlayerState } from '../lib/player-context'

function safePlay(el: HTMLVideoElement): void {
  const p = el.play?.()
  if (p && typeof p.catch === 'function') p.catch(() => {})
}

export function PlayerProvider({
  children,
  initialDurationMs = 0,
  available = true,
}: {
  children: ReactNode
  initialDurationMs?: number
  available?: boolean
}) {
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const loopRef = useRef<LoopRange | null>(null)
  const [state, setState] = useState<PlayerState>({
    available,
    ready: false,
    failed: false,
    playing: false,
    rate: 1,
    durationMs: initialDurationMs,
    loop: null,
  })
  const [timeMs, setTimeMs] = useState(0)
  const [el, setEl] = useState<HTMLVideoElement | null>(null)

  const setLoop = useCallback((loop: LoopRange | null) => {
    loopRef.current = loop
    setState((s) => ({ ...s, loop }))
  }, [])

  const attach = useCallback((node: HTMLVideoElement | null) => {
    videoRef.current = node
    setEl(node)
  }, [])

  useEffect(() => {
    if (!el) return
    let raf = 0
    const read = () => {
      const ms = Math.round(el.currentTime * 1000)
      const action = loopAction(ms, loopRef.current)
      if (action === 'restart' && loopRef.current) {
        el.currentTime = loopRef.current.start_ms / 1000
        setTimeMs(loopRef.current.start_ms)
        return
      }
      if (action === 'exit') setLoop(null)
      setTimeMs(ms)
    }
    const tick = () => {
      read()
      raf = requestAnimationFrame(tick)
    }
    const onPlay = () => {
      setState((s) => ({ ...s, playing: true }))
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(tick)
    }
    const onPause = () => {
      cancelAnimationFrame(raf)
      setState((s) => ({ ...s, playing: false }))
      read()
    }
    const onMeta = () => {
      const d = Number.isFinite(el.duration) ? Math.round(el.duration * 1000) : 0
      setState((s) => ({ ...s, ready: true, failed: false, durationMs: d || s.durationMs }))
    }
    const onError = () => setState((s) => ({ ...s, failed: true }))
    const onRate = () => setState((s) => ({ ...s, rate: el.playbackRate }))
    el.addEventListener('play', onPlay)
    el.addEventListener('pause', onPause)
    el.addEventListener('ended', onPause)
    el.addEventListener('loadedmetadata', onMeta)
    el.addEventListener('seeked', read)
    el.addEventListener('timeupdate', read)
    el.addEventListener('error', onError)
    el.addEventListener('ratechange', onRate)
    if (el.readyState >= 1) onMeta()
    return () => {
      cancelAnimationFrame(raf)
      el.removeEventListener('play', onPlay)
      el.removeEventListener('pause', onPause)
      el.removeEventListener('ended', onPause)
      el.removeEventListener('loadedmetadata', onMeta)
      el.removeEventListener('seeked', read)
      el.removeEventListener('timeupdate', read)
      el.removeEventListener('error', onError)
      el.removeEventListener('ratechange', onRate)
    }
  }, [el, setLoop])

  const actions = useMemo<PlayerActions>(() => {
    const seekTo = (ms: number) => {
      const v = videoRef.current
      if (!v) return
      const max = Number.isFinite(v.duration) && v.duration > 0 ? v.duration * 1000 : Number.MAX_SAFE_INTEGER
      const clamped = Math.min(Math.max(0, ms), max)
      v.currentTime = clamped / 1000
      setTimeMs(Math.round(clamped))
    }
    return {
      attach,
      seek(ms, opts) {
        const loop = loopRef.current
        if (loop && (ms < loop.start_ms || ms >= loop.end_ms)) setLoop(null)
        seekTo(ms)
        if (opts?.play && videoRef.current) safePlay(videoRef.current)
      },
      playClip(clip, key) {
        setLoop({ key, label: clip.label, start_ms: clip.start_ms, end_ms: clip.end_ms })
        seekTo(clip.start_ms)
        if (videoRef.current) safePlay(videoRef.current)
      },
      stopLoop() {
        setLoop(null)
      },
      toggle() {
        const v = videoRef.current
        if (!v) return
        if (v.paused) safePlay(v)
        else v.pause()
      },
      nudge(deltaMs) {
        const v = videoRef.current
        if (!v) return
        const target = Math.round(v.currentTime * 1000) + deltaMs
        const loop = loopRef.current
        if (loop && (target < loop.start_ms || target >= loop.end_ms)) setLoop(null)
        seekTo(target)
      },
      setRate(rate) {
        const v = videoRef.current
        if (v) v.playbackRate = rate
        setState((s) => ({ ...s, rate }))
      },
    }
  }, [attach, setLoop])

  return (
    <ActionsCtx.Provider value={actions}>
      <StateCtx.Provider value={state}>
        <TimeCtx.Provider value={timeMs}>{children}</TimeCtx.Provider>
      </StateCtx.Provider>
    </ActionsCtx.Provider>
  )
}

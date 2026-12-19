import type { KeyboardEvent } from 'react'
import { isStaticMode } from '../api'
import { formatRange, formatTime } from '../lib/meta'
import { usePlayer, usePlayerState, usePlayerTime } from '../lib/player-context'
import { BackIcon, CloseIcon, ForwardIcon, LoopIcon, PauseIcon, PlayIcon, SoundIcon } from './Icons'

const STEP_MS = 5000

function Scrubber() {
  const time = usePlayerTime()
  const { durationMs, loop } = usePlayerState()
  const { seek } = usePlayer()
  const max = Math.max(durationMs, 1)
  return (
    <div className="relative h-11">
      <div className="pointer-events-none absolute inset-x-0 top-1/2 h-2 -translate-y-1/2 rounded-full bg-steel-soft">
        <div className="h-full rounded-full bg-carrot" style={{ width: `${Math.min(100, (time / max) * 100)}%` }} />
        {loop && (
          <div
            className="absolute -top-1 h-4 rounded-sm border-2 border-turmeric"
            style={{ left: `${(loop.start_ms / max) * 100}%`, width: `${((loop.end_ms - loop.start_ms) / max) * 100}%` }}
          />
        )}
      </div>
      <input
        type="range"
        min={0}
        max={max}
        step={100}
        value={Math.min(time, max)}
        onChange={(e) => seek(Number(e.target.value))}
        aria-label="Seek"
        aria-valuetext={`${formatTime(time)} of ${formatTime(durationMs)}`}
        className="absolute inset-0 size-full cursor-pointer appearance-none bg-transparent opacity-0 focus-visible:opacity-100 [&::-moz-range-thumb]:size-5 [&::-webkit-slider-thumb]:size-5 [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:bg-carrot"
      />
      <span
        aria-hidden="true"
        className="pointer-events-none absolute top-1/2 size-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-surface bg-carrot"
        style={{ left: `${Math.min(100, (time / max) * 100)}%` }}
      />
    </div>
  )
}

function Clock() {
  const time = usePlayerTime()
  const { durationMs } = usePlayerState()
  return (
    <span className="min-w-0 truncate text-sm font-semibold text-ink tabular-nums" aria-live="off">
      {formatTime(time)}
      <span className="text-muted"> / {formatTime(durationMs)}</span>
    </span>
  )
}

const ctrl = 'tap grid place-items-center rounded-full text-ink hover:bg-surface-2'

export function VideoPlayer({ src, poster, title }: { src: string; poster?: string | null; title: string }) {
  const { attach, toggle, nudge, setRate, stopLoop } = usePlayer()
  const { playing, rate, loop, failed } = usePlayerState()

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement
    if (target.tagName === 'INPUT') return
    if (e.key === 'k' || (e.key === ' ' && target.tagName !== 'BUTTON')) {
      e.preventDefault()
      toggle()
    } else if (e.key === 'ArrowLeft' || e.key === 'j') {
      e.preventDefault()
      nudge(-STEP_MS)
    } else if (e.key === 'ArrowRight' || e.key === 'l') {
      e.preventDefault()
      nudge(STEP_MS)
    }
  }

  return (
    <div className="bg-surface shadow-[0_8px_24px_-16px_rgba(0,0,0,0.45)] lg:overflow-hidden lg:rounded-lg lg:border lg:border-line" onKeyDown={onKeyDown}>
      <div className="relative bg-[#120f0d]">
        <video
          ref={attach}
          src={src}
          poster={poster ?? undefined}
          playsInline
          preload="metadata"
          onClick={toggle}
          className="aspect-video max-h-[45dvh] w-full cursor-pointer bg-[#120f0d] object-contain lg:max-h-none"
          aria-label={`Original recording: ${title}`}
        />
        {failed && (
          <div className="absolute inset-0 grid place-items-center bg-[#120f0d] p-4 text-center text-sm text-white">
            <p>
              The video couldn’t load.
              {isStaticMode && (
                <span className="mt-1 block text-white/70">Run scripts/make-demo-media.sh to create the local demo video.</span>
              )}
            </p>
          </div>
        )}
        {!playing && !failed && (
          <button
            type="button"
            onClick={toggle}
            className="absolute right-3 bottom-3 grid size-14 place-items-center rounded-full bg-carrot text-on-carrot shadow-lg"
            aria-label="Play"
          >
            <PlayIcon size={26} />
          </button>
        )}
      </div>

      {loop && (
        <div className="flex items-center gap-2 bg-turmeric px-3 py-1 text-[#080a0a]">
          <LoopIcon size={16} className="shrink-0" />
          <p className="min-w-0 flex-1 truncate text-sm font-semibold">
            Looping: {loop.label} <span className="font-semibold tabular-nums">({formatRange(loop.start_ms, loop.end_ms)})</span>
          </p>
          <button
            type="button"
            onClick={stopLoop}
            className="tap -my-1 -mr-2 grid place-items-center rounded-full hover:bg-[#14211c]/10"
            aria-label="Stop looping"
          >
            <CloseIcon size={18} />
          </button>
        </div>
      )}

      <div className="px-2 pb-1 sm:px-3">
        <Scrubber />
        <div className="flex items-center gap-0.5">
          <button type="button" onClick={toggle} className={`${ctrl} bg-carrot text-on-carrot hover:bg-carrot-ink`} aria-label={playing ? 'Pause' : 'Play'}>
            {playing ? <PauseIcon size={20} /> : <PlayIcon size={20} />}
          </button>
          <button type="button" onClick={() => nudge(-STEP_MS)} className={`${ctrl} relative`} aria-label="Back 5 seconds">
            <BackIcon size={22} />
            <span className="absolute text-[0.6rem] font-semibold">5</span>
          </button>
          <button type="button" onClick={() => nudge(STEP_MS)} className={`${ctrl} relative`} aria-label="Forward 5 seconds">
            <ForwardIcon size={22} />
            <span className="absolute text-[0.6rem] font-semibold">5</span>
          </button>
          <div role="group" aria-label="Playback speed" className="ml-1 flex rounded-full bg-surface-2 p-0.5">
            {[0.5, 1].map((r) => (
              <button
                key={r}
                type="button"
                aria-pressed={rate === r}
                onClick={() => setRate(r)}
                className={`h-10 min-w-11 rounded-full px-2 text-sm font-semibold ${rate === r ? 'bg-ink text-bg' : 'text-ink-2'}`}
              >
                {r === 0.5 ? '0.5×' : '1×'}
              </button>
            ))}
          </div>
          <div className="ml-auto flex min-w-0 items-center gap-1.5 pl-1">
            <Clock />
            <SoundIcon size={16} className="hidden shrink-0 text-muted sm:block" />
            <span className="hidden text-xs text-muted sm:inline">Original sound</span>
          </div>
        </div>
      </div>
    </div>
  )
}

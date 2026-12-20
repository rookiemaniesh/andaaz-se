import { useMemo, useState, type MouseEvent } from 'react'
import { formatRange, formatTime, langOf, SOURCE_KIND } from '../lib/meta'
import { usePlayer, usePlayerState, usePlayerTime } from '../lib/player-context'
import { useRecipe } from '../lib/recipe-context'
import type { RecipeStep, SourceKind } from '../types'
import { EvidenceList } from './Evidence'
import { packRows } from '../lib/timeline'

const LANES: { kind: SourceKind; label: string }[] = [
  { kind: 'speech', label: 'Said' },
  { kind: 'observation', label: 'Seen' },
  { kind: 'displayed_text', label: 'Printed' },
]

const ROW_H = 30

function Playhead({ durationMs }: { durationMs: number }) {
  const t = usePlayerTime()
  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-y-0 z-20 w-0.5 bg-ink"
      style={{ left: `${Math.min(100, (t / durationMs) * 100)}%` }}
    >
      <span className="absolute -top-1 -left-[5px] size-3 rounded-full bg-ink" />
    </div>
  )
}

interface Props {
  selectedStep: RecipeStep | null
  selectedIds: Set<string>
  onClearSelection?: () => void
}

export function EvidenceTimeline({ selectedStep, selectedIds, onClearSelection }: Props) {
  const { recipe, translations, showTranslation } = useRecipe()
  const { seek } = usePlayer()
  const { durationMs: playerDuration } = usePlayerState()
  const [focusId, setFocusId] = useState<string | null>(null)
  const [zoom, setZoom] = useState(false)

  const entries = useMemo(
    () => Object.entries(recipe.source_index ?? {}).map(([id, e]) => ({ id, ...e })),
    [recipe.source_index],
  )
  const lastEnd = entries.reduce((m, e) => Math.max(m, e.end_ms), 0)
  const durationMs = Math.max(playerDuration, lastEnd, 1)
  const gaps = entries.filter((e) => e.kind === 'gap')
  const lanes = LANES.map((l) => ({ ...l, ...packRows(entries.filter((e) => e.kind === l.kind)) })).filter(
    (l) => l.segs.length > 0 || l.kind !== 'displayed_text',
  )
  const pct = (ms: number) => `${(ms / durationMs) * 100}%`
  const ticks: number[] = []
  const tickEvery = durationMs > 600_000 ? 120_000 : 30_000
  for (let t = 0; t <= durationMs; t += tickEvery) ticks.push(t)
  const milestones = selectedStep?.milestones ?? []
  const hasSelection = selectedIds.size > 0
  const focus = focusId ? recipe.source_index?.[focusId] : null

  const onTrackClick = (e: MouseEvent<HTMLDivElement>) => {
    if (e.target !== e.currentTarget) return
    const rect = e.currentTarget.getBoundingClientRect()
    const ratio = (e.clientX - rect.left) / rect.width
    seek(Math.round(ratio * durationMs))
  }

  return (
    <section aria-labelledby="timeline-title" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="timeline-title" className="text-xl">
            Evidence timeline
          </h2>
          <p className="text-sm text-muted">What Dadi said and what the camera saw, on one clock. Tap to jump.</p>
        </div>
        <button
          type="button"
          aria-pressed={zoom}
          onClick={() => setZoom((z) => !z)}
          className="tap rounded-full border border-line px-3 text-sm font-semibold text-ink-2 hover:border-steel"
        >
          {zoom ? 'Fit to width' : 'Zoom in'}
        </button>
      </div>

      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-ink-2" aria-label="Legend">
        <li className="flex items-center gap-1.5">
          <span className="inline-block h-3 w-5 rounded-sm bg-carrot-soft ring-1 ring-carrot/40" /> Said
        </li>
        <li className="flex items-center gap-1.5">
          <span className="inline-block h-3 w-5 rounded-sm bg-steel-soft ring-1 ring-steel/40" /> Seen
        </li>
        <li className="flex items-center gap-1.5">
          <span className="inline-block h-3 w-5 rounded-sm bg-[repeating-linear-gradient(45deg,var(--line)_0_3px,transparent_3px_7px)] ring-1 ring-line" />{' '}
          Gap in the video
        </li>
        {hasSelection && (
          <li className="flex items-center gap-1.5">
            <span className="inline-block h-3 w-5 rounded-sm bg-carrot" /> Step {selectedStep?.order}
          </li>
        )}
      </ul>

      <div className="overflow-x-auto rounded-lg border border-line bg-surface" tabIndex={-1}>
        <div className="flex" style={{ minWidth: zoom ? `${Math.round(durationMs / 1000) * 7 + 64}px` : undefined }}>
          <div className="sticky left-0 z-30 w-14 shrink-0 border-r border-line bg-surface text-xs font-semibold text-muted">
            <div className="h-6" />
            {lanes.map((l) => (
              <div key={l.kind} className="flex items-center px-2" style={{ height: l.rows * ROW_H + 8 }}>
                {l.label}
              </div>
            ))}
          </div>
          <div className="relative min-w-0 flex-1">
            <div className="relative h-6 border-b border-line text-[0.7rem] text-muted tabular-nums">
              {ticks.map((t) => (
                <span key={t} className="absolute top-1 -translate-x-1/2 first:translate-x-0" style={{ left: pct(t) }}>
                  {formatTime(t)}
                </span>
              ))}
            </div>
            <div className="relative">
              {gaps.map((g) => (
                <button
                  key={g.id}
                  type="button"
                  onClick={() => {
                    setFocusId(g.id)
                    seek(g.start_ms)
                  }}
                  aria-label={`Gap ${formatRange(g.start_ms, g.end_ms)}: ${g.text ?? ''}`}
                  className={`absolute inset-y-0 z-0 min-w-1.5 bg-[repeating-linear-gradient(45deg,var(--line)_0_3px,transparent_3px_7px)] ${
                    selectedIds.has(g.id) ? 'ring-2 ring-turmeric ring-inset' : ''
                  }`}
                  style={{ left: pct(g.start_ms), width: pct(g.end_ms - g.start_ms) }}
                />
              ))}
              {lanes.map((l) => (
                <div
                  key={l.kind}
                  className="relative border-b border-line/60 last:border-b-0"
                  style={{ height: l.rows * ROW_H + 8 }}
                  onClick={onTrackClick}
                >
                  {l.segs.map((s) => {
                    const on = selectedIds.has(s.id)
                    const base = l.kind === 'speech' ? 'bg-carrot-soft text-carrot-ink' : 'bg-steel-soft text-ink'
                    return (
                      <button
                        key={s.id}
                        type="button"
                        onClick={() => {
                          setFocusId(s.id)
                          seek(s.start_ms)
                        }}
                        aria-label={`${SOURCE_KIND[s.kind]} ${formatRange(s.start_ms, s.end_ms)}: ${s.text ?? s.id}`}
                        aria-pressed={focusId === s.id}
                        className={`absolute z-10 overflow-hidden rounded-md px-1 text-left text-[0.65rem] leading-[22px] font-semibold whitespace-nowrap ${
                          on ? 'bg-carrot text-on-carrot' : base
                        } ${hasSelection && !on ? 'opacity-45' : ''} ${focusId === s.id ? 'ring-2 ring-ink' : ''}`}
                        style={{
                          left: pct(s.start_ms),
                          width: `max(6px, calc(${pct(s.end_ms - s.start_ms)} - 2px))`,
                          top: 4 + s.row * ROW_H,
                          height: ROW_H - 6,
                        }}
                      >
                        {s.id}
                      </button>
                    )
                  })}
                </div>
              ))}
              {milestones.map((m) => (
                <span
                  key={m.frame_id}
                  aria-hidden="true"
                  className="absolute -top-1.5 z-20 size-3 -translate-x-1/2 rotate-45 bg-turmeric ring-2 ring-surface"
                  style={{ left: pct(m.pts_ms) }}
                />
              ))}
              <Playhead durationMs={durationMs} />
            </div>
          </div>
        </div>
      </div>

      {focus && focusId && (
        <div className="rounded-lg bg-surface-2 p-3" aria-live="polite">
          <p className="eyebrow">
            {SOURCE_KIND[focus.kind]} · {formatRange(focus.start_ms, focus.end_ms)} · {focusId}
          </p>
          {focus.kind === 'speech' && focus.text ? (
            <q lang={langOf(focus.text)} className="mt-1 block text-ink">
              {focus.text}
            </q>
          ) : (
            <p className="mt-1 text-ink">{focus.text}</p>
          )}
          {focus.kind === 'speech' && showTranslation && translations[focusId] && (
            <p className="text-sm text-muted">{translations[focusId]}</p>
          )}
        </div>
      )}

      {selectedStep && (
        <div className="rounded-lg border border-line bg-surface p-3">
          <div className="flex items-start justify-between gap-2">
            <p className="font-semibold text-ink">
              <span className="text-muted">Evidence for step {selectedStep.order}:</span> {selectedStep.beginner_wording}
            </p>
            {onClearSelection && (
              <button
                type="button"
                onClick={onClearSelection}
                className="tap -my-2 -mr-2 shrink-0 rounded-full px-2 text-sm font-semibold text-muted hover:text-ink"
              >
                Clear
              </button>
            )}
          </div>
          <div className="mt-2">
            <EvidenceList ids={[...selectedIds]} compact />
          </div>
        </div>
      )}
    </section>
  )
}

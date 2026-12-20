import { useId, useState } from 'react'
import { formatRange, formatTime, langOf, PROVENANCE, SOURCE_KIND } from '../lib/meta'
import { usePlayer, usePlayerState } from '../lib/player-context'
import { formatQuantity, INSTRUCTIONAL_STATUS, quantityNote } from '../lib/quantity'
import { useRecipe } from '../lib/recipe-context'
import type { Provenance, Quantity, QuantityResolution } from '../types'
import { ChevronIcon, PlayIcon } from './Icons'
import { ProvenanceBadge } from './ProvenanceBadge'

export function TimeButton({ ms, label, className = '' }: { ms: number; label?: string; className?: string }) {
  const { seek } = usePlayer()
  const { available } = usePlayerState()
  if (!available) {
    return (
      <span className={`inline-flex min-h-11 items-center px-2.5 text-sm font-semibold text-muted tabular-nums ${className}`}>
        {formatTime(ms)}
      </span>
    )
  }
  return (
    <button
      type="button"
      onClick={() => seek(ms, { play: true })}
      className={`tap inline-flex items-center gap-1 rounded-full px-2.5 text-sm font-semibold text-carrot-ink tabular-nums transition-colors hover:bg-carrot-soft ${className}`}
      aria-label={`${label ?? 'Play from'} ${formatTime(ms)}`}
    >
      <PlayIcon size={12} />
      {formatTime(ms)}
    </button>
  )
}

const KIND_STYLE: Record<string, string> = {
  speech: 'bg-carrot-soft text-carrot-ink',
  observation: 'bg-steel-soft text-ink',
  displayed_text: 'bg-steel-soft text-ink',
  gap: 'bg-surface-2 text-muted',
}

/** Quotes and observations behind a value, each with a jump to its moment. */
export function EvidenceList({ ids, compact = false }: { ids: string[]; compact?: boolean }) {
  const { recipe, translations, showTranslation } = useRecipe()
  const index = recipe.source_index ?? {}
  const unique = [...new Set(ids)]
  const known = unique
    .map((id) => ({ id, entry: index[id] }))
    .sort((a, b) => (a.entry?.start_ms ?? Infinity) - (b.entry?.start_ms ?? Infinity))
  if (known.length === 0) return <p className="text-sm text-muted">No linked evidence.</p>
  return (
    <ul className={`flex flex-col ${compact ? 'gap-1.5' : 'gap-2'}`}>
      {known.map(({ id, entry }) => (
        <li key={id} className="flex items-start gap-2">
          {entry ? (
            <>
              <TimeButton ms={entry.start_ms} className="-my-1.5 shrink-0" />
              <div className="min-w-0 flex-1 pt-0.5">
                <span
                  className={`mr-1.5 inline-block rounded px-1.5 text-[0.72rem] font-semibold tracking-wide uppercase ${KIND_STYLE[entry.kind]}`}
                >
                  {SOURCE_KIND[entry.kind]}
                </span>
                {entry.kind === 'speech' && entry.text ? (
                  <q lang={langOf(entry.text)} className="text-ink">
                    {entry.text}
                  </q>
                ) : (
                  <span className="text-ink-2">{entry.text ?? id}</span>
                )}
                {entry.kind === 'speech' && showTranslation && translations[id] && (
                  <span className="mt-0.5 block text-sm text-muted">{translations[id]}</span>
                )}
                <span className="sr-only"> ({formatRange(entry.start_ms, entry.end_ms)})</span>
              </div>
            </>
          ) : (
            <span className="text-sm text-muted">{id}: not in the source index</span>
          )}
        </li>
      ))}
    </ul>
  )
}

interface AmountProps {
  name: string
  display: string
  provenance: Provenance
  quantity: Quantity
  evidenceIds?: string[]
  resolution?: QuantityResolution
  notes?: string[]
  extra?: string
  size?: 'md' | 'lg'
}

/** A protected amount: Dadi's value as a chip plus its source, with tap-to-reveal evidence. */
export function AmountRow({ name, display, provenance, quantity, evidenceIds = [], resolution, notes, extra, size = 'md' }: AmountProps) {
  const [open, setOpen] = useState(false)
  const panelId = useId()
  const { batches } = useRecipe()
  const recordedAs = formatQuantity(quantity, batches)
  const note = quantityNote(quantity)
  const status = resolution?.instructional_status
  const neutral = provenance === 'unresolved'
  return (
    <div className={`rounded-lg transition-colors duration-200 ${open ? 'bg-surface-2' : ''}`}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((o) => !o)}
        className="tap flex w-full items-center gap-x-2.5 rounded-lg px-2.5 py-1.5 text-left transition-colors duration-150 hover:bg-surface-2"
      >
        <span className="min-w-0 flex-1">
          <span className={`block font-semibold text-ink ${size === 'lg' ? 'text-[1.05rem]' : ''}`}>{name}</span>
          {extra && <span className="block text-sm text-muted">{extra}</span>}
        </span>
        <span className="flex shrink-0 flex-col items-end gap-1 sm:flex-row sm:items-center sm:gap-2">
          {display?.trim() && (
            <span
              className={`rounded-md px-2 py-0.5 text-right text-[0.95rem] font-semibold ${
                neutral ? 'bg-surface text-muted italic' : 'bg-carrot-soft text-carrot-ink'
              }`}
              data-testid="amount"
            >
              {display}
            </span>
          )}
          <ProvenanceBadge provenance={provenance} />
        </span>
        <ChevronIcon size={18} className={`shrink-0 text-muted transition-transform duration-200 ease-out ${open ? 'rotate-180' : ''}`} />
      </button>
      <div id={panelId} role="region" aria-label={`Evidence for ${name}`} hidden={!open} className="px-3 pt-1 pb-3">
        <p className="text-sm text-ink-2">
          <strong className="text-ink">{PROVENANCE[provenance]?.label ?? provenance}:</strong>{' '}
          {PROVENANCE[provenance]?.description}
          {note ? ` ${note}` : ''}
        </p>
        {display?.trim() && recordedAs !== display && (
          <p className="mt-1 text-sm text-ink-2">
            <span className="text-muted">Recorded as:</span> {recordedAs}
          </p>
        )}
        {status && <p className="mt-1 text-sm font-semibold text-ink-2">{INSTRUCTIONAL_STATUS[status]}</p>}
        {notes && notes.length > 0 && (
          <ul className="mt-1 list-disc pl-5 text-sm text-ink-2">
            {notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        )}
        <div className="mt-2">
          <EvidenceList ids={evidenceIds} compact />
        </div>
      </div>
    </div>
  )
}

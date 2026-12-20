import type { ReactNode } from 'react'
import { PROVENANCE } from '../lib/meta'
import type { Provenance } from '../types'
import { EyeIcon, QuestionIcon, QuoteIcon, WarnIcon } from './Icons'

const TONE: Record<string, string> = {
  said: 'bg-tomato text-edge border-edge',
  seen: 'bg-lavender text-edge border-edge',
  printed: 'bg-cream text-edge border-edge',
  derived: 'bg-lime text-edge border-edge',
  suggested: 'bg-transparent text-ink-2 border-edge border-dashed',
  unresolved: 'bg-surface-2 text-muted border-muted border-dashed',
  conflict: 'bg-yolk text-edge border-edge',
}

const GLYPH: Record<string, ReactNode> = {
  said: <QuoteIcon size={13} strokeWidth={2.6} />,
  seen: <EyeIcon size={13} strokeWidth={2.6} />,
  printed: <span className="text-[0.7rem] font-semibold">Aa</span>,
  derived: <span className="text-[0.85rem] leading-none font-semibold">=</span>,
  suggested: <span className="text-[0.85rem] leading-none font-semibold">~</span>,
  unresolved: <QuestionIcon size={13} strokeWidth={2.6} />,
  conflict: <WarnIcon size={13} strokeWidth={2.6} />,
}

export function ProvenanceBadge({ provenance, className = '' }: { provenance: Provenance; className?: string }) {
  const meta = PROVENANCE[provenance] ?? PROVENANCE.unresolved
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1 rounded-md border-2 px-1.5 py-px text-[0.72rem] leading-tight font-extrabold tracking-wide uppercase ${TONE[meta.tone]} ${className}`}
      title={meta.description}
      data-provenance={provenance}
    >
      {GLYPH[meta.tone]}
      {meta.label}
    </span>
  )
}

export function SuggestionTag({ children = 'Suggested' }: { children?: ReactNode }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-1 rounded-md border-2 border-dashed border-edge px-1.5 py-px text-[0.72rem] leading-tight font-extrabold tracking-wide text-ink-2 uppercase">
      <span className="text-[0.85rem] leading-none font-semibold">~</span>
      {children}
    </span>
  )
}

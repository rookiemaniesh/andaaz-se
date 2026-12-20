import type { ReactNode } from 'react'
import { PROVENANCE } from '../lib/meta'
import type { Provenance } from '../types'
import { EyeIcon, QuestionIcon, QuoteIcon, WarnIcon } from './Icons'

const TONE: Record<string, string> = {
  said: 'bg-carrot text-on-carrot border-carrot',
  seen: 'bg-steel text-on-steel border-steel',
  printed: 'bg-transparent text-ink border-steel',
  derived: 'bg-turmeric-soft text-turmeric-ink border-turmeric',
  suggested: 'bg-transparent text-ink-2 border-steel border-dashed',
  unresolved: 'bg-surface-2 text-muted border-line border-dashed',
  conflict: 'bg-chili-soft text-chili border-chili',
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
      className={`inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[0.74rem] leading-tight font-semibold ${TONE[meta.tone]} ${className}`}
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
    <span className="inline-flex shrink-0 items-center gap-1 rounded-full border border-dashed border-steel px-2 py-0.5 text-[0.74rem] leading-tight font-semibold text-ink-2">
      <span className="text-[0.85rem] leading-none font-semibold">~</span>
      {children}
    </span>
  )
}

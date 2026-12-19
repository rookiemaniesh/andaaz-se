import { useState } from 'react'
import { clipKey, CUE_CHANNEL, CUE_STATUS, formatRange, formatTime, langOf, STEP_STATUS } from '../lib/meta'
import { usePlayer, usePlayerState } from '../lib/player-context'
import { useRecipe } from '../lib/recipe-context'
import { useFrameUrl } from '../lib/useFrameUrl'
import type { ClipRef, MilestoneFrame, RecipeStep, SensoryCue } from '../types'
import { AmountRow, TimeButton } from './Evidence'
import {
  CheckIcon,
  EarIcon,
  EyeIcon,
  FilmIcon,
  HandIcon,
  LoopIcon,
  NoseIcon,
  PlayIcon,
  QuestionIcon,
  StopHandIcon,
  TongueIcon,
  WarnIcon,
} from './Icons'
import { SuggestionTag } from './ProvenanceBadge'

/** How we know the step happened: icon-only badges, the words live in the accessible label. */
function HowKnown({ step }: { step: RecipeStep }) {
  const s = step.execution_status
  const basis = step.execution_basis ?? []
  if (!s || s === 'negated' || s === 'optional' || s === 'conditional') return null
  const marks: { key: string; Icon: typeof EarIcon; label: string; dashed?: boolean }[] = []
  if (s === 'planned') {
    marks.push({ key: 'plan', Icon: EarIcon, label: 'Dadi says she will do this; the video does not show it', dashed: true })
  } else {
    if (s === 'reported_completed' || basis.includes('reported'))
      marks.push({ key: 'said', Icon: EarIcon, label: 'Dadi says she did this' })
    if (s === 'observed') marks.push({ key: 'seen', Icon: EyeIcon, label: 'Seen in the video' })
  }
  if (s === 'disputed' || s === 'unknown')
    marks.push({ key: 'unsure', Icon: QuestionIcon, label: 'Not sure this happened; see open questions' })
  if (marks.length === 0) return null
  return (
    <span className="mt-1 inline-flex gap-1">
      {marks.map(({ key, Icon, label, dashed }) => (
        <span
          key={key}
          role="img"
          aria-label={label}
          title={label}
          data-testid={`how-${key}`}
          className={`grid size-6 place-items-center rounded-full text-ink-2 ${
            dashed ? 'border-[1.5px] border-dashed border-steel' : 'bg-line'
          }`}
        >
          <Icon size={14} />
        </span>
      ))}
    </span>
  )
}

const CHANNEL_ICON = {
  sight: EyeIcon,
  smell: NoseIcon,
  sound: EarIcon,
  touch: HandIcon,
  taste: TongueIcon,
  unknown: QuestionIcon,
} as const

const CLIP_KIND: Record<ClipRef['kind'], string> = {
  demonstration: 'Watch Dadi do it',
  state_before: 'Before',
  state_after: 'Result',
  pointing: 'Dadi shows',
  group: 'Sequence',
  speech: 'Hear Dadi',
}


function ReplayButton({ clip, clipId }: { clip: ClipRef; clipId: string }) {
  const { playClip, stopLoop } = usePlayer()
  const { loop, available } = usePlayerState()
  const active = loop?.key === clipId
  return (
    <button
      type="button"
      disabled={!available}
      aria-pressed={active}
      onClick={() => (active ? stopLoop() : playClip(clip, clipId))}
      className={`tap flex w-full items-center gap-3 rounded-2xl border-2 px-3 py-2 text-left sm:w-auto ${
        active ? 'border-carrot bg-carrot text-on-carrot' : 'border-line bg-surface enabled:hover:border-carrot disabled:opacity-60'
      }`}
    >
      <span
        className={`grid size-8 shrink-0 place-items-center rounded-full ${active ? 'bg-on-carrot text-carrot' : 'bg-carrot text-on-carrot'}`}
      >
        {active ? <LoopIcon size={16} /> : <PlayIcon size={14} />}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block leading-tight font-bold">{clip.label}</span>
        <span className={`block text-sm tabular-nums ${active ? 'opacity-90' : 'text-muted'}`}>
          {!available ? 'No video for this recording' : active ? 'Looping · tap to stop' : CLIP_KIND[clip.kind]} ·{' '}
          {formatRange(clip.start_ms, clip.end_ms)}
        </span>
      </span>
    </button>
  )
}

function StopCondition({ cue }: { cue: SensoryCue }) {
  const Icon = CHANNEL_ICON[cue.channel] ?? QuestionIcon
  const fromDadi = cue.status !== 'suggested_check' && cue.reporter !== 'system'
  return (
    <div className="overflow-hidden rounded-2xl border border-line">
      <div className={`flex gap-3 p-3 ${fromDadi ? 'bg-turmeric-soft' : 'bg-surface-2'}`}>
        <span className="grid size-10 shrink-0 place-items-center rounded-full bg-turmeric text-[#1f1a17]">
          <Icon size={20} />
        </span>
        <div className="min-w-0">
          <p className="eyebrow">How Dadi judged it · {CUE_CHANNEL[cue.channel]}</p>
          {fromDadi ? (
            <p className="mt-0.5 text-[1.05rem] text-ink">
              <q lang={langOf(cue.phrase)} className="font-bold">
                {cue.phrase}
              </q>
              {cue.interpretation && <span className="text-ink-2">: {cue.interpretation}</span>}
            </p>
          ) : (
            <p className="mt-0.5 text-ink-2">Dadi didn’t describe a cue here.</p>
          )}
          <p className="mt-0.5 text-sm text-muted">{CUE_STATUS[cue.status]}</p>
        </div>
      </div>
      {cue.beginner_check && (
        <div className="flex gap-3 border-t border-dashed border-line bg-surface p-3">
          <span className="grid size-10 shrink-0 place-items-center rounded-full border-2 border-dashed border-steel text-ink-2">
            <CheckGlyph />
          </span>
          <div className="min-w-0">
            <p className="flex flex-wrap items-center gap-2">
              <span className="eyebrow">Your check</span>
              <SuggestionTag>Suggestion, not Dadi’s words</SuggestionTag>
            </p>
            <p className="mt-0.5 text-ink">{cue.beginner_check}</p>
          </div>
        </div>
      )}
    </div>
  )
}

function CheckGlyph() {
  return <CheckIcon size={18} />
}

export function MilestoneCard({ milestone }: { milestone: MilestoneFrame }) {
  const { recordingId } = useRecipe()
  const { url, failed } = useFrameUrl(recordingId, milestone.frame_id, milestone.ref)
  const [broken, setBroken] = useState(false)
  const crop = milestone.crop
  return (
    <figure className="overflow-hidden rounded-2xl border border-line bg-surface">
      <div className="relative aspect-video bg-steel-soft">
        {url && !broken ? (
          <img
            src={url}
            alt={`Frame from the video at ${formatTime(milestone.pts_ms)}: ${milestone.label}`}
            loading="lazy"
            onError={() => setBroken(true)}
            className="size-full object-cover"
          />
        ) : (
          <div className="grid size-full place-items-center p-4 text-center text-sm text-muted">
            {failed || broken ? 'Frame not available' : 'Loading frame…'}
          </div>
        )}
        {crop && (
          <span
            aria-hidden="true"
            className="absolute rounded-md border-[3px] border-turmeric"
            style={{ left: `${crop.x * 100}%`, top: `${crop.y * 100}%`, width: `${crop.w * 100}%`, height: `${crop.h * 100}%` }}
          />
        )}
        <span className="absolute top-2 left-2 rounded-full bg-[#1f1a17]/80 px-2 py-0.5 text-xs font-bold text-white">
          Real frame · {formatTime(milestone.pts_ms)}
        </span>
      </div>
      <figcaption className="p-3">
        <div className="flex items-start justify-between gap-2">
          <p className="font-semibold text-ink">{milestone.label}</p>
          <TimeButton ms={milestone.pts_ms} label="Jump to" className="-my-1.5 -mr-1 shrink-0" />
        </div>
        {milestone.gap_warning && (
          <p className="mt-2 flex gap-2 rounded-xl bg-turmeric-soft p-2.5 text-sm text-ink">
            <WarnIcon size={18} className="mt-0.5 shrink-0 text-turmeric-ink" />
            <span>
              <strong>Gap in the video.</strong> {milestone.gap_warning}
            </span>
          </p>
        )}
      </figcaption>
    </figure>
  )
}

function NeutralList({ title, items, icon }: { title: string; items: string[]; icon: 'question' | 'film' }) {
  if (items.length === 0) return null
  const Icon = icon === 'question' ? QuestionIcon : FilmIcon
  return (
    <div className="rounded-2xl border border-dashed border-line bg-surface-2/60 p-3">
      <p className="eyebrow flex items-center gap-1.5">
        <Icon size={15} />
        {title}
      </p>
      <ul className="mt-1 flex flex-col gap-1 text-[0.97rem] text-ink-2">
        {items.map((u) => (
          <li key={u}>{u}</li>
        ))}
      </ul>
    </div>
  )
}

interface StepCardProps {
  step: RecipeStep
  number: number
  selected?: boolean
  onSelect?: (id: string) => void
  onShowEvidence?: (id: string) => void
}

export function StepCard({ step, number, selected = false, onSelect, onShowEvidence }: StepCardProps) {
  const { showTranslation, stepsById } = useRecipe()
  const status = step.status ?? 'required'
  const statusMeta = status === 'required' ? null : STEP_STATUS[status]
  const prohibited = status === 'prohibited'
  const soft = status === 'optional' || status === 'conditional'
  const prereqs = (step.prerequisites ?? []).map((id) => stepsById[id]).filter(Boolean)
  const outcomes = [
    step.intended_outcome && { k: 'Aim', v: step.intended_outcome },
    step.reported_outcome && { k: 'Dadi says', v: step.reported_outcome },
    step.observed_outcome && { k: 'Seen', v: step.observed_outcome },
  ].filter(Boolean) as { k: string; v: string }[]

  return (
    <article
      id={`step-${step.id}`}
      aria-labelledby={`step-${step.id}-title`}
      onClick={() => onSelect?.(step.id)}
      onFocus={() => onSelect?.(step.id)}
      className={`scroll-mt-[calc(min(56.25vw,45dvh)+7rem)] rounded-3xl border-2 p-4 sm:p-5 lg:scroll-mt-6 ${prohibited ? 'bg-steel-soft' : 'bg-surface'} ${
        selected ? 'border-carrot' : soft ? 'border-line' : 'border-transparent'
      } ${soft ? 'border-dashed' : ''}`}
    >
      <header className="flex items-start gap-3">
        <span
          className={`grid size-11 shrink-0 place-items-center rounded-2xl font-display text-xl font-bold ${
            prohibited ? 'bg-steel text-on-steel' : 'bg-carrot text-on-carrot'
          }`}
          aria-hidden="true"
        >
          {prohibited ? <StopHandIcon size={22} /> : number}
        </span>
        <div className="min-w-0 flex-1">
          {statusMeta && (
            <p
              className={`mb-1 inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-sm font-bold ${
                prohibited ? 'bg-steel text-on-steel' : 'border-[1.5px] border-dashed border-steel text-ink-2'
              }`}
            >
              {statusMeta.label}
            </p>
          )}
          <h3 id={`step-${step.id}-title`} className="text-[1.3rem] text-ink sm:text-[1.4rem]">
            <span className="sr-only">Step {number}: </span>
            {step.beginner_wording}
          </h3>
          <HowKnown step={step} />
          {prereqs.length > 0 && (
            <p className="mt-1 text-sm text-muted">After step {prereqs.map((p) => p.order).join(' and ')}</p>
          )}
        </div>
      </header>

      <div className="mt-4 flex flex-col gap-4">
        {(step.ingredients ?? []).length > 0 && (
          <section aria-label="Amounts">
            <p className="eyebrow mb-1">Amounts</p>
            <div className="-mx-2.5 flex flex-col">
              {step.ingredients!.map((u, i) => (
                <AmountRow
                  key={`${u.batch_id ?? u.name}-${i}`}
                  name={u.name}
                  display={u.display}
                  provenance={u.provenance}
                  quantity={u.quantity}
                  evidenceIds={u.evidence_ids}
                  resolution={u.resolution}
                />
              ))}
            </div>
          </section>
        )}

        {(step.original_wording ?? []).length > 0 && (
          <section aria-label="In Dadi’s words" className="rounded-2xl bg-carrot-soft p-3">
            <p className="eyebrow">In Dadi’s words</p>
            <ul className="mt-1 flex flex-col gap-2">
              {step.original_wording!.map((w, i) => (
                <WordingLine key={`${w.evidence_id}-${i}`} evidenceId={w.evidence_id} text={w.text} translation={showTranslation ? w.translation_en : null} />
              ))}
            </ul>
          </section>
        )}

        {step.stop_condition && <StopCondition cue={step.stop_condition} />}

        {(step.replay ?? []).length > 0 && (
          <section aria-label="Replays">
            <p className="eyebrow mb-1.5">Replay Dadi’s hands</p>
            <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
              {step.replay!.map((clip, i) => (
                <ReplayButton key={clipKey(step.id, i)} clip={clip} clipId={clipKey(step.id, i)} />
              ))}
            </div>
          </section>
        )}

        {(step.milestones ?? []).length > 0 && (
          <div className="grid gap-3 sm:grid-cols-2">
            {step.milestones!.map((m) => (
              <MilestoneCard key={m.frame_id} milestone={m} />
            ))}
          </div>
        )}

        {(step.beginner_checks ?? []).length > 0 && (
          <div className="rounded-2xl border-2 border-dashed border-line p-3">
            <p className="flex flex-wrap items-center gap-2">
              <span className="eyebrow">Tip for beginners</span>
              <SuggestionTag />
            </p>
            <ul className="mt-1 flex flex-col gap-1 text-ink">
              {step.beginner_checks!.map((c) => (
                <li key={c}>{c}</li>
              ))}
            </ul>
          </div>
        )}

        {outcomes.length > 0 && (
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[0.97rem]">
            {outcomes.map((o) => (
              <div key={o.k} className="contents">
                <dt className="font-semibold text-muted">{o.k}</dt>
                <dd className="text-ink-2">{o.v}</dd>
              </div>
            ))}
          </dl>
        )}

        <NeutralList title="Not known from the video" items={step.unresolved ?? []} icon="question" />
        <NeutralList title="No replay" items={step.unavailable_reasons ?? []} icon="film" />

        {onShowEvidence && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              onShowEvidence(step.id)
            }}
            className="tap self-start rounded-full px-1 text-sm font-bold text-carrot-ink underline decoration-2 underline-offset-4 lg:hidden"
          >
            See this step on the evidence timeline
          </button>
        )}
      </div>
    </article>
  )
}

function WordingLine({ evidenceId, text, translation }: { evidenceId: string; text: string; translation?: string | null }) {
  const { recipe } = useRecipe()
  const entry = recipe.source_index?.[evidenceId]
  return (
    <li className="flex items-start gap-2">
      <div className="min-w-0 flex-1">
        <q lang={langOf(text)} className="text-[1.08rem] leading-snug font-medium text-ink">
          {text}
        </q>
        {translation && (
          <span lang="en" className="mt-0.5 block text-[0.95rem] text-ink-2">
            {translation}
          </span>
        )}
      </div>
      {entry && <TimeButton ms={entry.start_ms} label="Hear Dadi at" className="-my-1 shrink-0" />}
    </li>
  )
}

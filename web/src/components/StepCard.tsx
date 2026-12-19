import { useState } from 'react'
import { clipKey, CUE_CHANNEL, CUE_STATUS, formatRange, formatTime, langOf, STEP_STATUS } from '../lib/meta'
import { usePlayer, usePlayerState } from '../lib/player-context'
import { useRecipe } from '../lib/recipe-context'
import { useFrameUrl } from '../lib/useFrameUrl'
import type { ClipRef, MilestoneFrame, RecipeStep, SensoryCue } from '../types'
import { AmountRow, TimeButton } from './Evidence'
import {
  CheckIcon,
  ChevronIcon,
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
          className={`grid size-5 place-items-center rounded-full text-ink-2 ${
            dashed ? 'border border-dashed border-steel' : 'bg-surface-2'
          }`}
        >
          <Icon size={12} />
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
      className={`flex w-full items-center gap-2.5 rounded-md border px-2.5 py-1.5 text-left transition-colors duration-100 sm:w-auto ${
        active ? 'border-carrot bg-carrot-soft text-ink' : 'border-line bg-surface enabled:hover:bg-surface-2 disabled:opacity-60'
      }`}
    >
      <span
        className="grid size-6 shrink-0 place-items-center rounded bg-carrot text-on-carrot"
      >
        {active ? <LoopIcon size={13} /> : <PlayIcon size={11} />}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block text-[0.9rem] leading-tight font-medium">{clip.label}</span>
        <span className="block text-xs text-muted tabular-nums">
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
    <div className="overflow-hidden rounded-lg border border-line">
      <div className={`flex gap-3 p-3.5 ${fromDadi ? 'bg-turmeric-soft' : 'bg-surface-2'}`}>
        <span className="grid size-10 shrink-0 place-items-center rounded-full bg-turmeric text-[#080a0a]">
          <Icon size={20} />
        </span>
        <div className="min-w-0">
          <p className="eyebrow">How Dadi judged it · {CUE_CHANNEL[cue.channel]}</p>
          {fromDadi ? (
            <p className="mt-0.5 text-[1.02rem] text-ink">
              <q lang={langOf(cue.phrase)} className="font-semibold">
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
    <figure className="overflow-hidden rounded-lg border border-line bg-surface ">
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
            className="absolute rounded-md border-2 border-turmeric"
            style={{ left: `${crop.x * 100}%`, top: `${crop.y * 100}%`, width: `${crop.w * 100}%`, height: `${crop.h * 100}%` }}
          />
        )}
        <span className="absolute top-2 left-2 rounded-full bg-[#14211c]/80 px-2.5 py-0.5 text-xs font-semibold text-white">
          Real frame · {formatTime(milestone.pts_ms)}
        </span>
      </div>
      <figcaption className="p-3">
        <div className="flex items-start justify-between gap-2">
          <p className="text-[0.95rem] font-medium text-ink">{milestone.label}</p>
          <TimeButton ms={milestone.pts_ms} label="Jump to" className="-my-1.5 -mr-1 shrink-0" />
        </div>
        {milestone.gap_warning && (
          <p className="mt-2 flex gap-2 rounded-md bg-turmeric-soft p-2.5 text-sm text-ink">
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
    <div className="rounded-lg border border-dashed border-line bg-surface-2/60 p-3">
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

  const hasMore =
    (step.original_wording ?? []).length > 0 ||
    Boolean(step.stop_condition) ||
    (step.milestones ?? []).length > 0 ||
    (step.beginner_checks ?? []).length > 0 ||
    outcomes.length > 0 ||
    (step.unresolved ?? []).length > 0 ||
    (step.unavailable_reasons ?? []).length > 0

  return (
    <article
      id={`step-${step.id}`}
      aria-labelledby={`step-${step.id}-title`}
      onClick={() => onSelect?.(step.id)}
      onFocus={() => onSelect?.(step.id)}
      className={`scroll-mt-[calc(min(56.25vw,45dvh)+1rem)] rounded-lg px-3 py-5 transition-colors duration-150 sm:px-4 lg:scroll-mt-20 ${
        selected ? 'bg-surface ring-1 ring-line' : ''
      } ${prohibited ? 'border-l-2 border-steel' : ''} ${soft ? 'opacity-90' : ''}`}
    >
      <header className="flex items-start gap-3">
        <span
          className={`mt-0.5 grid size-6 shrink-0 place-items-center rounded-md text-xs font-semibold tabular-nums ${
            prohibited ? 'bg-steel text-on-steel' : 'bg-surface-2 text-ink-2'
          }`}
          aria-hidden="true"
        >
          {prohibited ? <StopHandIcon size={14} /> : number}
        </span>
        <div className="min-w-0 flex-1">
          {statusMeta && (
            <p className="mb-1 text-xs font-medium text-turmeric-ink">{statusMeta.label}</p>
          )}
          <h3 id={`step-${step.id}-title`} className="text-[1.0625rem] leading-snug font-medium text-ink">
            <span className="sr-only">Step {number}: </span>
            {step.beginner_wording}
          </h3>
          <HowKnown step={step} />
          {prereqs.length > 0 && <p className="mt-0.5 text-xs text-muted">After step {prereqs.map((p) => p.order).join(' and ')}</p>}

          {(step.ingredients ?? []).length > 0 && (
            <section aria-label="Amounts" className="-mx-2 mt-2 flex flex-col">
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
            </section>
          )}

          {(step.replay ?? []).length > 0 && (
            <section aria-label="Replays" className="mt-2 flex flex-col gap-2 sm:flex-row sm:flex-wrap">
              {step.replay!.map((clip, i) => (
                <ReplayButton key={clipKey(step.id, i)} clip={clip} clipId={clipKey(step.id, i)} />
              ))}
            </section>
          )}

          {hasMore && (
            <details className="group mt-3" onClick={(e) => e.stopPropagation()}>
              <summary className="tap -ml-1 inline-flex cursor-pointer list-none items-center gap-1 rounded-md px-1 text-sm font-medium text-muted select-none hover:text-ink">
                <ChevronIcon size={14} className="-rotate-90 transition-transform duration-150 group-open:rotate-0" />
                Details
              </summary>
              <div className="enter-fade mt-2 flex flex-col gap-4">
                {(step.original_wording ?? []).length > 0 && (
                  <section aria-label="In Dadi’s words" className="border-l border-line pl-3">
                    <p className="eyebrow">In Dadi’s words</p>
                    <ul className="mt-1.5 flex flex-col gap-2">
                      {step.original_wording!.map((w, i) => (
                        <WordingLine
                          key={`${w.evidence_id}-${i}`}
                          evidenceId={w.evidence_id}
                          text={w.text}
                          translation={showTranslation ? w.translation_en : null}
                        />
                      ))}
                    </ul>
                  </section>
                )}

                {step.stop_condition && <StopCondition cue={step.stop_condition} />}

                {(step.milestones ?? []).length > 0 && (
                  <div className="grid gap-3 sm:grid-cols-2">
                    {step.milestones!.map((m) => (
                      <MilestoneCard key={m.frame_id} milestone={m} />
                    ))}
                  </div>
                )}

                {(step.beginner_checks ?? []).length > 0 && (
                  <div className="rounded-md border border-dashed border-line p-3">
                    <p className="flex flex-wrap items-center gap-2">
                      <span className="eyebrow">Tip for beginners</span>
                      <SuggestionTag />
                    </p>
                    <ul className="mt-1.5 flex flex-col gap-1 text-[0.95rem] text-ink-2">
                      {step.beginner_checks!.map((c) => (
                        <li key={c}>{c}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {outcomes.length > 0 && (
                  <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[0.9rem]">
                    {outcomes.map((o) => (
                      <div key={o.k} className="contents">
                        <dt className="text-muted">{o.k}</dt>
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
                    className="tap self-start rounded-md text-sm font-medium text-carrot-ink hover:underline"
                  >
                    Show on the evidence timeline
                  </button>
                )}
              </div>
            </details>
          )}
        </div>
      </header>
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

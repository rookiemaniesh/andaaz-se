import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Dadi3D } from '../components/Dadi3D'
import { prefersReducedMotion } from '../lib/meta'
import type { IngredientLine, RecipeOutput, RecipeStep } from '../types'
import { useRecipeData } from '../lib/useRecipeData'

/** /demo/cook, /demo/:name/cook and /r/:recordingId/:runId/cook */
export default function CookModePage() {
  const { recordingId, runId, name } = useParams()
  const source =
    recordingId && runId ? ({ kind: 'run', recordingId, runId } as const) : name ? ({ kind: 'static', name } as const) : ({ kind: 'demo' } as const)
  const data = useRecipeData(source)
  if (data.status === 'loading')
    return (
      <p className="mx-auto max-w-xl px-4 py-24 text-ink-2" role="status">
        Dadi is tying her apron…
      </p>
    )
  if (data.status === 'error')
    return (
      <div className="mx-auto max-w-xl px-4 py-16">
        <h1 className="text-[2rem]">We couldn’t open this recipe</h1>
        <p className="mt-2 text-ink-2">{data.message}</p>
        <Link to=".." relative="path" className="btn btn-ghost mt-6">
          Back to recipe
        </Link>
      </div>
    )
  return <CookMode recipe={data.recipe} />
}

type Scene =
  | { kind: 'intro' }
  | { kind: 'step'; step: RecipeStep; index: number }
  | { kind: 'done' }

function sceneLine(scene: Scene, title: string, total: number): string {
  if (scene.kind === 'intro') return `Namaste beta! Today we are making ${title}. First, keep all the ingredients ready. They stay right at the top for you. Press next when you are ready.`
  if (scene.kind === 'done') return `Bas, that's it! Your ${title} is ready. Taste it, and remember, cook with andaaz, not just measurements.`
  const { step, index } = scene
  const cue = step.stop_condition
  const stop = cue?.phrase ? ` Keep going until: ${cue.interpretation || cue.phrase}.` : ''
  const lead = index === 0 ? 'First, ' : index === total - 1 ? 'And finally, ' : ''
  return `${lead}${lowerFirst(step.beginner_wording, Boolean(lead))}${stop}`
}

function lowerFirst(s: string, apply: boolean) {
  return apply && s ? s[0].toLowerCase() + s.slice(1) : s
}

/** Browser text-to-speech; it ships with the browser, nothing is downloaded. */
function useVoice(enabled: boolean) {
  const [speaking, setSpeaking] = useState(false)
  const supported = typeof window !== 'undefined' && 'speechSynthesis' in window
  const speak = useCallback(
    (text: string) => {
      if (!supported) return
      window.speechSynthesis.cancel()
      if (!enabled) return setSpeaking(false)
      const u = new SpeechSynthesisUtterance(text)
      const voices = window.speechSynthesis.getVoices()
      u.voice = voices.find((v) => v.lang === 'en-IN' && /female|woman|veena|lekha|heera/i.test(v.name)) ?? voices.find((v) => v.lang === 'en-IN') ?? null
      u.rate = 0.92
      u.pitch = 1.05
      u.onstart = () => setSpeaking(true)
      u.onend = u.onerror = () => setSpeaking(false)
      window.speechSynthesis.speak(u)
    },
    [enabled, supported],
  )
  useEffect(() => () => void (supported && window.speechSynthesis.cancel()), [supported])
  return { speak, speaking, supported }
}

function CookMode({ recipe }: { recipe: RecipeOutput }) {
  const steps = useMemo(() => [...(recipe.steps ?? [])].sort((a, b) => a.order - b.order), [recipe.steps])
  const ingredients = recipe.ingredients ?? []
  const title = (recipe.title ?? 'this recipe').replace(/\s*\(demo data\)\s*$/i, '')
  const total = steps.length
  const [pos, setPos] = useState(0) // 0 = intro, 1..total = steps, total+1 = done
  const [voiceOn, setVoiceOn] = useState(true)
  const [mouthBusy, setMouthBusy] = useState(false)
  const reduced = useMemo(() => prefersReducedMotion(), [])
  const { speak, speaking, supported } = useVoice(voiceOn)

  const scene: Scene = pos === 0 ? { kind: 'intro' } : pos > total ? { kind: 'done' } : { kind: 'step', step: steps[pos - 1], index: pos - 1 }
  const line = sceneLine(scene, title, total)
  const current = scene.kind === 'step' ? scene.step : null

  // Which ingredient batches are in use now / already used.
  const { now, used } = useMemo(() => {
    const now = new Set<string>()
    const used = new Set<string>()
    steps.forEach((s, i) => {
      for (const u of s.ingredients ?? []) {
        if (!u.batch_id) continue
        if (i === pos - 1) now.add(u.batch_id)
        else if (i < pos - 1) used.add(u.batch_id)
      }
    })
    return { now, used }
  }, [steps, pos])

  // Speak (or, without voice, "talk" for a while proportional to the line).
  const started = useRef(false)
  useEffect(() => {
    if (!started.current) return
    const delay = reduced ? 0 : 900 // let her finish walking first
    const id = window.setTimeout(() => {
      speak(line)
      setMouthBusy(true)
    }, delay)
    const stop = window.setTimeout(() => setMouthBusy(false), delay + Math.min(9000, 1200 + line.length * 55))
    return () => {
      window.clearTimeout(id)
      window.clearTimeout(stop)
    }
  }, [line, speak, reduced])

  const go = useCallback(
    (d: number) => {
      started.current = true
      setPos((p) => Math.max(0, Math.min(total + 1, p + d)))
    },
    [total],
  )

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return
      if (e.key === 'ArrowRight') go(1)
      if (e.key === 'ArrowLeft') go(-1)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [go])

  const replay = () => {
    started.current = true
    speak(line)
    setMouthBusy(true)
    window.setTimeout(() => setMouthBusy(false), Math.min(9000, 1200 + line.length * 55))
  }

  const talking = voiceOn && supported ? speaking || mouthBusy : mouthBusy

  return (
    <div className="relative min-h-[calc(100dvh-3.5rem)] bg-[radial-gradient(ellipse_at_50%_0%,var(--color-carrot-soft),transparent_65%)]">
      <IngredientRail ingredients={ingredients} now={now} used={used} intro={scene.kind === 'intro'} />

      <div className="mx-auto grid max-w-6xl gap-4 px-4 pt-4 pb-32 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] lg:items-center lg:gap-10 lg:px-6 lg:pt-8">
        {/* Stage */}
        <div className="relative mx-auto w-full max-w-md lg:max-w-none">
          <div className="pointer-events-none absolute inset-x-6 bottom-3 h-10 rounded-[50%] bg-turmeric-soft blur-xl" />
          <Dadi3D
            stepKey={pos}
            talking={talking}
            celebrate={scene.kind === 'done'}
            reducedMotion={reduced}
            className="relative aspect-[4/5] w-full max-h-[46dvh] lg:max-h-[68dvh]"
          />
        </div>

        {/* Speech + step detail */}
        <div className="min-w-0">
          <div className="flex items-center justify-between gap-3">
            <p className="eyebrow">
              {scene.kind === 'intro' ? 'Before we start' : scene.kind === 'done' ? 'All done' : `Step ${pos} of ${total}`}
            </p>
            <div className="flex items-center gap-1">
              {supported && (
                <button type="button" onClick={replay} className="btn btn-ghost h-9 px-3 text-sm" aria-label="Hear Dadi again">
                  ↻ Again
                </button>
              )}
              {supported && (
                <button
                  type="button"
                  aria-pressed={voiceOn}
                  onClick={() => {
                    if (voiceOn) window.speechSynthesis.cancel()
                    setVoiceOn((v) => !v)
                  }}
                  className="btn btn-ghost h-9 px-3 text-sm"
                >
                  {voiceOn ? '🔊 Voice on' : '🔇 Voice off'}
                </button>
              )}
            </div>
          </div>

          <div
            key={pos}
            className="enter relative mt-3 rounded-2xl border border-line bg-surface p-5 shadow-[0_12px_40px_-18px_rgba(0,0,0,0.35)] sm:p-6"
          >
            <span
              aria-hidden
              className="absolute -top-2 left-10 size-4 rotate-45 border-t border-l border-line bg-surface lg:top-10 lg:-left-2 lg:border-t-0 lg:border-r-0 lg:border-b lg:border-l"
            />
            <p className="text-sm font-medium text-carrot-ink">Dadi says</p>
            <p className="mt-1 text-[1.25rem] leading-snug text-ink sm:text-[1.45rem]" aria-live="polite">
              {line}
            </p>

            {current && (current.ingredients?.length ?? 0) > 0 && (
              <ul className="mt-4 flex flex-wrap gap-2" aria-label="Ingredients for this step">
                {current.ingredients!.map((u, i) => (
                  <li key={i} className="rounded-full bg-carrot-soft px-3 py-1 text-sm text-ink">
                    <span className="font-medium">{u.name}</span>
                    {u.display && <span className="text-ink-2"> · {u.display}</span>}
                  </li>
                ))}
              </ul>
            )}
            {current?.stop_condition?.beginner_check && (
              <p className="mt-4 rounded-lg bg-turmeric-soft p-3 text-sm text-ink">
                <span className="font-medium">How to tell: </span>
                {current.stop_condition.beginner_check}
              </p>
            )}
            {scene.kind === 'done' && (
              <Link to=".." relative="path" className="btn btn-ghost mt-5">
                Back to full recipe
              </Link>
            )}
          </div>

          <StepDots total={total} pos={pos} onPick={(p) => go(p - pos)} />
        </div>
      </div>

      {/* Nav bar */}
      <nav
        aria-label="Step navigation"
        className="fixed inset-x-0 bottom-0 z-30 border-t border-line bg-bg/85 backdrop-blur supports-[backdrop-filter]:bg-bg/70"
      >
        <div className="mx-auto flex max-w-6xl items-center gap-3 px-4 py-3 lg:px-6">
          <button type="button" onClick={() => go(-1)} disabled={pos === 0} className="btn btn-ghost h-12 px-5">
            ← Back
          </button>
          <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-2">
            <div className="h-full rounded-full bg-carrot transition-[width] duration-500 ease-out" style={{ width: `${(pos / (total + 1)) * 100}%` }} />
          </div>
          {pos <= total ? (
            <button type="button" onClick={() => go(1)} className="btn btn-primary h-12 px-6 text-base">
              {pos === 0 ? 'Start cooking →' : pos === total ? 'Finish →' : 'Next →'}
            </button>
          ) : (
            <button type="button" onClick={() => go(-(total + 1))} className="btn btn-primary h-12 px-6 text-base">
              Cook again
            </button>
          )}
        </div>
      </nav>
    </div>
  )
}

function IngredientRail({ ingredients, now, used, intro }: { ingredients: IngredientLine[]; now: Set<string>; used: Set<string>; intro: boolean }) {
  const railRef = useRef<HTMLUListElement>(null)
  useEffect(() => {
    const el = railRef.current?.querySelector<HTMLElement>('[data-now="true"]')
    el?.scrollIntoView({ behavior: prefersReducedMotion() ? 'auto' : 'smooth', inline: 'center', block: 'nearest' })
  }, [now])
  if (ingredients.length === 0) return null
  return (
    <div className="sticky top-0 z-20 border-b border-line bg-bg/85 backdrop-blur sm:top-14">
      <div className="mx-auto flex max-w-6xl items-center gap-3 px-4 py-2.5 lg:px-6">
        <span className="shrink-0 text-xs font-semibold tracking-wide text-muted uppercase">Ingredients</span>
        <ul ref={railRef} className="flex min-w-0 flex-1 gap-2 overflow-x-auto py-1 [scrollbar-width:none]">
          {ingredients.map((ing) => {
            const isNow = now.has(ing.batch_id)
            const isUsed = !isNow && used.has(ing.batch_id)
            return (
              <li
                key={ing.batch_id}
                data-now={isNow}
                className={`flex shrink-0 items-center gap-1.5 rounded-full border px-3 py-1 text-sm transition-all duration-300 ${
                  isNow
                    ? 'scale-105 border-carrot bg-carrot text-on-carrot shadow-[0_6px_18px_-6px_var(--color-carrot)]'
                    : isUsed
                      ? 'border-line bg-surface-2 text-muted line-through decoration-1'
                      : intro
                        ? 'border-carrot/40 bg-carrot-soft text-ink'
                        : 'border-line bg-surface text-ink'
                }`}
              >
                {isUsed && <span aria-label="used">✓</span>}
                <span className="font-medium">{ing.name}</span>
                {ing.display && <span className={isNow ? 'opacity-90' : 'text-ink-2'}>{ing.display}</span>}
              </li>
            )
          })}
        </ul>
      </div>
    </div>
  )
}

function StepDots({ total, pos, onPick }: { total: number; pos: number; onPick: (p: number) => void }) {
  return (
    <ol className="mt-5 flex flex-wrap items-center gap-1.5" aria-label="Jump to step">
      {Array.from({ length: total }, (_, i) => i + 1).map((p) => (
        <li key={p}>
          <button
            type="button"
            onClick={() => onPick(p)}
            aria-label={`Step ${p}`}
            aria-current={p === pos ? 'step' : undefined}
            className={`grid size-8 place-items-center rounded-full text-xs font-semibold tabular-nums transition-colors ${
              p === pos ? 'bg-carrot text-on-carrot' : p < pos ? 'bg-carrot-soft text-carrot-ink' : 'bg-surface-2 text-ink-2 hover:bg-line'
            }`}
          >
            {p}
          </button>
        </li>
      ))}
    </ol>
  )
}

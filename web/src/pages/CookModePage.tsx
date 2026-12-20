import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import '@fontsource-variable/fraunces'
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
      <div className="cook grid min-h-[calc(100dvh-3.5rem)] place-items-center" role="status">
        <p className="serif text-xl text-ink-2 italic">Dadi is tying her apron…</p>
      </div>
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
  if (scene.kind === 'intro') return `Namaste beta! Let's make ${title} together. Keep everything ready, and I'll take you through it one step at a time.`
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

const I = {
  back: <path d="M15 18l-6-6 6-6" />,
  next: <path d="M9 18l6-6-6-6" />,
  replay: (
    <>
      <path d="M3 12a9 9 0 1 0 3-6.7" />
      <path d="M3 4v5h5" />
    </>
  ),
  voice: (
    <>
      <path d="M11 5 6 9H3v6h3l5 4z" />
      <path d="M15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13" />
    </>
  ),
  mute: (
    <>
      <path d="M11 5 6 9H3v6h3l5 4z" />
      <path d="m22 9-6 6M16 9l6 6" />
    </>
  ),
  check: <path d="M5 12.5l4.5 4.5L19 7.5" />,
}
function Icon({ d, size = 18 }: { d: keyof typeof I; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      {I[d]}
    </svg>
  )
}

function shortStep(s?: RecipeStep) {
  if (!s) return ''
  const w = s.beginner_wording.replace(/^optional\s*[:-]\s*/i, '').replace(/[.,;:].*$/, '')
  return w.length > 34 ? `${w.slice(0, 32).trimEnd()}…` : w
}

function CookMode({ recipe }: { recipe: RecipeOutput }) {
  const steps = useMemo(() => [...(recipe.steps ?? [])].sort((a, b) => a.order - b.order), [recipe.steps])
  const ingredients = recipe.ingredients ?? []
  const title = (recipe.title ?? 'this recipe').replace(/\s*\(demo data\)\s*$/i, '')
  const total = steps.length
  const [search] = useSearchParams()
  const [pos, setPos] = useState(() => Math.max(0, Math.min(total, Number(search.get('step')) || 0))) // 0 = intro, 1..total = steps, total+1 = done
  const [voiceOn, setVoiceOn] = useState(true)
  const [mouthBusy, setMouthBusy] = useState(false)
  const reduced = useMemo(() => prefersReducedMotion(), [])
  const { speak, speaking, supported } = useVoice(voiceOn)

  const scene: Scene = pos === 0 ? { kind: 'intro' } : pos > total ? { kind: 'done' } : { kind: 'step', step: steps[pos - 1], index: pos - 1 }
  const line = sceneLine(scene, title, total)
  const current = scene.kind === 'step' ? scene.step : null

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

  const talkFor = (text: string) => Math.min(9000, 1200 + text.length * 55)
  const started = useRef(false)
  useEffect(() => {
    if (!started.current) return
    const delay = reduced ? 0 : 900 // let her finish walking first
    const id = window.setTimeout(() => {
      speak(line)
      setMouthBusy(true)
    }, delay)
    const stop = window.setTimeout(() => setMouthBusy(false), delay + talkFor(line))
    return () => {
      window.clearTimeout(id)
      window.clearTimeout(stop)
    }
  }, [line, speak, reduced])

  const goTo = useCallback(
    (p: number) => {
      started.current = true
      setPos(Math.max(0, Math.min(total + 1, p)))
    },
    [total],
  )

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return
      if (e.key === 'ArrowRight') setPos((p) => ((started.current = true), Math.min(total + 1, p + 1)))
      if (e.key === 'ArrowLeft') setPos((p) => ((started.current = true), Math.max(0, p - 1)))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [total])

  const replay = () => {
    started.current = true
    speak(line)
    setMouthBusy(true)
    window.setTimeout(() => setMouthBusy(false), talkFor(line))
  }

  const talking = voiceOn && supported ? speaking || mouthBusy : mouthBusy
  const nextLabel = pos === 0 ? 'Start cooking' : pos === total ? 'Finish' : `Next · ${shortStep(steps[pos])}`

  return (
    <div className="cook min-h-[calc(100dvh-3.5rem)]">
      <IngredientRail ingredients={ingredients} now={now} used={used} />

      <div className="mx-auto grid max-w-6xl gap-6 px-4 pt-4 pb-36 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] lg:gap-14 lg:px-6 lg:pt-8">
        <div className="relative overflow-hidden rounded-lg border border-line lg:sticky lg:top-32 lg:self-start">
          <Dadi3D
            stepKey={pos}
            talking={talking}
            celebrate={scene.kind === 'done'}
            reducedMotion={reduced}
            className="aspect-[4/3] w-full lg:aspect-square"
          />
          <div className="pointer-events-none absolute inset-x-0 bottom-0 flex items-end justify-between bg-gradient-to-t from-black/55 to-transparent px-4 pt-10 pb-3">
            <span className="flex items-center gap-2 text-sm font-medium text-white/90">
              <span className={`cook-eq flex h-3 items-end gap-[3px] ${talking ? '' : 'opacity-40 [&_span]:[animation-play-state:paused]'}`} aria-hidden>
                <span />
                <span />
                <span />
              </span>
              Dadi
            </span>
            <span className="pointer-events-auto flex gap-1">
              {supported && (
                <button type="button" onClick={replay} className="grid size-9 place-items-center rounded-md text-white/85 transition-colors duration-150 hover:bg-white/10 active:scale-95" aria-label="Hear this step again">
                  <Icon d="replay" />
                </button>
              )}
              {supported && (
                <button
                  type="button"
                  aria-pressed={voiceOn}
                  aria-label={voiceOn ? 'Mute Dadi' : 'Unmute Dadi'}
                  onClick={() => {
                    if (voiceOn) window.speechSynthesis.cancel()
                    setVoiceOn((v) => !v)
                  }}
                  className="grid size-9 place-items-center rounded-md text-white/85 transition-colors duration-150 hover:bg-white/10 active:scale-95"
                >
                  <Icon d={voiceOn ? 'voice' : 'mute'} />
                </button>
              )}
            </span>
          </div>
        </div>

        <div key={pos} className="min-w-0 lg:pt-6" aria-live="polite">
          {scene.kind === 'intro' && (
            <>
              <p className="cook-in text-sm text-muted tabular-nums">
                {total} steps · {ingredients.length} ingredients
              </p>
              <h1 className="cook-in serif mt-2 text-[2.6rem] leading-[1.02] font-medium text-balance sm:text-[3.4rem]">{title}</h1>
              <p className="cook-in-late serif mt-5 text-[1.3rem] leading-snug text-ink-2 italic text-pretty">“{line}”</p>
              <h2 className="cook-in-late mt-10 text-sm font-medium text-muted">Get these ready first</h2>
              <ul className="cook-in-late mt-2">
                {ingredients.map((ing) => (
                  <li key={ing.batch_id} className="flex items-baseline justify-between gap-4 border-b border-line py-2.5">
                    <span className="text-ink">{ing.name}</span>
                    <span className="max-w-[55%] text-right text-sm text-muted tabular-nums">{ing.display}</span>
                  </li>
                ))}
              </ul>
            </>
          )}

          {current && (
            <>
              <p className="cook-in flex items-baseline gap-2">
                <span className="serif text-[4.5rem] leading-none font-light text-carrot tabular-nums sm:text-[5.5rem]">{String(pos).padStart(2, '0')}</span>
                <span className="text-sm text-muted tabular-nums">of {total}</span>
              </p>
              <p className="cook-in serif mt-4 text-[1.75rem] leading-[1.2] text-balance sm:text-[2.15rem]">{current.beginner_wording}</p>

              {(current.ingredients?.length ?? 0) > 0 && (
                <div className="cook-in-late mt-8">
                  <h2 className="text-sm font-medium text-muted">In this step</h2>
                  <ul className="mt-1">
                    {current.ingredients!.map((u, i) => (
                      <li key={i} className="flex items-baseline justify-between gap-4 border-b border-line py-2.5">
                        <span className="text-ink">{u.name}</span>
                        <span className="text-right font-medium text-carrot-ink tabular-nums">{u.display}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {(current.stop_condition?.beginner_check || current.stop_condition?.phrase) && (
                <div className="cook-in-late mt-6 border-l-2 border-turmeric bg-turmeric-soft py-3 pr-4 pl-4">
                  <p className="text-sm font-medium text-turmeric">How you’ll know</p>
                  <p className="mt-1 text-ink-2 text-pretty">
                    {current.stop_condition.beginner_check || current.stop_condition.interpretation || current.stop_condition.phrase}
                  </p>
                </div>
              )}
            </>
          )}

          {scene.kind === 'done' && (
            <>
              <p className="cook-in serif text-[3.2rem] leading-none font-medium sm:text-[4rem]">Bas, ho gaya.</p>
              <p className="cook-in-late serif mt-5 text-[1.3rem] leading-snug text-ink-2 italic text-pretty">“{line}”</p>
              <div className="cook-in-late mt-8 flex flex-wrap gap-2">
                <Link to=".." relative="path" className="btn btn-ghost h-11">
                  Back to the full recipe
                </Link>
                <button type="button" onClick={() => goTo(1)} className="btn btn-ghost h-11">
                  Cook again
                </button>
              </div>
            </>
          )}
        </div>
      </div>

      <nav aria-label="Step navigation" className="fixed inset-x-0 bottom-0 z-30 border-t border-line bg-[var(--bg)]/90 pb-[env(safe-area-inset-bottom)] backdrop-blur-md">
        <ol className="mx-auto flex max-w-6xl gap-1 px-4 pt-3 lg:px-6" aria-label="Jump to step">
          {steps.map((s, i) => {
            const p = i + 1
            return (
              <li key={s.id} className="flex-1">
                <button
                  type="button"
                  onClick={() => goTo(p)}
                  aria-label={`Step ${p}`}
                  aria-current={p === pos ? 'step' : undefined}
                  className="group block w-full py-1.5"
                >
                  <span
                    className={`block h-1 rounded-full transition-colors duration-200 ${
                      p === pos ? 'bg-carrot' : p < pos ? 'bg-carrot/45' : 'bg-surface-2 group-hover:bg-line'
                    }`}
                  />
                </button>
              </li>
            )
          })}
        </ol>
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 pt-1 pb-3 lg:px-6">
          <button type="button" onClick={() => goTo(pos - 1)} disabled={pos === 0} className="btn btn-ghost h-12 w-12 px-0 disabled:cursor-not-allowed" aria-label="Previous step">
            <Icon d="back" size={20} />
          </button>
          {pos <= total ? (
            <button type="button" onClick={() => goTo(pos + 1)} className="btn btn-primary h-12 max-w-[75%] min-w-0 px-5 text-base sm:px-6">
              <span className="truncate">{nextLabel}</span>
              <Icon d="next" size={20} />
            </button>
          ) : (
            <span />
          )}
        </div>
      </nav>
    </div>
  )
}

function IngredientRail({ ingredients, now, used }: { ingredients: IngredientLine[]; now: Set<string>; used: Set<string> }) {
  const railRef = useRef<HTMLUListElement>(null)
  useEffect(() => {
    const el = railRef.current?.querySelector<HTMLElement>('[data-now="true"]')
    el?.scrollIntoView({ behavior: prefersReducedMotion() ? 'auto' : 'smooth', inline: 'center', block: 'nearest' })
  }, [now])
  if (ingredients.length === 0) return null
  const doneCount = ingredients.filter((i) => used.has(i.batch_id) && !now.has(i.batch_id)).length
  return (
    <div className="sticky top-0 z-20 border-b border-line bg-[var(--bg)]/90 backdrop-blur-md sm:top-14">
      <div className="mx-auto flex max-w-6xl items-stretch gap-4 px-4 lg:px-6">
        <div className="flex shrink-0 flex-col justify-center border-r border-line py-2 pr-4">
          <span className="text-xs font-medium text-muted">Ingredients</span>
          <span className="text-sm text-ink-2 tabular-nums">
            {doneCount}/{ingredients.length} used
          </span>
        </div>
        <ul ref={railRef} className="flex min-w-0 flex-1 overflow-x-auto [scrollbar-width:none] [mask-image:linear-gradient(90deg,#000_92%,transparent)]">
          {ingredients.map((ing) => {
            const isNow = now.has(ing.batch_id)
            const isUsed = !isNow && used.has(ing.batch_id)
            return (
              <li
                key={ing.batch_id}
                data-now={isNow}
                className={`relative flex shrink-0 flex-col justify-center px-3.5 py-2 transition-colors duration-200 ${isNow ? 'bg-carrot-soft' : ''}`}
              >
                <span className={`flex items-center gap-1 text-sm font-medium ${isNow ? 'text-carrot-ink' : isUsed ? 'text-muted' : 'text-ink'}`}>
                  {isUsed && <Icon d="check" size={13} />}
                  {ing.name}
                </span>
                <span className={`text-xs tabular-nums ${isNow ? 'text-ink-2' : 'text-muted'}`}>{ing.display}</span>
                <span className={`absolute inset-x-3.5 bottom-0 h-0.5 origin-left rounded-full bg-carrot transition-transform duration-300 ease-[var(--ease-out)] ${isNow ? 'scale-x-100' : 'scale-x-0'}`} />
              </li>
            )
          })}
        </ul>
      </div>
    </div>
  )
}

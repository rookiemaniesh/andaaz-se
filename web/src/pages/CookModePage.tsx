import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { CookingLoader } from '../components/CookingLoader'
import { Dadi3D } from '../components/Dadi3D'
import { Burst } from '../components/Doodles'
import { prefersReducedMotion } from '../lib/meta'
import { useRecipeData } from '../lib/useRecipeData'
import { withFamilyAmounts } from '../lib/family'
import type { IngredientLine, RecipeOutput, RecipeStep } from '../types'

/** /demo/cook, /demo/:name/cook and /r/:recordingId/:runId/cook */
export default function CookModePage() {
  const { recordingId, runId, name } = useParams()
  const source =
    recordingId && runId ? ({ kind: 'run', recordingId, runId } as const) : name ? ({ kind: 'static', name } as const) : ({ kind: 'demo' } as const)
  const data = useRecipeData(source)
  if (data.status === 'loading')
    return (
      <div className="grid min-h-[60dvh] place-items-center">
        <CookingLoader label="Dadi is tying her apron…" />
      </div>
    )
  if (data.status === 'error')
    return (
      <div className="mx-auto max-w-xl px-4 py-16">
        <span className="sticker" style={{ background: 'var(--tomato)' }}>
          Uh-oh
        </span>
        <h1 className="mt-4 text-[2.6rem]">Dadi couldn’t find this recipe.</h1>
        <p className="mt-2 text-ink-2">{data.message}</p>
        <Link to=".." relative="path" className="btn mt-6">
          Back to recipe
        </Link>
      </div>
    )
  return <CookMode recipe={data.recipe} />
}

type Scene = { kind: 'intro' } | { kind: 'step'; step: RecipeStep; index: number } | { kind: 'done' }

/** What Dadi says out loud. */
function sceneLine(scene: Scene, title: string, total: number): string {
  if (scene.kind === 'intro') return `Namaste beta! Let's make ${title} together. Keep everything ready, and I'll take you through it one step at a time.`
  if (scene.kind === 'done') return `Bas, that's it! Your ${title} is ready. Taste it, and remember, cook with andaaz, not just measurements.`
  const { step, index } = scene
  const cue = step.stop_condition
  const stop = cue?.phrase ? ` Keep going until: ${cue.interpretation || cue.phrase}.` : ''
  const lead = index === 0 ? 'First, ' : index === total - 1 ? 'And finally, ' : ''
  const w = step.beginner_wording
  return `${lead}${lead && w ? w[0].toLowerCase() + w.slice(1) : w}${stop}`
}

const QUIPS = ['Dhyan se, beta.', 'No rush. The kadhai will wait.', 'Haath halka rakho. Light hands!', 'Good, good. Keep going.', 'Smell that? That’s andaaz.']

/** The short line in her speech bubble: the sensory cue if there is one, else a quip. */
function bubbleLine(scene: Scene): string {
  if (scene.kind === 'intro') return 'Namaste beta! Gather everything first.'
  if (scene.kind === 'done') return 'Wah! Dadi approves.'
  const cue = scene.step.stop_condition?.phrase
  return cue ? `“${cue}”. That’s your sign.` : QUIPS[scene.index % QUIPS.length]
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
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.6} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      {I[d]}
    </svg>
  )
}

function shortStep(s?: RecipeStep) {
  if (!s) return ''
  const w = s.beginner_wording.replace(/^optional\s*[:-]\s*/i, '').replace(/[.,;:].*$/, '')
  return w.length > 30 ? `${w.slice(0, 28).trimEnd()}…` : w
}

const iconBtn =
  'grid size-11 place-items-center rounded-full border-2 border-edge bg-cream text-edge shadow-[var(--pop)] transition-[transform,box-shadow] duration-100 ease-[var(--ease-out)] active:translate-x-[3px] active:translate-y-[3px] active:shadow-none'

function CookMode({ recipe }: { recipe: RecipeOutput }) {
  const steps = useMemo(() => [...(recipe.steps ?? [])].sort((a, b) => a.order - b.order), [recipe.steps])
  const ingredients = withFamilyAmounts(recipe)
  const title = (recipe.title ?? 'this recipe').replace(/\s*\(demo data\)\s*$/i, '')
  const total = steps.length
  const [search] = useSearchParams()
  const [pos, setPos] = useState(() => Math.max(0, Math.min(total, Number(search.get('step')) || 0))) // 0 = intro, 1..total = steps, total+1 = done
  const [voiceOn, setVoiceOn] = useState(true)
  const [mouthBusy, setMouthBusy] = useState(false)
  const [gathered, setGathered] = useState<Set<string>>(() => new Set())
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
  const toggleGathered = (id: string) =>
    setGathered((g) => {
      const n = new Set(g)
      if (n.has(id)) n.delete(id)
      else n.add(id)
      return n
    })

  const talking = voiceOn && supported ? speaking || mouthBusy : mouthBusy
  const nextLabel = pos === 0 ? 'Let’s cook!' : pos === total ? 'Finish' : `Next: ${shortStep(steps[pos])}`

  return (
    <div className="min-h-[calc(100dvh-3.5rem)]">
      <IngredientRail ingredients={ingredients} now={now} used={used} gathered={gathered} intro={scene.kind === 'intro'} onToggle={toggleGathered} />

      <div className="mx-auto grid max-w-6xl gap-10 px-4 pt-6 pb-40 lg:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)] lg:gap-12 lg:px-6 lg:pt-10">
        {/* The studio stage */}
        <div className="lg:sticky lg:top-36 lg:self-start">
          <div className="relative">
            <div className="overflow-hidden rounded-[20px] border-2 border-edge shadow-[var(--pop-lg)]">
              <Dadi3D stepKey={pos} talking={talking} celebrate={scene.kind === 'done'} reducedMotion={reduced} className="aspect-[4/3] w-full lg:aspect-square" />
            </div>
            <span className="sticker absolute -top-3 left-5" style={{ '--tilt': '-4deg', background: 'var(--lavender)' } as CSSProperties}>
              <span className={`size-2 rounded-full border border-edge ${talking ? 'bg-tomato motion-safe:animate-pulse' : 'bg-cream'}`} aria-hidden />
              Your kitchen sidekick
            </span>
            {supported && (
              <div className="absolute top-4 right-4 flex gap-2">
                <button type="button" onClick={replay} className={iconBtn} aria-label="Hear this step again">
                  <Icon d="replay" />
                </button>
                <button
                  type="button"
                  aria-pressed={voiceOn}
                  aria-label={voiceOn ? 'Mute Dadi' : 'Unmute Dadi'}
                  onClick={() => {
                    if (voiceOn) window.speechSynthesis.cancel()
                    setVoiceOn((v) => !v)
                  }}
                  className={`${iconBtn} ${voiceOn ? '' : 'bg-surface-2'}`}
                >
                  <Icon d={voiceOn ? 'voice' : 'mute'} />
                </button>
              </div>
            )}
            {/* Comic speech bubble with a tail pointing up at Dadi */}
            <div key={`b${pos}`} className="pop-in relative mx-4 -mt-7 sm:mx-10">
              <div className="relative rounded-[18px] border-2 border-edge bg-cream px-5 py-3.5 shadow-[var(--pop)]">
                <svg className="absolute -top-[17px] left-[22%] h-[18px] w-7" viewBox="0 0 28 18" aria-hidden>
                  <path d="M2 18 L12 1 L22 18" fill="var(--cream)" stroke="var(--edge)" strokeWidth="2.5" strokeLinejoin="round" />
                  <rect x="0" y="16" width="28" height="4" fill="var(--cream)" />
                </svg>
                <p className="voice text-[1.3rem] leading-snug text-ink">{bubbleLine(scene)}</p>
              </div>
            </div>
          </div>
        </div>

        {/* The recipe card deck */}
        <div className="relative min-w-0" aria-live="polite">
          <div aria-hidden className="absolute inset-0 translate-x-2 translate-y-2 rotate-2 rounded-[18px] border-2 border-edge bg-lime" />
          <div aria-hidden className="absolute inset-0 translate-x-1 translate-y-1 -rotate-1 rounded-[18px] border-2 border-edge bg-lavender" />
          <article key={pos} className="card-in relative overflow-hidden rounded-[18px] border-2 border-edge bg-surface">
            <header className="flex items-center justify-between gap-3 border-b-2 border-edge bg-tomato px-5 py-2.5 text-sm font-extrabold tracking-wide uppercase">
              <span className="shrink-0">{scene.kind === 'intro' ? 'Before we start' : scene.kind === 'done' ? 'All done' : `Step ${pos} of ${total}`}</span>
              <span className="truncate">{title}</span>
            </header>

            <div className="p-5 sm:p-7">
              {scene.kind === 'intro' && (
                <>
                  <h1 className="text-[clamp(2.6rem,5.5vw,3.8rem)] leading-[0.9] [font-variation-settings:'wdth'_75]">{title}</h1>
                  <p className="mt-4 text-ink-2">
                    {total} steps · {ingredients.length} ingredients. Tick things off as you pull them out.
                  </p>
                  <h2 className="mt-7 text-[1.35rem]">Got everything?</h2>
                  <ul className="mt-2">
                    {ingredients.map((ing) => {
                      const on = gathered.has(ing.batch_id)
                      return (
                        <li key={ing.batch_id}>
                          <button
                            type="button"
                            role="checkbox"
                            aria-checked={on}
                            onClick={() => toggleGathered(ing.batch_id)}
                            className="group flex w-full items-center gap-3 py-2 text-left"
                          >
                            <span
                              className={`grid size-7 shrink-0 place-items-center rounded-md border-2 border-edge transition-[background-color,transform] duration-150 ease-[var(--ease-out)] group-active:scale-90 ${on ? 'rotate-[-6deg] bg-lime' : 'bg-cream'}`}
                            >
                              {on && (
                                <span className="pop-in">
                                  <Icon d="check" size={16} />
                                </span>
                              )}
                            </span>
                            <span className={`font-bold ${on ? 'text-muted line-through decoration-2' : 'text-ink'}`}>{ing.name}</span>
                            <span className="rule-dots h-3 min-w-6 flex-1 self-end opacity-40" aria-hidden />
                            <span className="max-w-[45%] text-right text-sm text-ink-2 tabular-nums">{ing.display}</span>
                          </button>
                        </li>
                      )
                    })}
                  </ul>
                </>
              )}

              {current && (
                <>
                  <span className="block text-[5.5rem] leading-[0.8] font-extrabold text-tomato tabular-nums [-webkit-text-stroke:2px_var(--edge)] [font-variation-settings:'wdth'_75] sm:text-[7rem]">
                    {String(pos).padStart(2, '0')}
                  </span>
                  <p className="mt-4 text-[1.65rem] leading-[1.15] font-bold text-balance sm:text-[2rem]">{current.beginner_wording}</p>

                  {(current.ingredients?.length ?? 0) > 0 && (
                    <div className="mt-7">
                      <h2 className="eyebrow">In this step</h2>
                      <ul className="mt-2">
                        {current.ingredients!.map((u, i) => (
                          <li key={i} className="flex items-end gap-3 py-1.5">
                            <span className="font-bold">{u.name}</span>
                            <span className="rule-dots mb-1.5 h-2 min-w-6 flex-1 opacity-40" aria-hidden />
                            <span className="max-w-[60%] rounded-md border-2 border-edge bg-yolk px-1.5 py-0.5 text-right text-[0.95rem] leading-snug font-bold tabular-nums">{u.display}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {(current.stop_condition?.beginner_check || current.stop_condition?.phrase) && (
                    <div className="mt-7 rounded-xl border-2 border-edge bg-lime p-4">
                      <p className="text-sm font-extrabold tracking-wide uppercase">How you’ll know</p>
                      <p className="mt-1 text-ink text-pretty">
                        {current.stop_condition.beginner_check || current.stop_condition.interpretation || current.stop_condition.phrase}
                      </p>
                    </div>
                  )}
                </>
              )}

              {scene.kind === 'done' && (
                <div className="relative">
                  <h1 className="text-[clamp(3rem,7vw,4.6rem)] leading-[0.88] [font-variation-settings:'wdth'_75]">
                    Bas,
                    <br />
                    ho gaya!
                  </h1>
                  <p className="voice mt-5 max-w-sm text-[1.3rem] text-ink-2">Taste it, adjust it, make it yours. That’s andaaz.</p>
                  <div className="mt-8 flex flex-wrap gap-3">
                    <button type="button" onClick={() => goTo(1)} className="btn btn-primary h-12">
                      Cook it again
                    </button>
                    <Link to=".." relative="path" className="btn h-12">
                      Back to the full recipe
                    </Link>
                  </div>
                  <Burst className="wobble absolute -top-2 right-0" size={112}>
                    Dadi
                    <br />
                    approved
                  </Burst>
                </div>
              )}
            </div>
          </article>
        </div>
      </div>

      <nav aria-label="Step navigation" className="fixed inset-x-0 bottom-0 z-30 border-t-2 border-edge bg-cream pb-[env(safe-area-inset-bottom)]">
        <ol className="mx-auto flex max-w-6xl gap-1 px-4 pt-3 lg:px-6" aria-label="Jump to step">
          {steps.map((s, i) => {
            const p = i + 1
            return (
              <li key={s.id} className="flex-1">
                <button type="button" onClick={() => goTo(p)} aria-label={`Step ${p}`} aria-current={p === pos ? 'step' : undefined} className="group block w-full py-1">
                  <span
                    className={`block h-3 rounded-[4px] border-2 border-edge transition-[background-color,transform] duration-200 ease-[var(--ease-out)] ${
                      p === pos ? '-translate-y-0.5 bg-tomato' : p < pos ? 'bg-yolk' : 'bg-surface group-hover:bg-surface-2'
                    }`}
                  />
                </button>
              </li>
            )
          })}
        </ol>
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 pt-2 pb-3 lg:px-6">
          <button type="button" onClick={() => goTo(pos - 1)} disabled={pos === 0} className="btn h-14 w-14 px-0" aria-label="Previous step">
            <Icon d="back" size={22} />
          </button>
          <span className="hidden text-sm font-bold text-muted sm:block">
            Tip: use <kbd className="rounded border-2 border-edge bg-surface px-1 text-ink">←</kbd> <kbd className="rounded border-2 border-edge bg-surface px-1 text-ink">→</kbd>
          </span>
          {pos <= total ? (
            <button type="button" onClick={() => goTo(pos + 1)} className="btn btn-primary h-14 max-w-[78%] min-w-0 px-6 text-[1.05rem]">
              <span className="truncate">{nextLabel}</span>
              <Icon d="next" size={22} />
            </button>
          ) : (
            <span />
          )}
        </div>
      </nav>
    </div>
  )
}

function IngredientRail({
  ingredients,
  now,
  used,
  gathered,
  intro,
  onToggle,
}: {
  ingredients: IngredientLine[]
  now: Set<string>
  used: Set<string>
  gathered: Set<string>
  intro: boolean
  onToggle: (id: string) => void
}) {
  const railRef = useRef<HTMLUListElement>(null)
  useEffect(() => {
    const el = railRef.current?.querySelector<HTMLElement>('[data-now="true"]')
    el?.scrollIntoView({ behavior: prefersReducedMotion() ? 'auto' : 'smooth', inline: 'center', block: 'nearest' })
  }, [now])
  if (ingredients.length === 0) return null
  const count = intro ? gathered.size : ingredients.filter((i) => used.has(i.batch_id) && !now.has(i.batch_id)).length
  return (
    <div className="sticky top-0 z-20 border-b-2 border-edge bg-yolk sm:top-14">
      <div className="mx-auto flex max-w-6xl items-center gap-4 px-4 lg:px-6">
        <div className="shrink-0 py-2">
          <p className="text-[0.95rem] leading-tight font-extrabold [font-variation-settings:'wdth'_80]">What’s in your kitchen?</p>
          <p className="text-xs font-bold text-ink-2 tabular-nums">
            {count}/{ingredients.length} {intro ? 'gathered' : 'used'}
          </p>
        </div>
        <ul ref={railRef} className="flex min-w-0 flex-1 gap-2 overflow-x-auto px-1 py-3 [scrollbar-width:none]">
          {ingredients.map((ing, i) => {
            const isNow = now.has(ing.batch_id)
            const isDone = intro ? gathered.has(ing.batch_id) : !isNow && used.has(ing.batch_id)
            const tone = isNow ? 'bg-tomato shadow-[var(--pop)]' : isDone ? 'bg-lime' : 'bg-cream'
            const content = (
              <>
                {isDone && <Icon d="check" size={13} />}
                <span className="font-bold">{ing.name}</span>
                <span className="text-xs text-ink-2 tabular-nums">{ing.display}</span>
              </>
            )
            const cls = `flex shrink-0 items-center gap-1.5 rounded-lg border-2 border-edge px-2.5 py-1 text-sm whitespace-nowrap transition-[background-color,transform,box-shadow] duration-200 ease-[var(--ease-out)] ${tone}`
            return (
              <li key={ing.batch_id} data-now={isNow}>
                {intro ? (
                  <button type="button" role="checkbox" aria-checked={isDone} onClick={() => onToggle(ing.batch_id)} className={`${cls} active:scale-95`}>
                    {content}
                  </button>
                ) : (
                  <span className={cls} style={isNow ? { transform: `translateY(-2px) rotate(${i % 2 ? 2 : -2}deg)` } : undefined}>
                    {content}
                  </span>
                )}
              </li>
            )
          })}
        </ul>
      </div>
    </div>
  )
}

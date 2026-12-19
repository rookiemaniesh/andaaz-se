import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { getDemo, getMedia, getRecipe, getStaticMedia, getStaticRecipe, isStaticMode } from '../api'
import { EvidenceTimeline } from '../components/EvidenceTimeline'
import { IngredientList } from '../components/Ingredients'
import { LedgerView } from '../components/LedgerView'
import { OpenIssues } from '../components/OpenIssues'
import { PlayerProvider } from '../components/PlayerProvider'
import { StepCard } from '../components/StepCard'
import { Tabs } from '../components/Tabs'
import { VideoPlayer } from '../components/VideoPlayer'
import { prefersReducedMotion, stepEvidenceIds } from '../lib/meta'
import { RecipeCtx } from '../lib/recipe-context'
import { buildRecipeContext } from '../lib/recipe-value'
import { panelId, tabId } from '../lib/tabs'
import type { MediaInfo, RecipeOutput } from '../types'

type Load =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; recipe: RecipeOutput; media: MediaInfo }

type Source = { kind: 'demo' } | { kind: 'static'; name: string } | { kind: 'run'; recordingId: string; runId: string }

function useRecipeData(source: Source): Load {
  const [state, setState] = useState<Load>({ status: 'loading' })
  const recordingId = source.kind === 'run' ? source.recordingId : null
  const runId = source.kind === 'run' ? source.runId : null
  const staticName = source.kind === 'static' ? source.name : null
  useEffect(() => {
    let alive = true
    ;(async () => {
      if (staticName) {
        const recipe = await getStaticRecipe(staticName)
        if (alive) setState({ status: 'ready', recipe, media: getStaticMedia(staticName) })
        return
      }
      const ref = recordingId && runId ? { recording_id: recordingId, run_id: runId } : await getDemo()
      // The recipe stands on its own: if the video can't be fetched, show it without the player.
      const noVideo: MediaInfo = { video_url: null, poster_url: null, duration_ms: null }
      const [recipe, media] = await Promise.all([
        getRecipe(ref.recording_id, ref.run_id),
        getMedia(ref.recording_id).catch(() => noVideo),
      ])
      if (alive) setState({ status: 'ready', recipe, media })
    })().catch((err: unknown) => {
      if (alive) setState({ status: 'error', message: err instanceof Error ? err.message : 'Something went wrong' })
    })
    return () => {
      alive = false
    }
  }, [recordingId, runId, staticName])
  return state
}

export function DemoRecipePage() {
  return <RecipeLoader source={{ kind: 'demo' }} />
}

/** Bundled text-only demos, e.g. /demo/halwa-01 renders the offline pipeline's output. */
export function StaticRecipePage() {
  const { name = '' } = useParams()
  return <RecipeLoader key={name} source={{ kind: 'static', name }} />
}

export function RunRecipePage() {
  const { recordingId = '', runId = '' } = useParams()
  return <RecipeLoader key={`${recordingId}/${runId}`} source={{ kind: 'run', recordingId, runId }} />
}

function RecipeLoader({ source }: { source: Source }) {
  const data = useRecipeData(source)
  if (data.status === 'loading') {
    return (
      <div className="mx-auto max-w-6xl px-4 py-16" role="status">
        <div className="relative aspect-video w-full max-w-xl overflow-hidden rounded-lg bg-surface-2">
          <div className="absolute inset-0 animate-[sheen_1.4s_ease-in-out_infinite] bg-gradient-to-r from-transparent via-surface/70 to-transparent motion-reduce:animate-none" />
        </div>
        <p className="mt-4 text-ink-2">Opening the recipe…</p>
      </div>
    )
  }
  if (data.status === 'error') {
    return (
      <div className="mx-auto max-w-xl px-4 py-16">
        <h1 className="text-[2.2rem]">We couldn’t open this recipe</h1>
        <p className="mt-2 text-ink-2">{data.message}</p>
        <Link to="/" className="btn btn-ghost mt-6">
          Back to start
        </Link>
      </div>
    )
  }
  return <RecipeView recipe={data.recipe} media={data.media} />
}

type TabKey = 'recipe' | 'batches' | 'evidence' | 'issues'
const TABS_ID = 'recipe'

function scrollToId(id: string) {
  requestAnimationFrame(() => {
    const el = document.getElementById(id)
    if (!el) return
    el.scrollIntoView({ behavior: prefersReducedMotion() ? 'auto' : 'smooth', block: 'start' })
  })
}

export function RecipeView({ recipe, media }: { recipe: RecipeOutput; media: MediaInfo }) {
  const [showTranslation, setShowTranslation] = useState(true)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [tab, setTab] = useState<TabKey>('recipe')
  const ctx = useMemo(() => buildRecipeContext(recipe, showTranslation), [recipe, showTranslation])
  const selectedStep = selectedId ? (ctx.stepsById[selectedId] ?? null) : null
  const selectedIds = useMemo(() => (selectedStep ? stepEvidenceIds(selectedStep) : new Set<string>()), [selectedStep])
  const steps = [...(recipe.steps ?? [])].sort((a, b) => a.order - b.order)
  const issues = recipe.open_issues ?? []
  const demoNote = recipe.diagnostics?.find((d) => d.code === 'demo_data')
  const rawTitle = recipe.title ?? 'Untitled recording'
  const isDemo = Boolean(demoNote) || /\(demo data\)/i.test(rawTitle)
  const title = rawTitle.replace(/\s*\(demo data\)\s*$/i, '')
  const tabs = [
    { key: 'recipe' as const, label: 'Recipe' },
    { key: 'batches' as const, label: 'Batches' },
    { key: 'evidence' as const, label: 'Evidence' },
    { key: 'issues' as const, label: 'Open', count: issues.length },
  ]
  const durationHint = Object.values(recipe.source_index ?? {}).reduce((m, e) => Math.max(m, e.end_ms), 0)

  const jumpToStep = (id: string) => {
    setSelectedId(id)
    setTab('recipe')
    scrollToId(`step-${id}`)
  }
  const showEvidence = (id: string) => {
    setSelectedId(id)
    setTab('evidence')
    scrollToId('recipe-tabs')
  }

  const timeline = (
    <EvidenceTimeline selectedStep={selectedStep} selectedIds={selectedIds} onClearSelection={() => setSelectedId(null)} />
  )

  return (
    <RecipeCtx.Provider value={ctx}>
      <PlayerProvider initialDurationMs={media.duration_ms ?? durationHint} available={Boolean(media.video_url)}>
        <div className="mx-auto max-w-6xl lg:grid lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] lg:gap-12 lg:px-6 lg:py-10">
          <div className={`${media.video_url ? 'sticky top-0 z-30' : ''} lg:sticky lg:top-20 lg:self-start`}>
            {media.video_url ? (
              <VideoPlayer src={media.video_url} poster={media.poster_url} title={title} />
            ) : (
              <div className="border-b border-line bg-surface px-4 py-4 lg:rounded-lg lg:border" role="note">
                <p className="text-sm font-medium text-ink">No video for this recording</p>
                <p className="mt-1 text-sm text-muted">
                  This recipe was built from a transcript and visual notes only. Times still point to where each piece of evidence sits in the
                  recording, but there is nothing to replay.
                </p>
              </div>
            )}
          </div>

          <div className="min-w-0 px-4 pt-6 pb-24 lg:px-0 lg:pt-0">
            <header>
              <h1 className="text-[1.75rem] sm:text-[2.25rem]">{title}</h1>
              <p className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted">
                <span className="tabular-nums">
                  {steps.length} steps · {recipe.ingredients?.length ?? 0} ingredients
                </span>
                {isDemo && <span className="rounded bg-turmeric-soft px-1.5 text-xs font-medium text-turmeric-ink">Demo data</span>}
                {recipe.partial && <span className="rounded border border-dashed border-line px-1.5 text-xs font-medium">Partial result</span>}
              </p>
              {(demoNote || recipe.partial) && (
                <p className="mt-2 text-sm text-muted">
                  {demoNote?.message}
                  {demoNote && recipe.partial ? ' ' : ''}
                  {recipe.partial && 'Some details couldn’t be confirmed. They’re marked where they appear instead of being filled in.'}
                </p>
              )}
            </header>

            <div id="recipe-tabs" className="mt-6 scroll-mt-[calc(min(56.25vw,45dvh)+1rem)] lg:scroll-mt-20">
              <Tabs tabs={tabs} active={tab} onChange={setTab} idBase={TABS_ID} label="Recipe sections" />
            </div>

            <div key={tab} role="tabpanel" id={panelId(TABS_ID, tab)} aria-labelledby={tabId(TABS_ID, tab)} className="enter-fade mt-6">
              {tab === 'recipe' && (
                <div className="flex flex-col gap-10">
                  <section aria-labelledby="ingredients-title">
                    <h2 id="ingredients-title" className="text-base">
                      Ingredients
                    </h2>
                    <p className="mt-0.5 text-sm text-muted">Tap an amount to see the proof.</p>
                    <div className="mt-2">
                      <IngredientList onJumpToStep={jumpToStep} />
                    </div>
                  </section>
                  <section aria-labelledby="steps-title">
                    <div className="flex items-center justify-between gap-3">
                      <h2 id="steps-title" className="text-base">
                        Steps
                      </h2>
                      <button
                        type="button"
                        role="switch"
                        aria-checked={showTranslation}
                        onClick={() => setShowTranslation((v) => !v)}
                        className="tap inline-flex items-center gap-2 rounded-md text-sm text-ink-2"
                      >
                        <span className={`relative h-5 w-9 rounded-full transition-colors duration-150 ${showTranslation ? 'bg-carrot' : 'bg-surface-2 ring-1 ring-line'}`}>
                          <span
                            className={`absolute top-0.5 left-0.5 size-4 rounded-full bg-white transition-transform duration-150 ease-out ${showTranslation ? 'translate-x-4' : ''}`}
                          />
                        </span>
                        English translation
                      </button>
                    </div>
                    <ol className="-mx-3 mt-2 flex flex-col divide-y divide-line sm:-mx-4">
                      {steps.map((s) => (
                        <li key={s.id}>
                          <StepCard step={s} number={s.order} selected={s.id === selectedId} onSelect={setSelectedId} onShowEvidence={showEvidence} />
                        </li>
                      ))}
                    </ol>
                  </section>
                </div>
              )}
              {tab === 'batches' && <LedgerView />}
              {tab === 'evidence' && timeline}
              {tab === 'issues' && <OpenIssues />}
            </div>
            {isStaticMode && (
              <p className="mt-12 border-t border-line pt-6 text-sm text-muted">
                Sample footage is shown for demonstration only.{' '}
                <Link to="/upload" className="font-medium text-carrot-ink hover:underline">
                  Upload your own
                </Link>
                .
              </p>
            )}
          </div>
        </div>
      </PlayerProvider>
    </RecipeCtx.Provider>
  )
}

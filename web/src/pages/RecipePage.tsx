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
import { useMediaQuery } from '../lib/useMediaQuery'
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
        <div className="aspect-video w-full max-w-xl animate-pulse rounded-3xl bg-surface-2 motion-reduce:animate-none" />
        <p className="mt-4 text-ink-2">Opening Dadi’s recipe…</p>
      </div>
    )
  }
  if (data.status === 'error') {
    return (
      <div className="mx-auto max-w-xl px-4 py-16">
        <h1 className="text-3xl">We couldn’t open this recipe</h1>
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
  const isWide = useMediaQuery('(min-width: 1024px)')
  const ctx = useMemo(() => buildRecipeContext(recipe, showTranslation), [recipe, showTranslation])
  const selectedStep = selectedId ? (ctx.stepsById[selectedId] ?? null) : null
  const selectedIds = useMemo(() => (selectedStep ? stepEvidenceIds(selectedStep) : new Set<string>()), [selectedStep])
  const steps = [...(recipe.steps ?? [])].sort((a, b) => a.order - b.order)
  const issues = recipe.open_issues ?? []
  const demoNote = recipe.diagnostics?.find((d) => d.code === 'demo_data')
  const rawTitle = recipe.title ?? 'Untitled recording'
  const isDemo = Boolean(demoNote) || /\(demo data\)/i.test(rawTitle)
  const title = rawTitle.replace(/\s*\(demo data\)\s*$/i, '')
  const activeTab: TabKey = isWide && tab === 'evidence' ? 'recipe' : tab
  const tabs = [
    { key: 'recipe' as const, label: 'Recipe' },
    { key: 'batches' as const, label: 'Batches' },
    ...(isWide ? [] : [{ key: 'evidence' as const, label: 'Evidence' }]),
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
        <div className="mx-auto max-w-6xl lg:grid lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] lg:gap-8 lg:px-6 lg:py-6">
          <div className={`${media.video_url ? 'sticky top-0 z-30' : ''} lg:sticky lg:top-4 lg:max-h-[calc(100dvh-2rem)] lg:self-start lg:overflow-y-auto lg:pb-2`}>
            {media.video_url ? (
              <VideoPlayer src={media.video_url} poster={media.poster_url} title={title} />
            ) : (
              <div className="bg-steel-soft px-4 py-5 lg:rounded-3xl" role="note">
                <p className="font-display text-lg font-bold text-ink">No video for this recording</p>
                <p className="mt-1 text-sm text-ink-2">
                  This recipe was built from a transcript and visual notes only. Times still point to where each piece of evidence sits in the
                  recording, but there is nothing to replay.
                </p>
              </div>
            )}
            {isWide && <div className="mt-5">{timeline}</div>}
          </div>

          <div className="min-w-0 px-4 pt-5 pb-16 lg:px-0 lg:pt-0">
            <header>
              <p className="eyebrow">Recipe from a family recording</p>
              <h1 className="mt-1 text-[2.1rem] text-ink sm:text-[2.6rem]">{title}</h1>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                {isDemo && <span className="rounded-full bg-turmeric px-2.5 py-0.5 text-sm font-bold text-[#1f1a17]">Demo data</span>}
                {recipe.partial && (
                  <span className="rounded-full border-[1.5px] border-dashed border-steel px-2.5 py-0.5 text-sm font-bold text-ink-2">
                    Partial result
                  </span>
                )}
                <span className="text-sm text-muted">
                  {steps.length} steps · {recipe.ingredients?.length ?? 0} ingredients · {issues.length} open questions
                </span>
              </div>
              {demoNote && <p className="mt-3 rounded-2xl bg-surface-2 p-3 text-sm text-ink-2">{demoNote.message}</p>}
              {recipe.partial && (
                <p className="mt-3 rounded-2xl border border-dashed border-line p-3 text-sm text-ink-2">
                  Some details couldn’t be confirmed. They’re marked where they appear instead of being filled in.
                </p>
              )}
              <div className="mt-4 flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  role="switch"
                  aria-checked={showTranslation}
                  onClick={() => setShowTranslation((v) => !v)}
                  className="tap inline-flex items-center gap-2 rounded-full pr-2"
                >
                  <span className={`relative h-7 w-12 rounded-full transition-colors ${showTranslation ? 'bg-carrot' : 'bg-steel-soft ring-1 ring-line'}`}>
                    <span
                      className={`absolute top-1 size-5 rounded-full bg-surface shadow transition-[left] ${showTranslation ? 'left-6' : 'left-1'}`}
                    />
                  </span>
                  <span className="font-semibold text-ink">English under Dadi’s words</span>
                </button>
              </div>
            </header>

            <div id="recipe-tabs" className="mt-6 scroll-mt-[calc(min(56.25vw,45dvh)+7rem)] lg:scroll-mt-6">
              <Tabs tabs={tabs} active={activeTab} onChange={setTab} idBase={TABS_ID} label="Recipe sections" />
            </div>

            <div role="tabpanel" id={panelId(TABS_ID, activeTab)} aria-labelledby={tabId(TABS_ID, activeTab)} className="mt-4">
              {activeTab === 'recipe' && (
                <div className="flex flex-col gap-8">
                  <section aria-labelledby="ingredients-title" className="card p-3 sm:p-4">
                    <h2 id="ingredients-title" className="px-2.5 text-2xl">
                      Ingredients
                    </h2>
                    <p className="mt-0.5 px-2.5 text-sm text-muted">By batch, as Dadi measured them. Tap any amount to see the proof.</p>
                    <div className="mt-2">
                      <IngredientList onJumpToStep={jumpToStep} />
                    </div>
                  </section>
                  <section aria-labelledby="steps-title">
                    <h2 id="steps-title" className="text-2xl">
                      Steps
                    </h2>
                    <p className="mt-0.5 text-sm text-muted">Tap a replay to loop Dadi’s hands. Slow it to 0.5× if you need to.</p>
                    <ol className="mt-3 flex flex-col gap-4">
                      {steps.map((s) => (
                        <li key={s.id}>
                          <StepCard
                            step={s}
                            number={s.order}
                            selected={s.id === selectedId}
                            onSelect={setSelectedId}
                            onShowEvidence={isWide ? undefined : showEvidence}
                          />
                        </li>
                      ))}
                    </ol>
                  </section>
                </div>
              )}
              {activeTab === 'batches' && <LedgerView />}
              {activeTab === 'evidence' && timeline}
              {activeTab === 'issues' && <OpenIssues />}
            </div>

            <p className="mt-10 text-sm text-muted">
              Demos:{' '}
              <Link to="/demo" className="font-semibold text-carrot-ink underline">
                papaya halwa with video
              </Link>{' '}
              ·{' '}
              <Link to="/demo/halwa-01" className="font-semibold text-carrot-ink underline">
                gajar halwa from the offline pipeline (no video)
              </Link>
            </p>
            {isStaticMode && (
              <p className="mt-2 text-sm text-muted">
                Sample footage is shown for demonstration only. <Link to="/upload" className="font-semibold text-carrot-ink underline">Upload your own</Link>.
              </p>
            )}
          </div>
        </div>
      </PlayerProvider>
    </RecipeCtx.Provider>
  )
}

import { useEffect, useState } from 'react'
import { getDemo, getMedia, getRecipe, getStaticMedia, getStaticRecipe } from '../api'
import type { MediaInfo, RecipeOutput } from '../types'

type Load =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; recipe: RecipeOutput; media: MediaInfo }

export type Source = { kind: 'demo' } | { kind: 'static'; name: string } | { kind: 'run'; recordingId: string; runId: string }

export function useRecipeData(source: Source): Load {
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

import { useEffect, useState } from 'react'
import { getFrameUrl } from '../api'

/** Image URL for a stored frame. A direct http(s) ref wins; otherwise ask the API. */
export function useFrameUrl(recordingId: string, frameId: string, ref?: string | null): { url: string | null; failed: boolean } {
  const direct = ref && /^https?:\/\//.test(ref) ? ref : null
  const [state, setState] = useState<{ key: string; url: string | null; failed: boolean }>({ key: '', url: null, failed: false })
  const key = `${recordingId}/${frameId}`
  useEffect(() => {
    if (direct) return
    let alive = true
    getFrameUrl(recordingId, frameId).then(
      (url) => alive && setState({ key, url, failed: false }),
      () => alive && setState({ key, url: null, failed: true }),
    )
    return () => {
      alive = false
    }
  }, [recordingId, frameId, direct, key])
  if (direct) return { url: direct, failed: false }
  return state.key === key ? { url: state.url, failed: state.failed } : { url: null, failed: false }
}

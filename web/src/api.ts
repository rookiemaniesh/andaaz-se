import type {
  CreatedRecording,
  DemoRef,
  MediaInfo,
  RecipeOutput,
  RecordingSummary,
  RunStatus,
  UploadTarget,
} from './types'

/** Base URL of the HTTP API. Unset means static demo mode (no backend). */
export const API_BASE: string = (import.meta.env.VITE_API_BASE ?? '').trim().replace(/\/+$/, '')
export const isStaticMode = API_BASE === ''

const STATIC_ROOT = `${import.meta.env.BASE_URL}demo/`
export const STATIC_RUN_ID = 'demo'

export class ApiError extends Error {
  readonly status: number
  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

let authToken: string | null = null

/** Bearer token for owner-only routes (set after sign-in). */
export function setAuthToken(token: string | null): void {
  authToken = token
}

export interface AuthHandlers {
  /** A current access token, refreshed if it is about to expire. */
  getToken: () => Promise<string | null>
  /** Forces a refresh after a 401; returns the new token or null. */
  refresh: () => Promise<string | null>
}

let authHandlers: AuthHandlers | null = null
export function setAuthHandlers(handlers: AuthHandlers | null): void {
  authHandlers = handlers
}

async function send(path: string, init: RequestInit, token: string | null): Promise<Response> {
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  if (token) headers.set('Authorization', `Bearer ${token}`)
  return fetch(`${API_BASE}${path}`, { ...init, headers })
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = authHandlers ? await authHandlers.getToken() : authToken
  let res = await send(path, init, token)
  if (res.status === 401 && authHandlers && token) {
    // The token may have expired or been revoked: refresh once and retry.
    const fresh = await authHandlers.refresh()
    if (fresh) res = await send(path, init, fresh)
  }
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = (await res.json()) as { message?: string; detail?: string }
      detail = body.message ?? body.detail ?? detail
    } catch {
      // body was not JSON; keep the status text
    }
    if (res.status === 401) detail = 'Please sign in to continue.'
    throw new ApiError(detail || `Request failed (${res.status})`, res.status)
  }
  return (await res.json()) as T
}

async function staticJson<T>(file: string): Promise<T> {
  const res = await fetch(`${STATIC_ROOT}${file}`)
  if (!res.ok) throw new ApiError(`Could not load ${file}`, res.status)
  return (await res.json()) as T
}

const enc = encodeURIComponent

export async function getDemo(): Promise<DemoRef> {
  if (isStaticMode) {
    const recipe = await getStaticRecipe()
    return { recording_id: recipe.recording_id, run_id: STATIC_RUN_ID, title: recipe.title ?? 'Demo recipe' }
  }
  return request<DemoRef>('/api/demo')
}

const staticRecipes = new Map<string, Promise<RecipeOutput>>()
/** Bundled demo recipes: the default demo has video; named ones (e.g. halwa-01) are text-only. */
export function getStaticRecipe(name = STATIC_RUN_ID): Promise<RecipeOutput> {
  let hit = staticRecipes.get(name)
  if (!hit) {
    const file = name === STATIC_RUN_ID ? 'recipe.json' : `${encodeURIComponent(name)}.recipe.json`
    hit = staticJson<RecipeOutput>(file)
    hit.catch(() => staticRecipes.delete(name))
    staticRecipes.set(name, hit)
  }
  return hit
}

export function getStaticMedia(name = STATIC_RUN_ID): MediaInfo {
  if (name !== STATIC_RUN_ID) return { video_url: null, poster_url: null, duration_ms: null }
  return { video_url: `${STATIC_ROOT}video.mp4`, poster_url: `${STATIC_ROOT}poster.jpg`, duration_ms: null }
}

export function getRecipe(recordingId: string, runId: string): Promise<RecipeOutput> {
  if (isStaticMode) return getStaticRecipe()
  return request<RecipeOutput>(`/api/recordings/${enc(recordingId)}/runs/${enc(runId)}/recipe`)
}

export async function getMedia(recordingId: string): Promise<MediaInfo> {
  if (isStaticMode) return getStaticMedia()
  return request<MediaInfo>(`/api/recordings/${enc(recordingId)}/media`)
}

const frameCache = new Map<string, Promise<string>>()

/** Resolves a stored frame to an image URL (presigned in API mode). */
export function getFrameUrl(recordingId: string, frameId: string): Promise<string> {
  if (isStaticMode) return Promise.resolve(`${STATIC_ROOT}frames/${enc(frameId)}.jpg`)
  const key = `${recordingId}/${frameId}`
  let hit = frameCache.get(key)
  if (!hit) {
    hit = request<{ url: string }>(`/api/recordings/${enc(recordingId)}/frames/${enc(frameId)}`).then((r) => r.url)
    hit.catch(() => frameCache.delete(key))
    frameCache.set(key, hit)
  }
  return hit
}

export function listRecordings(): Promise<RecordingSummary[]> {
  if (isStaticMode) return Promise.resolve([])
  return request<RecordingSummary[]>('/api/recordings')
}

export function createRecording(input: {
  title: string
  filename: string
  content_type: string
  size_bytes?: number
}): Promise<CreatedRecording> {
  return request<CreatedRecording>('/api/recordings', { method: 'POST', body: JSON.stringify(input) })
}

/** Largest upload the backend accepts (kept in step with MAX_UPLOAD_BYTES). */
export const MAX_UPLOAD_BYTES = 500 * 1024 * 1024

/** PUTs the file to the presigned URL, reporting progress as a 0..1 fraction. */
export function uploadToPresignedUrl(
  target: UploadTarget,
  file: Blob,
  onProgress: (fraction: number) => void,
  signal?: AbortSignal,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open(target.method, target.url)
    for (const [name, value] of Object.entries(target.headers ?? {})) xhr.setRequestHeader(name, value)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded / e.total)
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress(1)
        resolve()
      } else reject(new ApiError(`Upload failed (${xhr.status})`, xhr.status))
    }
    xhr.onerror = () => reject(new ApiError('Upload failed: network error', 0))
    xhr.onabort = () => reject(new ApiError('Upload cancelled', 0))
    signal?.addEventListener('abort', () => xhr.abort(), { once: true })
    xhr.send(file)
  })
}

export function startRun(recordingId: string): Promise<{ run_id: string }> {
  return request<{ run_id: string }>(`/api/recordings/${enc(recordingId)}/runs`, { method: 'POST' })
}

export function getRunStatus(recordingId: string, runId: string): Promise<RunStatus> {
  return request<RunStatus>(`/api/recordings/${enc(recordingId)}/runs/${enc(runId)}/status`)
}

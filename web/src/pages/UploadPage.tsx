import { useEffect, useId, useRef, useState, type DragEvent, type FormEvent } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { createRecording, getRunStatus, isStaticMode, MAX_UPLOAD_BYTES, startRun, uploadToPresignedUrl } from '../api'
import { CheckIcon, CloseIcon, UploadIcon } from '../components/Icons'
import { stageProgress } from '../lib/stages'
import type { RunStatus } from '../types'

type Phase =
  | { kind: 'idle' }
  | { kind: 'creating' }
  | { kind: 'uploading'; progress: number }
  | { kind: 'starting' }
  | { kind: 'error'; message: string }

function formatBytes(n: number): string {
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}

export function UploadPage() {
  const navigate = useNavigate()
  const [file, setFile] = useState<File | null>(null)
  const [title, setTitle] = useState('')
  const [phase, setPhase] = useState<Phase>({ kind: 'idle' })
  const [dragging, setDragging] = useState(false)
  const abortRef = useRef<AbortController | null>(null)
  const inputId = useId()
  const busy = phase.kind === 'creating' || phase.kind === 'uploading' || phase.kind === 'starting'

  useEffect(() => () => abortRef.current?.abort(), [])

  const pick = (f: File | undefined | null) => {
    if (!f) return
    if (!f.type.startsWith('video/')) {
      setPhase({ kind: 'error', message: 'That file isn’t a video. Choose an MP4, MOV or similar recording.' })
      return
    }
    setFile(f)
    setPhase({ kind: 'idle' })
    if (!title) setTitle(f.name.replace(/\.[^.]+$/, '').replace(/[-_]+/g, ' '))
  }

  const onDrop = (e: DragEvent<HTMLLabelElement>) => {
    e.preventDefault()
    setDragging(false)
    if (!isStaticMode && !busy) pick(e.dataTransfer.files?.[0])
  }

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!file || busy || isStaticMode) return
    if (file.size > MAX_UPLOAD_BYTES) {
      setPhase({ kind: 'error', message: `This video is ${formatBytes(file.size)}. Videos up to ${formatBytes(MAX_UPLOAD_BYTES)} are supported — trim it or export at a lower resolution.` })
      return
    }
    const controller = new AbortController()
    abortRef.current = controller
    try {
      setPhase({ kind: 'creating' })
      const created = await createRecording({
        title: title.trim() || file.name,
        filename: file.name,
        content_type: file.type || 'video/mp4',
        size_bytes: file.size,
      })
      setPhase({ kind: 'uploading', progress: 0 })
      await uploadToPresignedUrl(created.upload, file, (p) => setPhase({ kind: 'uploading', progress: p }), controller.signal)
      setPhase({ kind: 'starting' })
      const { run_id } = await startRun(created.recording_id)
      navigate(`/r/${encodeURIComponent(created.recording_id)}/${encodeURIComponent(run_id)}/status`)
    } catch (err) {
      setPhase({ kind: 'error', message: err instanceof Error ? err.message : 'Upload failed' })
    }
  }

  return (
    <div className="mx-auto max-w-2xl px-4 py-10">
      <p className="eyebrow">New recording</p>
      <h1 className="mt-1 text-[2.2rem]">Upload Dadi’s cooking video</h1>
      <p className="mt-2 text-ink-2">
        Film the whole dish if you can, and let her talk the way she always does. Hindi, Hinglish and English all work.
      </p>

      {isStaticMode && (
        <div className="mt-6 rounded-3xl bg-turmeric-soft p-5" role="note">
          <p className="font-display text-xl font-bold text-ink">This is the demo version</p>
          <p className="mt-1 text-ink-2">
            Uploads are switched off here, so nothing you choose leaves your device. Open the sample recipe to see what Andaaz Se makes from a real
            recording.
          </p>
          <Link to="/demo" className="btn btn-primary mt-4">
            See Dadi’s halwa
          </Link>
        </div>
      )}

      <form onSubmit={onSubmit} className="mt-8">
        <fieldset disabled={isStaticMode || busy} className="flex flex-col gap-5 disabled:opacity-70">
          <legend className="sr-only">Recording details</legend>
          <label
            htmlFor={inputId}
            onDragOver={(e) => {
              e.preventDefault()
              setDragging(true)
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={onDrop}
            className={`flex cursor-pointer flex-col items-center gap-3 rounded-3xl border-[2.5px] border-dashed p-8 text-center focus-within:outline-3 focus-within:outline-offset-2 focus-within:outline-[var(--focus)] ${
              dragging ? 'border-carrot bg-carrot-soft' : 'border-line bg-surface hover:border-carrot'
            }`}
          >
            <span className="grid size-14 place-items-center rounded-2xl bg-carrot text-on-carrot">
              <UploadIcon size={26} />
            </span>
            {file ? (
              <span>
                <span className="block font-bold break-all text-ink">{file.name}</span>
                <span className="block text-sm text-muted">{formatBytes(file.size)} · tap to choose another</span>
              </span>
            ) : (
              <span>
                <span className="block font-bold text-ink">Drop the video here or tap to choose</span>
                <span className="block text-sm text-muted">MP4 or MOV from your phone works best</span>
              </span>
            )}
            <input id={inputId} type="file" accept="video/*" className="sr-only" onChange={(e) => pick(e.target.files?.[0])} />
          </label>

          <div>
            <label htmlFor={`${inputId}-title`} className="mb-1 block font-semibold text-ink">
              What is Dadi making?
            </label>
            <input
              id={`${inputId}-title`}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. Gajar ka halwa"
              className="h-12 w-full rounded-2xl border-2 border-line bg-surface px-4 text-ink placeholder:text-muted focus:border-carrot focus:outline-none"
            />
          </div>

          {phase.kind === 'uploading' && (
            <div>
              <div className="flex justify-between text-sm font-semibold text-ink-2">
                <span>Uploading</span>
                <span className="tabular-nums">{Math.round(phase.progress * 100)}%</span>
              </div>
              <div
                role="progressbar"
                aria-label="Upload progress"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(phase.progress * 100)}
                className="mt-1 h-3 overflow-hidden rounded-full bg-steel-soft"
              >
                <div className="h-full rounded-full bg-carrot transition-[width]" style={{ width: `${phase.progress * 100}%` }} />
              </div>
            </div>
          )}
          {phase.kind === 'error' && (
            <p role="alert" className="rounded-2xl border-2 border-chili bg-chili-soft p-3 text-ink">
              {phase.message}
            </p>
          )}

        </fieldset>
        <div className="mt-5 flex flex-wrap items-center gap-3">
          <button type="submit" className="btn btn-primary" disabled={!file || isStaticMode || busy}>
            {phase.kind === 'creating'
              ? 'Preparing…'
              : phase.kind === 'uploading'
                ? 'Uploading…'
                : phase.kind === 'starting'
                  ? 'Starting…'
                  : 'Upload and make the recipe'}
          </button>
          {phase.kind === 'uploading' && (
            <button type="button" className="btn btn-ghost" onClick={() => abortRef.current?.abort()}>
              Cancel
            </button>
          )}
        </div>
      </form>
    </div>
  )
}

const POLL_MS = 3000

export function RunStatusPage() {
  const { recordingId = '', runId = '' } = useParams()
  const [status, setStatus] = useState<RunStatus | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (isStaticMode) return
    let alive = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const poll = async () => {
      try {
        const s = await getRunStatus(recordingId, runId)
        if (!alive) return
        setStatus(s)
        setError(null)
        if (s.status === 'queued' || s.status === 'running') timer = setTimeout(poll, POLL_MS)
      } catch (err) {
        if (!alive) return
        setError(err instanceof Error ? err.message : 'Could not reach the server')
        timer = setTimeout(poll, POLL_MS * 2)
      }
    }
    void poll()
    return () => {
      alive = false
      clearTimeout(timer)
    }
  }, [recordingId, runId])

  const stages = stageProgress(status)
  const done = status?.status === 'succeeded' || status?.status === 'partial'
  const pct = done ? 100 : Math.round((status?.progress ?? stages.filter((s) => s.state === 'done').length / stages.length) * 100)

  if (isStaticMode) {
    return (
      <div className="mx-auto max-w-2xl px-4 py-10">
        <h1 className="text-3xl">Run status isn’t available in the demo</h1>
        <Link to="/demo" className="btn btn-primary mt-6">
          See Dadi’s halwa
        </Link>
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-2xl px-4 py-10">
      <p className="eyebrow">Making the recipe</p>
      <h1 className="mt-1 text-[2.2rem]">{done ? 'Dadi’s recipe is ready' : status?.status === 'failed' ? 'Something went wrong' : 'Watching and listening…'}</h1>
      <p className="mt-2 text-ink-2">
        {done
          ? status?.status === 'partial'
            ? 'Some details couldn’t be confirmed. They’re marked in the recipe instead of being filled in.'
            : 'Every amount links back to the moment Dadi said or showed it.'
          : 'This usually takes a few minutes. You can leave this page open; it updates by itself.'}
      </p>

      <div className="mt-6">
        <div
          role="progressbar"
          aria-label="Overall progress"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={pct}
          className="h-3 overflow-hidden rounded-full bg-steel-soft"
        >
          <div className="h-full rounded-full bg-carrot transition-[width]" style={{ width: `${pct}%` }} />
        </div>
      </div>

      <ol className="mt-6 flex flex-col gap-1" aria-live="polite">
        {stages.map((s) => (
          <li
            key={s.stage}
            aria-current={s.state === 'current' ? 'step' : undefined}
            className={`flex items-center gap-3 rounded-2xl px-3 py-2 ${s.state === 'current' ? 'bg-carrot-soft' : ''}`}
          >
            <span
              className={`grid size-8 shrink-0 place-items-center rounded-full text-sm font-bold ${
                s.state === 'done'
                  ? 'bg-carrot text-on-carrot'
                  : s.state === 'current'
                    ? 'border-[3px] border-carrot text-carrot-ink'
                    : s.state === 'failed'
                      ? 'bg-chili text-white'
                      : 'border-2 border-line text-muted'
              }`}
            >
              {s.state === 'done' ? <CheckIcon size={16} /> : s.state === 'failed' ? <CloseIcon size={16} /> : null}
              {s.state === 'current' && <span className="size-2.5 animate-pulse rounded-full bg-carrot motion-reduce:animate-none" />}
            </span>
            <span className="min-w-0">
              <span className={`block font-bold ${s.state === 'pending' ? 'text-muted' : 'text-ink'}`}>{s.label}</span>
              <span className="block text-sm text-muted">{s.detail}</span>
            </span>
          </li>
        ))}
      </ol>

      {status?.message && <p className="mt-4 rounded-2xl bg-surface-2 p-3 text-ink-2">{status.message}</p>}
      {error && (
        <p role="alert" className="mt-4 rounded-2xl border-2 border-chili bg-chili-soft p-3 text-ink">
          {error}. Retrying…
        </p>
      )}

      {done && (
        <Link to={`/r/${encodeURIComponent(recordingId)}/${encodeURIComponent(runId)}`} className="btn btn-primary mt-6">
          Open the recipe
        </Link>
      )}
      {status?.status === 'failed' && (
        <Link to="/upload" className="btn btn-ghost mt-6">
          Try another upload
        </Link>
      )}
    </div>
  )
}

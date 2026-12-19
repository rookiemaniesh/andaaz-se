import type { RunStatus, Stage } from '../types'

/** Pipeline order from docs/ARCHITECTURE.md. */
export const PIPELINE: Stage[] = [
  'ingest',
  'transcribe',
  'frame_index',
  'discovery',
  'extraction',
  'requests',
  'inspection',
  'retrieval',
  'verification',
  'resolution',
  'replay',
  'validation',
  'render',
  'evaluation',
]

export const VISIBLE_STAGES: { stage: Stage; label: string; detail: string }[] = [
  { stage: 'ingest', label: 'Ingest', detail: 'Preparing the video and its sound' },
  { stage: 'transcribe', label: 'Transcribe', detail: 'Listening to Dadi in Hindi and English' },
  { stage: 'frame_index', label: 'Frame index', detail: 'Indexing the video frame by frame' },
  { stage: 'discovery', label: 'Discovery', detail: 'Spotting what her hands do' },
  { stage: 'extraction', label: 'Extraction', detail: 'Picking out amounts, cues and warnings' },
  { stage: 'inspection', label: 'Inspection', detail: 'Looking closely at the key moments' },
  { stage: 'verification', label: 'Verification', detail: 'Checking each claim against the video' },
  { stage: 'resolution', label: 'Resolution', detail: 'Linking her words to her actions' },
  { stage: 'replay', label: 'Replay', detail: 'Balancing every ingredient batch' },
  { stage: 'render', label: 'Render', detail: 'Writing the beginner recipe' },
]

export type StageState = 'done' | 'current' | 'pending' | 'failed'

export function stageProgress(status: Pick<RunStatus, 'status' | 'stage'> | null): { stage: Stage; label: string; detail: string; state: StageState }[] {
  const finished = status?.status === 'succeeded' || status?.status === 'partial'
  const cur = status?.stage ? PIPELINE.indexOf(status.stage) : -1
  // The visible stage that the current pipeline stage belongs to.
  let currentVisible = -1
  VISIBLE_STAGES.forEach((v, i) => {
    if (PIPELINE.indexOf(v.stage) <= cur) currentVisible = i
  })
  if (status?.status === 'running' && currentVisible === -1) currentVisible = 0
  return VISIBLE_STAGES.map((v, i) => {
    let state: StageState = 'pending'
    if (finished) state = 'done'
    else if (i < currentVisible) state = 'done'
    else if (i === currentVisible) state = status?.status === 'failed' ? 'failed' : status?.status === 'queued' ? 'pending' : 'current'
    return { ...v, state }
  })
}

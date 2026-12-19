import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { usePlayerState } from '../lib/player-context'
import { RecipeCtx } from '../lib/recipe-context'
import { buildRecipeContext } from '../lib/recipe-value'
import type { RecipeOutput, RecipeStep } from '../types'
import { PlayerProvider } from './PlayerProvider'
import { StepCard } from './StepCard'

const step: RecipeStep = {
  id: 'st-ghee',
  order: 3,
  beginner_wording: 'Put two of your spoonfuls of ghee into the kadhai.',
  original_wording: [{ evidence_id: 'S8', text: 'Kadhai mein ye do chamach ghee daal diye.', translation_en: 'I put two spoonfuls of ghee.' }],
  ingredients: [
    {
      name: 'Ghee',
      batch_id: 'b-ghee',
      quantity: { kind: 'household_count', value: 2, unit: 'spoonful', fill: 'unknown' },
      display: '2 spoonfuls (spoon size unknown)',
      provenance: 'spoken',
      evidence_ids: ['S8'],
    },
  ],
  stop_condition: {
    channel: 'smell',
    phrase: 'kacchi mehak na chali jaaye',
    interpretation: 'the raw smell fades',
    status: 'desired',
    reporter: 'cook',
    beginner_check: 'Lean over the pan and smell it.',
  },
  replay: [{ kind: 'demonstration', label: 'Two spoonfuls of ghee', start_ms: 70800, end_ms: 75400, evidence_ids: ['V7'] }],
  milestones: [{ frame_id: 'F073000', pts_ms: 73000, label: 'Second spoonful going in', gap_warning: 'A cut hides the pan.' }],
  unresolved: ['The spoon size is unknown.'],
}

const recipe: RecipeOutput = {
  recording_id: 'demo',
  ingredients: [
    { batch_id: 'b-ghee', name: 'Ghee', total: { kind: 'exact', value: 100, unit: 'g' }, display: '100 g', provenance: 'spoken' },
  ],
  steps: [step],
  source_index: {
    S8: { kind: 'speech', start_ms: 71000, end_ms: 75400, text: 'Kadhai mein ye do chamach ghee daal diye.' },
    V7: { kind: 'observation', start_ms: 70800, end_ms: 75400, text: 'Two spoon loads of ghee' },
  },
}

function LoopProbe() {
  const { loop } = usePlayerState()
  return <output data-testid="loop">{loop ? `${loop.label} ${loop.start_ms}-${loop.end_ms}` : 'none'}</output>
}

function renderStep(s: RecipeStep, available = true) {
  return render(
    <RecipeCtx.Provider value={buildRecipeContext({ ...recipe, steps: [s] }, true)}>
      <PlayerProvider available={available}>
        <StepCard step={s} number={s.order} />
        <LoopProbe />
      </PlayerProvider>
    </RecipeCtx.Provider>,
  )
}

describe('StepCard', () => {
  it('shows protected amounts with provenance and reveals the evidence on tap', async () => {
    renderStep(step)
    expect(screen.getByTestId('amount')).toHaveTextContent('2 spoonfuls (spoon size unknown)')
    const row = screen.getByRole('button', { name: /Ghee/ })
    expect(within(row).getByText('Said')).toBeInTheDocument()
    expect(row).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(row)
    expect(row).toHaveAttribute('aria-expanded', 'true')
    const panel = screen.getByRole('region', { name: 'Evidence for Ghee' })
    expect(within(panel).getByText(/can’t be converted to grams/)).toBeInTheDocument()
    expect(within(panel).getByRole('button', { name: 'Play from 1:11' })).toBeInTheDocument()
  })

  it('labels Dadi’s cue and the beginner check as a suggestion, and keeps gaps visible', () => {
    renderStep(step)
    expect(screen.getByText('kacchi mehak na chali jaaye')).toBeInTheDocument()
    expect(screen.getByText('Suggestion, not Dadi’s words')).toBeInTheDocument()
    expect(screen.getByText(/A cut hides the pan/)).toBeInTheDocument()
    expect(screen.getByText('The spoon size is unknown.')).toBeInTheDocument()
  })

  it('loops the chosen clip range and stops on a second tap', async () => {
    renderStep(step)
    const replay = screen.getByRole('button', { name: /Two spoonfuls of ghee/ })
    expect(replay).toHaveAttribute('aria-pressed', 'false')
    await userEvent.click(replay)
    expect(screen.getByTestId('loop')).toHaveTextContent('Two spoonfuls of ghee 70800-75400')
    expect(replay).toHaveAttribute('aria-pressed', 'true')
    await userEvent.click(replay)
    expect(screen.getByTestId('loop')).toHaveTextContent('none')
  })

  it('marks prohibited steps and disables replays when there is no video', () => {
    renderStep({ ...step, status: 'prohibited', beginner_wording: 'Don’t add the sugar yet.' }, false)
    expect(screen.getByText('Don’t do this yet')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Two spoonfuls of ghee/ })).toBeDisabled()
  })

  it('shows how we know a step happened as icon badges, not text', () => {
    renderStep({ ...step, execution_status: 'observed', execution_basis: ['observed', 'reported'] })
    expect(screen.getByRole('img', { name: 'Dadi says she did this' })).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Seen in the video' })).toBeInTheDocument()
    expect(screen.queryByText(/reported doing this/i)).toBeNull()
  })

  it('marks a planned step with a dashed badge', () => {
    renderStep({ ...step, execution_status: 'planned' })
    expect(screen.getByTestId('how-plan')).toHaveAccessibleName(/will do this/)
  })
})

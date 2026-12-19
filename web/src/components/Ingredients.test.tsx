import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { RecipeCtx } from '../lib/recipe-context'
import { buildRecipeContext } from '../lib/recipe-value'
import type { RecipeOutput } from '../types'
import { IngredientList } from './Ingredients'

const recipe: RecipeOutput = {
  recording_id: 'demo',
  ingredients: [
    { batch_id: 'b-coconut', name: 'coconut', total: { kind: 'unknown', reason: 'total not stated' }, display: '', provenance: 'spoken' },
    { batch_id: 'b-sugar', name: 'sugar', total: { kind: 'unknown' }, display: '(optional)', provenance: 'spoken' },
    { batch_id: 'b-milk', name: 'milk', total: { kind: 'approximate', value: 0.5, unit: 'cup' }, display: 'about 0.5 cups', provenance: 'spoken' },
  ],
  steps: [],
  source_index: {},
}

describe('IngredientList', () => {
  it('shows just the name when no amount was said, and keeps optional and spoken amounts', () => {
    render(
      <RecipeCtx.Provider value={buildRecipeContext(recipe, true)}>
        <IngredientList onJumpToStep={() => {}} />
      </RecipeCtx.Provider>,
    )
    expect(screen.getByText('coconut')).toBeInTheDocument()
    const amounts = screen.getAllByTestId('amount').map((a) => a.textContent)
    expect(amounts).toEqual(['(optional)', 'about 0.5 cups'])
    expect(document.body.textContent).not.toMatch(/\(\s*\)/)
  })
})

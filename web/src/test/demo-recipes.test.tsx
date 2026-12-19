import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { RecipeView } from '../pages/RecipePage'
import type { MediaInfo, RecipeOutput } from '../types'

import halwa01 from '../../public/demo/halwa-01.recipe.json'
import papaya from '../../public/demo/recipe.json'

const load = (file: 'recipe.json' | 'halwa-01.recipe.json') =>
  structuredClone(file === 'recipe.json' ? papaya : halwa01) as unknown as RecipeOutput

function renderRecipe(recipe: RecipeOutput, media: MediaInfo) {
  return render(
    <MemoryRouter>
      <RecipeView recipe={recipe} media={media} />
    </MemoryRouter>,
  )
}

describe('bundled demo recipes', () => {
  it('renders the papaya halwa demo with its video player', () => {
    const recipe = load('recipe.json')
    renderRecipe(recipe, { video_url: '/demo/video.mp4', poster_url: null, duration_ms: 203569 })
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Papaya halwa')
    expect(screen.getByText('Demo data')).toBeInTheDocument()
    expect(screen.getAllByRole('article')).toHaveLength(recipe.steps!.length)
    expect(screen.getByLabelText(/Original recording/)).toBeInTheDocument()
  })

  it('renders the offline pipeline output without media', async () => {
    const recipe = load('halwa-01.recipe.json')
    renderRecipe(recipe, { video_url: null, poster_url: null, duration_ms: null })
    expect(screen.getByText('No video for this recording')).toBeInTheDocument()
    expect(screen.getAllByRole('article')).toHaveLength(recipe.steps!.length)
    await userEvent.click(screen.getByRole('tab', { name: /Batches/ }))
    expect(screen.getByRole('heading', { name: 'Batch history' })).toBeInTheDocument()
    expect(screen.getAllByText('Starting amount').length).toBeGreaterThan(0)
    await userEvent.click(screen.getByRole('tab', { name: /Open/ }))
    expect(screen.getAllByRole('listitem').length).toBeGreaterThanOrEqual(recipe.open_issues!.length)
    expect(document.body.textContent).not.toMatch(/not resolved:/)
  })
})

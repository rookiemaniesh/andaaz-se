import type { RecipeOutput } from '../types'
import { translationsById } from './meta'
import { batchNames } from './quantity'
import type { RecipeContextValue } from './recipe-context'

export function buildRecipeContext(recipe: RecipeOutput, showTranslation: boolean): RecipeContextValue {
  return {
    recipe,
    recordingId: recipe.recording_id,
    batches: batchNames(recipe.ingredients),
    translations: translationsById(recipe),
    stepsById: Object.fromEntries((recipe.steps ?? []).map((s) => [s.id, s])),
    showTranslation,
  }
}

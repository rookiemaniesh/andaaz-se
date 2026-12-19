import { createContext, useContext } from 'react'
import type { RecipeOutput, RecipeStep } from '../types'
import type { BatchNames } from './quantity'

export interface RecipeContextValue {
  recipe: RecipeOutput
  recordingId: string
  batches: BatchNames
  translations: Record<string, string>
  stepsById: Record<string, RecipeStep>
  showTranslation: boolean
}

export const RecipeCtx = createContext<RecipeContextValue | null>(null)

export function useRecipe(): RecipeContextValue {
  const v = useContext(RecipeCtx)
  if (!v) throw new Error('useRecipe must be used inside a RecipeCtx provider')
  return v
}

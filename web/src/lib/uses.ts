import type { IngredientUse, RecipeStep } from '../types'

export interface BatchUse {
  step: RecipeStep
  use: IngredientUse
}

/** Every per-step use of each ingredient batch, in step order. */
export function usesByBatch(steps: RecipeStep[] = []): Record<string, BatchUse[]> {
  const out: Record<string, BatchUse[]> = {}
  for (const step of [...steps].sort((a, b) => a.order - b.order)) {
    for (const use of step.ingredients ?? []) {
      if (!use.batch_id) continue
      ;(out[use.batch_id] ??= []).push({ step, use })
    }
  }
  return out
}

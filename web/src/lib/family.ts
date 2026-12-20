import type { FamilyNote, IngredientLine, RecipeOutput } from '../types'

export function familyNotesByBatch(recipe: RecipeOutput): Record<string, FamilyNote> {
  const out: Record<string, FamilyNote> = {}
  for (const n of recipe.family_notes ?? []) if (n.batch_id && n.amount) out[n.batch_id] = n
  return out
}

/** Ingredient lines for compact views: a family amount fills only an empty display, marked as such. */
export function withFamilyAmounts(recipe: RecipeOutput): IngredientLine[] {
  const notes = familyNotesByBatch(recipe)
  return (recipe.ingredients ?? []).map((line) => {
    const n = notes[line.batch_id]
    return n && !line.display.trim() ? { ...line, display: `${n.amount} (family)` } : line
  })
}

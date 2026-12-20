import { useRecipe } from '../lib/recipe-context'
import { usesByBatch } from '../lib/uses'
import { AmountRow } from './Evidence'
import { familyNotesByBatch } from '../lib/family'

export function IngredientList({ onJumpToStep }: { onJumpToStep: (stepId: string) => void }) {
  const { recipe } = useRecipe()
  const uses = usesByBatch(recipe.steps)
  const lines = recipe.ingredients ?? []
  const family = familyNotesByBatch(recipe)
  if (lines.length === 0) return <p className="text-muted">No ingredients were identified.</p>
  return (
    <ul className="flex flex-col divide-y divide-line">
      {lines.map((line) => {
        const lineUses = uses[line.batch_id] ?? []
        const fam = family[line.batch_id]
        return (
          <li key={line.batch_id} className="py-2.5">
            <AmountRow
              name={line.name}
              extra={line.raw_terms && line.raw_terms.length > 0 ? `Dadi calls it ${line.raw_terms.join(', ')}` : undefined}
              display={line.display}
              provenance={line.provenance}
              quantity={line.total}
              evidenceIds={line.evidence_ids}
              notes={line.notes}
              size="lg"
            />
            {fam && (
              <p className="flex flex-wrap items-center gap-2 px-2.5 pb-1.5 text-sm" data-testid="family-note">
                <span className="rounded border border-dashed border-ink-2 px-1.5 text-[0.7rem] font-bold tracking-wide text-ink-2 uppercase">
                  Added by family
                </span>
                <span className="font-semibold text-ink tabular-nums">{fam.amount}</span>
                <span className="text-xs text-muted">{fam.note ?? 'not from the video'}</span>
              </p>
            )}
            {lineUses.length > 0 && (
              <ul className="flex flex-wrap items-center gap-1.5 px-2.5 pb-1" aria-label={`How ${line.name} is used`}>
                <li className="text-xs text-muted">Used in</li>
                {lineUses.map(({ step, use }, i) => (
                  <li key={`${step.id}-${i}`}>
                    <button
                      type="button"
                      onClick={() => onJumpToStep(step.id)}
                      title={use.display}
                      aria-label={`Step ${step.order}: ${use.display}`}
                      className="rounded bg-surface-2 px-1.5 text-xs leading-5 font-medium text-ink-2 transition-colors duration-100 hover:text-ink"
                    >
                      Step {step.order}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </li>
        )
      })}
    </ul>
  )
}

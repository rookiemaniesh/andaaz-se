import { useRecipe } from '../lib/recipe-context'
import { usesByBatch } from '../lib/uses'
import { AmountRow } from './Evidence'
import { ProvenanceBadge } from './ProvenanceBadge'

export function IngredientList({ onJumpToStep }: { onJumpToStep: (stepId: string) => void }) {
  const { recipe } = useRecipe()
  const uses = usesByBatch(recipe.steps)
  const lines = recipe.ingredients ?? []
  if (lines.length === 0) return <p className="text-muted">No ingredients were identified.</p>
  return (
    <ul className="flex flex-col divide-y divide-line">
      {lines.map((line) => {
        const lineUses = uses[line.batch_id] ?? []
        return (
          <li key={line.batch_id} className="py-2">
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
            {lineUses.length > 0 && (
              <ul className="mt-0.5 flex flex-col pl-2.5" aria-label={`How ${line.name} is used`}>
                {lineUses.map(({ step, use }, i) => (
                  <li key={`${step.id}-${i}`}>
                    <button
                      type="button"
                      onClick={() => onJumpToStep(step.id)}
                      className="tap flex w-full flex-wrap items-center gap-x-2 gap-y-0.5 rounded-xl px-2 text-left text-[0.95rem] hover:bg-surface-2"
                    >
                      <span className="shrink-0 rounded-md bg-ink px-1.5 text-xs leading-5 font-bold text-bg">
                        Step {step.order}
                      </span>
                      <span className="min-w-0 text-ink-2">{use.display}</span>
                      {use.provenance !== line.provenance && <ProvenanceBadge provenance={use.provenance} className="scale-90" />}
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

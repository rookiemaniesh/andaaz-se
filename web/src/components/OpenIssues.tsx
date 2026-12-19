import { useRecipe } from '../lib/recipe-context'
import { EvidenceList } from './Evidence'
import { QuestionIcon } from './Icons'

export function OpenIssues() {
  const { recipe, batches } = useRecipe()
  const issues = recipe.open_issues ?? []
  return (
    <section aria-labelledby="issues-title">
      <h2 id="issues-title" className="text-2xl">
        Open questions
      </h2>
      <p className="mt-1 text-ink-2">
        Things the video can’t settle. We show them instead of guessing, so you know where to use your own judgement.
      </p>
      {issues.length === 0 ? (
        <p className="mt-4 rounded-2xl bg-surface-2 p-4 text-ink-2">Nothing left open for this recording.</p>
      ) : (
        <ul className="mt-4 flex flex-col gap-3">
          {issues.map((issue) => {
            const subject = issue.subject_id ? batches[issue.subject_id]?.name : undefined
            return (
              <li key={issue.id} className="rounded-2xl border border-dashed border-steel/60 bg-surface p-4">
                <div className="flex gap-3">
                  <span className="grid size-9 shrink-0 place-items-center rounded-full bg-surface-2 text-ink-2">
                    <QuestionIcon size={18} />
                  </span>
                  <div className="min-w-0 flex-1">
                    {subject && <p className="eyebrow">{subject}</p>}
                    <p className="text-[1.03rem] text-ink">{issue.description}</p>
                    {(issue.alternatives ?? []).length > 0 && (
                      <div className="mt-2">
                        <p className="text-sm text-muted">Could be either:</p>
                        <ul className="mt-1 flex flex-wrap gap-1.5">
                          {issue.alternatives!.map((a) => (
                            <li key={a} className="rounded-full border-[1.5px] border-dashed border-steel px-2.5 py-0.5 text-sm text-ink-2">
                              {a}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {(issue.evidence_ids ?? []).length > 0 && (
                      <div className="mt-3">
                        <EvidenceList ids={issue.evidence_ids!} compact />
                      </div>
                    )}
                  </div>
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

import { batchChain, type LedgerNode } from '../lib/ledger'
import { EXECUTION } from '../lib/meta'
import { useRecipe } from '../lib/recipe-context'
import { TimeButton } from './Evidence'
import { WarnIcon } from './Icons'
import { ProvenanceBadge } from './ProvenanceBadge'

const NODE_STYLE: Record<LedgerNode['kind'], string> = {
  start: 'border-carrot bg-carrot-soft',
  state: 'border-line bg-surface',
  planned: 'border-dashed border-steel bg-surface-2/50',
  use: 'border-line bg-surface',
}

function Node({ node }: { node: LedgerNode }) {
  return (
    <li className="relative flex gap-3 pb-3 last:pb-0">
      <span aria-hidden="true" className="relative flex w-4 shrink-0 justify-center">
        <span className="absolute top-0 bottom-0 w-0.5 bg-line" />
        <span
          className={`relative mt-3 size-3.5 rounded-full border-2 ${
            node.kind === 'planned' ? 'border-dashed border-steel bg-surface' : 'border-carrot bg-carrot'
          }`}
        />
      </span>
      <div className={`min-w-0 flex-1 rounded-2xl border-2 p-3 ${NODE_STYLE[node.kind]}`}>
        <div className="flex items-start justify-between gap-2">
          <p className="font-bold text-ink">
            {node.kind === 'planned' && <span className="text-muted">Planned: </span>}
            {node.kind === 'use' && <span className="text-muted">Step {node.stepOrder}: </span>}
            {node.title}
          </p>
          {node.timeMs !== undefined && (
            <TimeButton ms={node.timeMs} label={node.kind === 'planned' ? 'Dadi mentions it at' : 'Play from'} className="-my-1.5 -mr-1 shrink-0" />
          )}
        </div>
        {node.lines.length > 0 && (
          <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 text-[0.97rem]">
            {node.lines.map((l) => (
              <div key={l.label} className="contents">
                <dt className="text-muted">{l.label}</dt>
                <dd className="font-semibold text-ink">{l.text}</dd>
              </div>
            ))}
          </dl>
        )}
        {node.note && <p className="mt-1 text-sm text-ink-2">{node.note}</p>}
      </div>
    </li>
  )
}

export function LedgerView() {
  const { recipe, batches } = useRecipe()
  const ledger = recipe.ledger
  const conflicts = ledger?.conflicts ?? []
  const history = [...(recipe.history ?? [])].sort(
    (a, b) => (a.event_bounds_ms?.[0] ?? Infinity) - (b.event_bounds_ms?.[0] ?? Infinity),
  )

  return (
    <div className="flex flex-col gap-8">
      <section aria-labelledby="batches-title">
        <h2 id="batches-title" className="text-2xl">
          Batch history
        </h2>
        <p className="mt-1 text-ink-2">
          How each ingredient was set aside, used and kept for later. Amounts stay in Dadi’s units: a spoonful is never turned into grams.
        </p>

        {conflicts.length > 0 && (
          <ul className="mt-4 flex flex-col gap-2">
            {conflicts.map((c, i) => (
              <li key={`${c.code}-${i}`} className="flex gap-2 rounded-2xl border-2 border-chili bg-chili-soft p-3 text-ink">
                <WarnIcon size={20} className="mt-0.5 shrink-0 text-chili" />
                <span>
                  <strong className="text-chili">Conflict.</strong> {c.message}
                </span>
              </li>
            ))}
          </ul>
        )}

        <div className="mt-4 grid gap-4 md:grid-cols-2">
          {(recipe.ingredients ?? []).map((line) => {
            const chain = batchChain(recipe, line.batch_id, batches)
            return (
              <article key={line.batch_id} className="card p-4">
                <header className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-lg">{line.name}</h3>
                  <span className="flex items-center gap-2">
                    {line.display?.trim() && (
                      <span className="rounded-lg bg-carrot-soft px-2 py-0.5 font-bold text-carrot-ink">{line.display}</span>
                    )}
                    <ProvenanceBadge provenance={line.provenance} />
                  </span>
                </header>
                {chain.length > 0 ? (
                  <ol aria-label={`${line.name} history`}>
                    {chain.map((n) => (
                      <Node key={n.key} node={n} />
                    ))}
                  </ol>
                ) : (
                  <p className="text-sm text-muted">No recorded movements.</p>
                )}
              </article>
            )
          })}
        </div>

        {(ledger?.unresolved_fields ?? []).length > 0 && (
          <div className="mt-4 rounded-2xl border border-dashed border-line bg-surface-2/60 p-3">
            <p className="eyebrow">Still open in the ledger</p>
            <ul className="mt-1 flex flex-wrap gap-1.5">
              {ledger!.unresolved_fields!.map((f) => (
                <li key={f} className="rounded-full border border-line bg-surface px-2.5 py-0.5 font-mono text-xs text-ink-2">
                  {f}
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>

      {history.length > 0 && (
        <section aria-labelledby="history-title">
          <h2 id="history-title" className="text-2xl">
            What happened in the video
          </h2>
          <p className="mt-1 text-ink-2">The faithful record, including what was only planned or held back.</p>
          <ol className="mt-3 flex flex-col divide-y divide-line rounded-2xl border border-line bg-surface">
            {history.map((h) => {
              const meta = EXECUTION[h.execution_status]
              const tone =
                meta.tone === 'done'
                  ? 'bg-steel text-on-steel'
                  : meta.tone === 'warn'
                    ? 'bg-chili-soft text-chili'
                    : meta.tone === 'plan'
                      ? 'border-[1.5px] border-dashed border-steel text-ink-2'
                      : 'bg-surface-2 text-muted'
              return (
                <li key={h.action_id} className="flex items-center gap-2 px-2 py-1.5 sm:px-3">
                  {h.event_bounds_ms ? (
                    <TimeButton ms={h.event_bounds_ms[0]} className="shrink-0" />
                  ) : (
                    <span className="tap shrink-0" />
                  )}
                  <span className="min-w-0 flex-1 text-ink">{h.summary}</span>
                  <span className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-bold ${tone}`}>{meta.label}</span>
                </li>
              )
            })}
          </ol>
        </section>
      )}
    </div>
  )
}

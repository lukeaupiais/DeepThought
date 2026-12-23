import { useEffect, useState } from 'react';
import type { GraphClient } from './client';
import { shortName } from './names';
import type { Flow, FlowChange, FlowStep, FlowsView } from './view';

/** A step in a few words: what it does, then to what. */
export function stepWords(step: FlowStep): [string, string] {
  const target = step.target ?? '';
  switch (step.kind) {
    case 'checks':
      // What the branch tests: a call's answer or failure, a value, a missing value.
      return ['checks', `${target} ${step.detail || 'answer'}${step.stops ? ' · stops' : ''}`];
    case 'reads':
    case 'writes':
      return [step.kind, step.detail ? `${target} (${step.detail})` : target];
    case 'sends':
      // The keys of the message, when it is built from a literal.
      return ['sends', step.detail ? `${target} {${step.detail}}` : target];
    case 'planned':
      return ['+', target];
    default:
      return [step.kind, target];
  }
}

/** What a flow is called: the route, method or message it handles, else its entry. */
export function flowName(flow: Flow): string {
  return flow.triggers.length ? flow.triggers.map((t) => t.name).join(' · ') : flow.name;
}

/** What a plan's layer does to a flow, as diff lines: − removed, + added. */
export function changeLines(change: FlowChange): [string, string][] {
  const lines: [string, string][] = [];
  if (change.mark === 'removed') for (const s of change.signature ?? []) lines.push(['−', s]);
  if (change.mark === 'added') for (const s of change.signature ?? []) lines.push(['+', s]);
  for (const s of change.removed ?? []) lines.push(['−', s]);
  for (const s of change.added ?? []) lines.push(['+', s]);
  return lines;
}

/** Why a flow carries its mark, for its tooltip. */
function changeWhy(change: FlowChange): string {
  return [
    change.changed_code?.length && `runs changed ${change.changed_code.join(', ')}`,
    change.reads_changed_data?.length && `reads data a changed flow writes: ${change.reads_changed_data.join(', ')}`,
    change.trigger_changed && `the plan changes what sends ${change.trigger_changed}`,
    change.blind && `${change.blind} calls nothing linked`,
  ]
    .filter(Boolean)
    .join('\n');
}

export interface FlowsProps {
  client: GraphClient;
  repo: string;
  snapshot: string;
  component: string;
  plan?: string;
  /** Open the code of a step. */
  goTo(path: string, line: number, name?: string): void;
  /** Colour flows by their steps alone, without what the plan may do to their behaviour. */
  stepsOnly?: boolean;
}

/** The tone of a flow from its steps: what needs you before what changes. */
export function stepsTone(flow: Flow): Flow['plan'] {
  return (['red', 'indigo', 'grey'] as const).find((tone) => flow.steps.some((s) => s.plan === tone));
}

/**
 * What a part does, one flow per entry: the routes it handles, the messages
 * it consumes and the code nothing calls, each a column of steps in the
 * order the code runs them. Tapping a step opens its code; a request or
 * message step leads on to the code that answers it, in its own part. With a plan,
 * colour says what the plan does: red needs you, indigo the plan changes
 * it, grey settled; code the plan adds is a dashed step where it goes. A
 * plan with a layer also marks what it does to each flow's behaviour, and
 * lists the signature lines it adds and removes.
 */
export function Flows({ client, repo, snapshot, component, plan, goTo, stepsOnly }: FlowsProps) {
  const [view, setView] = useState<FlowsView | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setView(null);
    client
      .flows(repo, snapshot, component, plan)
      .then((v) => {
        if (!live) return;
        setView(v);
        setOpen(v.flows[0]?.id ?? null);
      })
      .catch(() => live && setView(null));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, component, plan]);
  if (!view || view.flows.length === 0) return null;
  return (
    <section className="dt-flows" aria-label="Flows">
      <h3 className="dt-flows-title">Flows</h3>
      <ul className="dt-flows-list">
        {view.flows.map((flow) => {
          const isOpen = open === flow.id;
          const tone = stepsOnly ? stepsTone(flow) : flow.plan;
          return (
            <li key={flow.id} className={`dt-flow${tone ? ` is-${tone}` : ''}${flow.triggers.length ? '' : ' is-untriggered'}`}>
              <button
                type="button"
                className="dt-flow-head"
                aria-expanded={isOpen}
                title={flow.triggers.length ? flow.name : `${flow.name}: no known trigger`}
                onClick={() => setOpen(isOpen ? null : flow.id)}
              >
                <span className="dt-flow-name">{flowName(flow)}</span>
                {flow.change && !stepsOnly && (
                  <span className="dt-flow-mark" title={changeWhy(flow.change) || undefined}>
                    {flow.change.mark}
                  </span>
                )}
                <span className="dt-flow-n">{flow.steps.length}</span>
              </button>
              {isOpen && (
                <ol className="dt-flow-steps">
                  {flow.change &&
                    changeLines(flow.change).map(([sign, line], i) => (
                      <li key={`change-${i}`} className={`dt-flow-diff ${sign === '+' ? 'is-added' : 'is-removed'}`}>
                        <span className="dt-step-kind">{sign}</span>
                        <span className="dt-step-words">{line}</span>
                      </li>
                    ))}
                  {flow.steps.map((step, i) => {
                    const [kind, words] = stepWords(step);
                    return (
                      <li key={i}>
                        <button
                          type="button"
                          className={`dt-step is-${step.kind}${step.plan ? ` is-${step.plan}` : ''}`}
                          title={[step.reason, step.stops_with && `stops: ${step.stops_with}`, step.within && `${step.within} · ${step.file}:${step.line}`].filter(Boolean).join('\n') || undefined}
                          disabled={!step.file || !step.line}
                          onClick={() => step.file && step.line && goTo(step.file, step.line, step.within ?? undefined)}
                        >
                          <span className="dt-step-kind">{kind}</span>
                          <span className="dt-step-words">{words}</span>
                          {step.line ? <span className="dt-step-line">:{step.line}</span> : null}
                        </button>
                        {step.to?.file && step.to.line ? (
                          <button
                            type="button"
                            className="dt-step-next"
                            title={`${step.to.name ?? ''} · ${step.to.file}:${step.to.line}`}
                            onClick={() => goTo(step.to!.file!, step.to!.line!, step.to!.name ?? undefined)}
                          >
                            → {shortName(step.to.component?.name ?? step.to.name ?? '')}
                          </button>
                        ) : null}
                      </li>
                    );
                  })}
                  {flow.left_out > 0 && <li className="dt-muted dt-small">+{flow.left_out} more steps</li>}
                  {flow.unresolved > 0 && (
                    <li className="dt-muted dt-small" title="Calls into libraries or code the graph could not resolve">
                      {flow.unresolved} calls not followed
                    </li>
                  )}
                </ol>
              )}
            </li>
          );
        })}
      </ul>
      {view.left_out > 0 && <p className="dt-muted dt-small">+{view.left_out} more flows</p>}
    </section>
  );
}

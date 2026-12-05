import { useEffect, useState } from 'react';
import type { HostBridge } from './bridge';
import type { GraphClient } from './client';
import { Evidence, FileLink } from './Inspector';
import { shortName } from './names';
import {
  contractKindWords,
  kindWords,
  type LensComponent,
  type LensFlow,
  type LensImpact,
  type LensView,
  type Opening,
} from './view';

const ROLE_WORDS: Record<string, [string, string]> = {
  api: ['route or RPC handler', 'route or RPC handlers'],
  consumer: ['message consumer', 'message consumers'],
  test: ['test', 'tests'],
  main: ['main function', 'main functions'],
  ui: ['UI file', 'UI files'],
  module: ['piece of module-level code', 'pieces of module-level code'],
  uncalled: ['declaration nothing calls', 'declarations nothing calls'],
  managed: ['framework-run method', 'framework-run methods'],
  interface: ['interface method', 'interface methods'],
  run: ['job run inside it', 'jobs run inside it'],
  receives_value: ['place receiving its values', 'places receiving its values'],
};

const roleWords = (role: string, n: number) => {
  const words = ROLE_WORDS[role] ?? [role.replace(/_/g, ' '), role.replace(/_/g, ' ')];
  return `${n} ${n === 1 ? words[0] : words[1]}`;
};

function Where({ component }: { component: LensComponent | null }) {
  if (!component) return <span className="dt-muted">in no component</span>;
  return (
    <span className="dt-lens-component" title={component.name}>
      {shortName(component.name)}
    </span>
  );
}

function FlowList({
  title,
  flow,
  bridge,
  calledAt,
}: {
  title: string;
  flow: LensFlow;
  bridge: HostBridge;
  /** Whether the call lines are in the other declaration (callers) or here (callees). */
  calledAt: 'there' | 'here';
}) {
  return (
    <section className="dt-lens-section">
      <h3>
        {title} <span className="dt-muted">{flow.complete ? flow.count : `first ${flow.items.length} of ${flow.count}`}</span>
      </h3>
      {flow.count === 0 && <p className="dt-muted dt-small">None in the graph.</p>}
      <ul className="dt-hop">
        {flow.items.map((item) => (
          <li key={item.qualified_name ?? `${item.file}:${item.line}`}>
            <strong>{item.name}</strong> <Evidence type={item.evidence_type} />
            {item.elsewhere && (
              <>
                {' '}
                <Where component={item.component} />
              </>
            )}
            <div>
              <FileLink
                bridge={bridge}
                path={item.file}
                line={calledAt === 'there' ? (item.at[0] ?? item.line) : item.line}
              />
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

export interface LensProps {
  client: GraphClient;
  bridge: HostBridge;
  repo: string;
  snapshot: string;
  path: string;
  line: number;
  /** Open the map at a place, when the host shows one. */
  onShowOnMap?: (at: Opening & { box?: string }) => void;
}

/**
 * The Lens: the code at the cursor, with who calls it and what it calls, the
 * contracts it shares with code it never imports, and what depends on it up
 * to the entry points that run it.
 */
export function Lens({ client, bridge, repo, snapshot, path, line, onShowOnMap }: LensProps) {
  const [lens, setLens] = useState<LensView | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setError(null);
    client
      .lens(repo, snapshot, path, line)
      .then((l) => live && setLens(l))
      .catch((e: Error) => {
        if (!live) return;
        setLens(null);
        setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, path, line]);

  // What depends on it is a longer walk: the rest shows first.
  const [impact, setImpact] = useState<{ at: string; impact: LensImpact | null; error?: string } | null>(null);
  useEffect(() => {
    let live = true;
    setImpact(null);
    client
      .lensImpact(repo, snapshot, path, line)
      .then((i) => live && setImpact({ at: i.qualified_name, impact: i.impact }))
      .catch((e: Error) => live && setImpact({ at: '', impact: null, error: e.message }));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, path, line]);

  if (error) return <div className="dt-inspector-body dt-muted">{error}</div>;
  if (!lens) return <div className="dt-inspector-body dt-muted">Reading the graph…</div>;
  const { here, flow, coupling } = lens;
  const hidden = coupling.filter((c) => c.other_count > 0);
  return (
    <div className="dt-inspector-body dt-lens">
      <h2>
        {here.name} <span className="dt-muted dt-small">{kindWords(here.kind ?? '')}</span>
      </h2>
      <div className="dt-small">
        <FileLink bridge={bridge} path={here.file} line={here.line} /> · <Where component={here.component} />
        {here.members > 0 && <span className="dt-muted"> · read with its {here.members} members</span>}
      </div>
      {onShowOnMap && here.component && (
        <button
          type="button"
          className="dt-open"
          onClick={() => onShowOnMap({ component: here.component!.id, path: here.file, box: here.qualified_name })}
        >
          Show on map
        </button>
      )}

      {flow.callers.count + flow.callees.count + coupling.length === 0 && (
        <p className="dt-muted dt-small">
          No stored calls or contracts on it, either way. What reads it or runs it is under Impact; the levels above show
          where it sits.
        </p>
      )}
      {flow.callers.count > 0 && <FlowList title="Called by" flow={flow.callers} bridge={bridge} calledAt="there" />}
      {flow.callees.count > 0 && <FlowList title="Calls" flow={flow.callees} bridge={bridge} calledAt="here" />}

      {coupling.length > 0 && <section className="dt-lens-section">
        <h3>
          Coupled through contracts <span className="dt-muted">{hidden.length}</span>
        </h3>
        {coupling.map((c) => (
          <div key={c.contract.id} className="dt-lens-contract">
            <div>
              {c.here.join(', ')} {contractKindWords(c.contract.kind ?? '')} <strong>{c.contract.name}</strong>
            </div>
            <div className="dt-muted dt-small">
              {c.other_count === 0
                ? 'Nothing else in the graph touches it.'
                : `${c.other_count} other place${c.other_count === 1 ? '' : 's'}` +
                  (c.other_components ? `, in ${c.other_components} other component${c.other_components === 1 ? '' : 's'}` : '')}
            </div>
            <ul className="dt-hop">
              {c.others.map((o) => (
                <li key={`${o.qualified_name}:${o.role}`}>
                  <strong>{o.name}</strong> {o.role}
                  {o.via.length > 0 && (
                    <span className="dt-muted" title={o.via.join(', ')}>
                      {' '}
                      {o.via.length > 2 ? `${o.via.length} columns` : o.via.join(', ')}
                    </span>
                  )}{' '}
                  <Evidence type={o.evidence_type} />
                  {o.elsewhere && (
                    <>
                      {' '}
                      <Where component={o.component} />
                    </>
                  )}
                  <div>
                    <FileLink bridge={bridge} path={o.file} line={o.line} />
                  </div>
                </li>
              ))}
            </ul>
            {c.others.length < c.other_count && (
              <div className="dt-muted dt-small">first {c.others.length} of {c.other_count} shown</div>
            )}
          </div>
        ))}
      </section>}

      {!impact && (
        <section className="dt-lens-section">
          <h3>Impact</h3>
          <p className="dt-muted dt-small">Walking what depends on it…</p>
        </section>
      )}
      {impact?.error && (
        <section className="dt-lens-section">
          <h3>Impact</h3>
          <p className="dt-muted dt-small">The walk did not finish: {impact.error}</p>
        </section>
      )}
      {impact?.impact && <ImpactSection impact={impact.impact} bridge={bridge} />}
    </div>
  );
}

function ImpactSection({ impact, bridge }: { impact: LensImpact; bridge: HostBridge }) {
  return (
    <>
      {(
        <section className="dt-lens-section">
          <h3>Impact</h3>
          <p className="dt-small">
            {impact.dependents === 0
              ? 'Nothing in the graph depends on it.'
              : `${impact.dependents} declaration${impact.dependents === 1 ? '' : 's'} in ${impact.files} file${
                  impact.files === 1 ? '' : 's'
                } depend on it, across ${impact.by_component.length} component${impact.by_component.length === 1 ? '' : 's'}.`}
          </p>
          {Object.keys(impact.entry_points).length > 0 && (
            <p className="dt-small">
              Run from:{' '}
              {Object.entries(impact.entry_points)
                .map(([role, n]) => roleWords(role, n))
                .join(', ')}
            </p>
          )}
          {impact.crosses_contracts.length > 0 && (
            <p className="dt-small">Crosses {impact.crosses_contracts.join(', ')}</p>
          )}
          <ul className="dt-hop">
            {impact.groups.map((g) => (
              <li key={g.id}>
                <strong>{roleWords(g.role, g.count)}</strong>{' '}
                {g.file && <FileLink bridge={bridge} path={g.file} />}
                {g.examples.map((e, i) => (
                  <div key={i} className="dt-muted dt-small dt-chain">
                    {e.serves && <strong>{e.serves} </strong>}
                    {e.chain ?? e.entry}
                  </div>
                ))}
              </li>
            ))}
          </ul>
          {impact.groups_left_out > 0 && (
            <div className="dt-muted dt-small">{impact.groups_left_out} more groups not shown</div>
          )}
          <p className="dt-muted dt-small">
            Walk: {impact.walk}
            {impact.unlinked_calls > 0 &&
              `; ${impact.unlinked_calls} call${impact.unlinked_calls === 1 ? '' : 's'} with its name that no rule linked`}
            .
          </p>
        </section>
      )}
    </>
  );
}

import { useEffect, useState } from 'react';
import type { GraphClient } from './client';
import { Focused } from './Focused';
import { RequestPath } from './RequestPath';
import type { FocusBox } from './focus';
import { shortName } from './names';
import { contractKindWords, kindWords, type LensImpact, type LensPlace, type LensView, type RequestPathView } from './view';

const SHOWN = 3;

function place(file: string | null, line?: number | null): string {
  if (!file) return '';
  const parts = file.split('/');
  const short = parts.slice(-2).join('/');
  return line ? `${short}:${line}` : short;
}

const ROLE: Record<string, [string, string]> = {
  api: ['route or RPC handler', 'route or RPC handlers'],
  consumer: ['message consumer', 'message consumers'],
  test: ['test', 'tests'],
  main: ['main function', 'main functions'],
  ui: ['UI file', 'UI files'],
  module: ['module-level code', 'module-level code'],
  uncalled: ['declaration nothing calls', 'declarations nothing calls'],
  managed: ['framework-run method', 'framework-run methods'],
  interface: ['interface method', 'interface methods'],
  run: ['job', 'jobs'],
  receives_value: ['place receiving its values', 'places receiving its values'],
};

function entryWords(impact: LensImpact): string {
  const roles = Object.entries(impact.entry_points).filter(([r]) => r !== 'test');
  if (!roles.length) return impact.dependents ? `${impact.dependents} places depend on it; no entry point reached` : 'Nothing depends on it';
  const total = roles.reduce((n, [, c]) => n + c, 0);
  const serves = impact.groups.flatMap((g) => g.examples.map((e) => e.serves).filter(Boolean)).slice(0, 2);
  const kinds = roles.map(([r, n]) => `${n} ${n === 1 ? ROLE[r]?.[0] ?? r : ROLE[r]?.[1] ?? r}`).join(', ');
  return `${total} entry point${total === 1 ? '' : 's'}${serves.length ? `: ${serves.join(', ')}` : ''} (${kinds})`;
}

export interface CodeLevelProps {
  client: GraphClient;
  repo: string;
  snapshot: string;
  path: string;
  line: number;
  /** Move to another declaration (a caller or a callee). */
  goTo(path: string, line: number): void;
}

/**
 * The code level of the side panel: the declaration at the cursor in the
 * middle, who calls it above and what it calls below (calls leaving its
 * component dashed and marked), then the data it shares with code it never
 * imports, and what stops working if it does.
 */
export function CodeLevel({ client, repo, snapshot, path, line, goTo }: CodeLevelProps) {
  const [lens, setLens] = useState<LensView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [impact, setImpact] = useState<LensImpact | null | 'loading'>('loading');
  const [trail, setTrail] = useState<RequestPathView | null>(null);
  const [following, setFollowing] = useState(false);
  useEffect(() => {
    let live = true;
    setLens(null);
    setTrail(null);
    setFollowing(false);
    client
      .requestPath(repo, snapshot, path, line)
      .then((p) => live && setTrail(p))
      .catch(() => live && setTrail(null));
    setError(null);
    setImpact('loading');
    client.lens(repo, snapshot, path, line).then((l) => live && setLens(l)).catch((e: Error) => live && setError(e.message));
    client
      .lensImpact(repo, snapshot, path, line)
      .then((i) => live && setImpact(i.impact))
      .catch(() => live && setImpact(null));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, path, line]);
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!lens) return <p className="dt-muted dt-small">Loading…</p>;
  const { here, flow, coupling } = lens;
  if (following && trail) {
    return (
      <>
        <h2 className="dt-panel-title">Follow this request</h2>
        <p className="dt-muted dt-small">
          from {here.name} · {place(here.file, here.line)}
        </p>
        <RequestPath view={trail} goTo={goTo} />
        <button type="button" className="dt-panel-up dt-path-backbtn" onClick={() => setFollowing(false)}>
          ← Back to the code view
        </button>
      </>
    );
  }
  const hereId = here.qualified_name;
  // A member of the same type as the declaration is named by its member name.
  const owner = here.name?.includes('.') ? here.name.slice(0, here.name.lastIndexOf('.') + 1) : null;
  const named = (name: string | null) => (name && owner && name.startsWith(owner) ? name.slice(owner.length) : name ?? '?');
  const box = (p: LensPlace, i: string): FocusBox & { role?: string; file?: string | null; line?: number | null } => ({
    id: i,
    name: named(p.name),
    kind: p.kind ?? 'code',
    group: 'inside',
    root: null,
    manifest: null,
    files: 1,
    shared_name: false,
    outside: p.elsewhere,
    role: p.elsewhere ? `${shortName(p.component?.name ?? '')}` : place(p.file),
    file: p.file,
    line: p.line,
  });
  // Code that runs first; tests that call it are counted, not drawn.
  const running = flow.callers.items.filter((p) => !p.test);
  const tests = flow.callers.items.length - running.length;
  const callers = running.slice(0, SHOWN).map((p, i) => box(p, `caller:${i}`));
  // Calls that go on to send a request, a message or a write come first:
  // they are where this code leaves its part of the system.
  const sends = new Set((trail?.legs ?? []).map((l) => `${l.at.file}:${l.at.line}`));
  const leaves = (p: LensPlace) => sends.has(`${p.file}:${p.line}`);
  const ordered = [...flow.callees.items.filter(leaves), ...flow.callees.items.filter((p) => !leaves(p))];
  const callees = ordered.slice(0, SHOWN).map((p, i) => box(p, `callee:${i}`));
  const hot = ordered.slice(0, SHOWN).findIndex(leaves);
  const boxes = [
    { id: hereId, name: here.name ?? '?', kind: here.kind ?? 'code', group: 'inside', root: null, manifest: null, files: 1, shared_name: false },
    ...callers,
    ...callees,
  ];
  const lines = [
    ...callers.map((c) => ({ id: `l:${c.id}`, from: c.id, to: hereId, kind: 'CALLS', reads_as: '', label: '', links: 1, evidence_type: 'resolved', evidence_counts: {}, rules: [], contracts: [] })),
    ...callees.map((c, i) => ({
      id: `l:${c.id}`,
      from: hereId,
      to: c.id,
      kind: 'CALLS',
      reads_as: '',
      label: i === 0 ? `calls · ${flow.callees.count}` : '',
      links: 1,
      evidence_type: 'resolved',
      evidence_counts: {},
      rules: [],
      contracts: [],
    })),
  ];
  const shared = coupling.filter((c) => c.other_count > 0);
  const moreCallers = flow.callers.count - callers.length - tests;
  const moreCallees = flow.callees.count - callees.length;
  return (
    <>
      <h2 className="dt-panel-title">{here.name}</h2>
      <p className="dt-muted dt-small">
        {kindWords(here.kind ?? '').toLowerCase()} · {place(here.file, here.line)}
        {here.component ? ` · in ${shortName(here.component.name)}` : ''}
      </p>
      {trail && trail.legs.length > 0 && (
        <button type="button" className="dt-path-follow" onClick={() => setFollowing(true)}>
          Follow this request · {trail.legs.length}
          {trail.left_out ? '+' : ''} step{trail.legs.length === 1 ? '' : 's'} →
        </button>
      )}
      {flow.callers.count > 0 && <p className="dt-code-cap">Called by · {flow.callers.count}</p>}
      <Focused
        boxes={boxes as never}
        lines={lines as never}
        here={hereId}
        toward={hot >= 0 ? `callee:${hot}` : null}
        label={`${here.name}, who calls it and what it calls`}
        tapOpens
        onOpen={(b) => {
          const p = b as unknown as { file?: string | null; line?: number | null };
          if (p.file && p.line) goTo(p.file, p.line);
        }}
      />
      {(moreCallers > 0 || moreCallees > 0 || tests > 0) && (
        <p className="dt-muted dt-small dt-code-more">
          {[
            moreCallers > 0 && `+${moreCallers} more callers`,
            tests > 0 && `${tests} test${tests === 1 ? '' : 's'} call it`,
            moreCallees > 0 && `+${moreCallees} more calls`,
          ]
            .filter(Boolean)
            .join(' · ')}
        </p>
      )}
      {!flow.callers.count && !flow.callees.count && (
        <p className="dt-muted dt-small">Nothing in the graph calls it, and it calls nothing stored.</p>
      )}
      {shared.length > 0 && (
        <section className="dt-code-section">
          <h3>Shares data with code it never imports</h3>
          {shared.map((c) => {
            // Name the other parts and what they do with it; code that only
            // carries the contract's types says nothing a reader needs.
            const acting = c.others.filter((o) => !/^carries/.test(o.role));
            const away = acting.filter((o) => o.elsewhere && o.component);
            const parts = [...new Map(away.map((o) => [`${o.role} ${o.component!.id}`, `${o.role} in ${shortName(o.component!.name)} ↗`])).values()];
            const rest = acting.length - away.length;
            const words = parts.length
              ? `${parts.slice(0, 2).join(', ')}${parts.length > 2 ? `, +${parts.length - 2} more` : ''}${rest ? ` · also ${rest} here` : ''}`
              : acting.length
                ? `also ${acting[0].role === 'writes' ? 'written' : 'used'} in ${acting.length} place${acting.length === 1 ? '' : 's'}`
                : `its types carried in ${c.other_count} place${c.other_count === 1 ? '' : 's'}`;
            return (
              <div key={c.contract.id} className="dt-chip">
                {contractKindWords(c.contract.kind ?? '')} <strong>{c.contract.name}</strong> · {words}
              </div>
            );
          })}
        </section>
      )}
      <section className="dt-code-section">
        <h3>If this stops working</h3>
        <p className="dt-small">{impact === 'loading' ? 'Following what depends on it…' : impact ? entryWords(impact) : 'Could not follow what depends on it.'}</p>
      </section>
    </>
  );
}

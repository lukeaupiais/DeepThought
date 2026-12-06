import { useEffect, useState } from 'react';
import type { GraphClient } from './client';
import { Focused, Skeleton } from './Focused';
import { contractMark } from './marks';
import { RequestPath } from './RequestPath';
import type { FocusBox } from './focus';
import { shortName } from './names';
import { OverlayPicture, overlayAt, overlayWords } from './Overlay';
import { reachedWords } from './PlanPage';
import { DECISIONS, contractKindWords, kindWords, type LensImpact, type LensPlace, type LensView, type Marks, type OverlayEntry, type PlanPlace, type PlannedLine, type RequestPathView } from './view';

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

/** Each kind of entry point: its mark and how it reads. */
const ENTRY: Record<string, [string, string]> = {
  api: ['⇄', 'route or RPC handler'],
  consumer: ['≡', 'message consumer'],
  main: ['▶', 'program start'],
  run: ['▶', 'job'],
  ui: ['▯', 'screen'],
  module: ['▯', 'runs when its module loads'],
  uncalled: ['○', 'nothing in the code calls it directly'],
  managed: ['◇', 'run by its framework'],
  interface: ['◇', 'called through an interface'],
  receives_value: ['→', 'receives its values'],
};

/** "name (path/file.go:12)" as its parts. */
function entryAt(entry: string | undefined): { name: string; file: string | null; line: number | null } {
  const m = /^(.*) \((.+):(\d+)\)$/.exec(entry ?? '');
  return m ? { name: m[1], file: m[2], line: Number(m[3]) } : { name: entry ?? '?', file: null, line: null };
}

export interface ImpactRow {
  icon: string;
  title: string;
  words: string;
  file: string | null;
  line: number | null;
}

/** What stops working, one row per entry point reached; tests are counted, not listed. */
export function impactRows(impact: LensImpact): { total: number; rows: ImpactRow[]; tests: number } {
  const rows: ImpactRow[] = [];
  let tests = 0;
  for (const g of impact.groups) {
    if (g.role === 'test') {
      tests += g.count;
      continue;
    }
    const [icon, words] = ENTRY[g.role] ?? ['•', ROLE[g.role]?.[0] ?? g.role];
    const ex = g.examples[0] ?? {};
    const at = entryAt(ex.entry);
    const where = at.file ? place(at.file) : g.file ? place(g.file) : '';
    rows.push({
      icon,
      title: ex.serves ?? at.name,
      words: [words, where, g.count > 1 ? `+${g.count - 1} more like it` : ''].filter(Boolean).join(' · '),
      file: at.file ?? g.file ?? null,
      line: at.line ?? ex.line ?? null,
    });
  }
  const total = Object.entries(impact.entry_points).filter(([r]) => r !== 'test').reduce((n, [, c]) => n + c, 0);
  return { total, rows, tests };
}

export interface CodeLevelProps {
  client: GraphClient;
  repo: string;
  snapshot: string;
  path: string;
  line: number;
  /** Move to another declaration (a caller or a callee). */
  goTo(path: string, line: number, name?: string): void;
  /** Show who else uses a contract this code shares. */
  onContract?(id: string, name: string): void;
  /** Told the declaration's name, for the path trail. */
  onName?(name: string): void;
  /** The name of what is being opened, drawn in the middle while it loads. */
  opening?: string;
  width?: number;
  /** The places a plan kept in the graph reaches, each with its decision. */
  places?: PlanPlace[];
  /** The plan's proposed code (its overlay). */
  overlay?: OverlayEntry[];
  /** The plan's step ids in order, so steps read by their number. */
  stepOrder?: string[];
}

/** The plan's decision on a declaration: matched by file and line, else by file and name. */
export function decisionAt(places: PlanPlace[], at: { file: string | null; line: number | null; name?: string | null }): PlanPlace | null {
  if (!at.file) return null;
  const inFile = places.filter((p) => p.file === at.file);
  return inFile.find((p) => p.line != null && p.line === at.line) ?? (at.name ? inFile.find((p) => p.name === at.name) : undefined) ?? null;
}

function DecisionRow({ place, order }: { place: PlanPlace; order?: string[] }) {
  const d = DECISIONS.find((x) => x.role === place.role);
  const why: Record<string, string> = {
    open: 'The plan reaches it. Nothing is decided yet.',
    change: 'It needs its own work.',
    covered: 'A step already handles it.',
    not_affected: 'The plan reaches it but nothing changes here.',
  };
  return (
    <div className={`dt-decision is-${d?.tone ?? 'quiet'}`}>
      <div className="dt-decision-v">{d?.words ?? place.role}</div>
      <div>{place.reason || why[place.role]}</div>
      {place.edits.length > 0 && <div className="dt-muted dt-small">{reachedWords(place, order)}</div>}
    </div>
  );
}

/**
 * The code level of the side panel: the declaration at the cursor in the
 * middle, who calls it above and what it calls below (calls leaving its
 * component dashed and marked), then the data it shares with code it never
 * imports, and what stops working if it does.
 */
export function CodeLevel({ client, repo, snapshot, path, line, goTo, onContract, onName, opening, width, places, overlay, stepOrder }: CodeLevelProps) {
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
  const name = lens?.here.name ?? null;
  useEffect(() => {
    if (name) onName?.(name);
  }, [name]); // eslint-disable-line react-hooks/exhaustive-deps
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!lens)
    return (
      <>
        <h2 className="dt-panel-title">{opening ?? path.split('/').pop()}</h2>
        <p className="dt-muted dt-small">reading…</p>
        <Skeleton name={opening ?? `${path.split('/').pop()}:${line}`} width={width} />
      </>
    );
  const { here, flow, coupling } = lens;
  if (following && trail) {
    const parts = new Set(trail.legs.flatMap((l) => [l.from.id, l.to.id]));
    return (
      <>
        <h2 className="dt-panel-title">Follow this request</h2>
        <p className="dt-muted dt-small">
          from {here.name} · {place(here.file, here.line)} · {trail.legs.length} call{trail.legs.length === 1 ? '' : 's'} to {Math.max(0, parts.size - 1)} part
          {parts.size === 2 ? '' : 's'}
        </p>
        <RequestPath view={trail} goTo={goTo} />
        <button type="button" className="dt-openbar" onClick={() => setFollowing(false)}>
          Back to the code ↑
        </button>
      </>
    );
  }
  const hereId = here.qualified_name;
  // A member of the same type as the declaration is named by its member name.
  const owner = here.name?.includes('.') ? here.name.slice(0, here.name.lastIndexOf('.') + 1) : null;
  const named = (n: string | null) => (n && owner && n.startsWith(owner) ? n.slice(owner.length) : n ?? '?');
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
  const moreCallers = flow.callers.count - callers.length - tests;
  const moreCallees = flow.callees.count - callees.length;
  const boxes = [
    { id: hereId, name: here.name ?? '?', kind: here.kind ?? 'code', group: 'inside', root: null, manifest: null, files: 1, shared_name: false },
    ...callers,
    ...callees,
  ];
  // The plan's decisions on this code and on the code drawn around it.
  const decided = places ? decisionAt(places, here) : null;
  const planMarks: Marks = places
    ? Object.fromEntries(
        [
          [hereId, decided],
          ...[...callers, ...callees].map((b) => [b.id, decisionAt(places, b as { file: string | null; line: number | null; name: string })] as const),
        ]
          .filter(([, p]) => p)
          .map(([id, p]) => [id, { [(p as PlanPlace).role]: 1 }]),
      )
    : {};
  // The plan's proposed code here: what it does to this declaration, drawn
  // on its box, and the links it adds or takes away, drawn as lines (to a
  // box of their own when the other end is not drawn yet).
  const proposed = overlay ? overlayAt(overlay, here) : [];
  const planned: PlannedLine[] = [];
  const ghosts: typeof boxes = [];
  const boxFor = (name: string, isNew: boolean): string => {
    const drawn = boxes.find((b) => b.name === name || b.name.endsWith(`.${name}`));
    if (drawn) return drawn.id;
    const id = `plan:${name}`;
    if (!ghosts.some((g) => g.id === id)) ghosts.push({ id, name: isNew ? `${name} (new)` : name, kind: isNew ? 'planned' : 'function', group: 'outside', root: null, manifest: null, files: 1, shared_name: false });
    // Drawn for the plan's sake, so never faded as untouched.
    planMarks[id] ??= {};
    return id;
  };
  const roleOf = (e: OverlayEntry) => (e.op === 'remove' || e.op === 'replace' ? 'removed' : e.op === 'modify' ? 'changed' : null);
  if (overlay) {
    // What the plan does to each declaration drawn, on its box.
    for (const b of [{ ...here, id: hereId }, ...[...callers, ...callees].map((c) => ({ ...(c as unknown as { file: string | null; line: number | null; name: string }), id: c.id }))]) {
      for (const e of overlayAt(overlay, b)) {
        const role = e.node?.file === b.file ? roleOf(e) : null;
        if (role) planMarks[b.id] = { ...(planMarks[b.id] ?? {}), [role]: (planMarks[b.id]?.[role as 'changed'] ?? 0) + 1 };
      }
    }
    // The links the plan adds or takes away here, from this code or to it.
    for (const e of proposed) {
      const own = e.node?.file === here.file;
      for (const l of e.links ?? []) {
        const toHere = typeof l.resolved === 'object' && l.resolved?.file === here.file;
        if (own) planned.push({ from: hereId, to: boxFor(l.to, l.resolved === 'proposed'), type: l.type, removes: e.op === 'unlink', new_from: false, new_to: l.resolved === 'proposed', steps: [e.step] });
        else if (toHere) planned.push({ from: boxFor(e.node?.name ?? e.target ?? '?', e.op === 'add'), to: hereId, type: l.type, removes: e.op === 'unlink', new_from: e.op === 'add', new_to: false, steps: [e.step] });
      }
    }
  }
  const inFile = places ? places.filter((p) => p.file === here.file).length : 0;
  const plain = { kind: 'CALLS', reads_as: '', links: 1, evidence_type: 'resolved', evidence_counts: {}, rules: [], contracts: [] };
  // What is not drawn is said on the last line of its row.
  const lines = [
    ...callers.map((c, i) => ({ ...plain, id: `l:${c.id}`, from: c.id, to: hereId, label: i === callers.length - 1 && moreCallers > 0 ? `+${moreCallers} more` : '' })),
    ...callees.map((c, i) => ({ ...plain, id: `l:${c.id}`, from: hereId, to: c.id, label: i === callees.length - 1 && moreCallees > 0 ? `+${moreCallees} more` : '' })),
  ];
  const shared = coupling.filter((c) => c.other_count > 0);
  const entry = impact && impact !== 'loading' ? impactRows(impact) : null;
  return (
    <>
      <h2 className="dt-panel-title">{here.name}</h2>
      <p className="dt-muted dt-small">
        {kindWords(here.kind ?? '').toLowerCase()} · {place(here.file, here.line)}
      </p>
      <Focused
        boxes={[...boxes, ...ghosts] as never}
        lines={lines as never}
        planned={planned}
        here={hereId}
        width={width}
        label={`${here.name}, who calls it and what it calls`}
        tapOpens
        marks={places || overlay ? planMarks : undefined}
        note={tests > 0 ? `${tests} test${tests === 1 ? '' : 's'} call it` : undefined}
        onOpen={(b) => {
          const p = b as unknown as { file?: string | null; line?: number | null; name: string };
          if (p.file && p.line) goTo(p.file, p.line, p.name);
        }}
      />
      {places && (
        <section className="dt-code-section">
          <h3>In the plan</h3>
          {decided ? (
            <DecisionRow place={decided} order={stepOrder} />
          ) : proposed.length ? null : (
            <p className="dt-muted dt-small">The plan does not reach this declaration.</p>
          )}
          {proposed.map((e, i) => (
            <div key={i} className="dt-ov-row" aria-label={overlayWords(e)}>
              <div className="dt-ov-step">Step {stepOrder?.includes(e.step) ? stepOrder.indexOf(e.step) + 1 : e.step} · {overlayWords(e)}</div>
              <OverlayPicture entry={e} />
            </div>
          ))}
          {inFile > (decided ? 1 : 0) && (
            <p className="dt-muted dt-small">
              {inFile} place{inFile === 1 ? '' : 's'} in this file {inFile === 1 ? 'is' : 'are'} in the plan.
            </p>
          )}
        </section>
      )}
      {!flow.callers.count && !flow.callees.count && (
        <p className="dt-muted dt-small">Nothing in the graph calls it, and it calls nothing stored.</p>
      )}
      <section className="dt-code-section">
        <h3>
          {impact === 'loading'
            ? 'If this stops working: following what depends on it…'
            : !impact
              ? 'If this stops working: could not follow what depends on it'
              : entry && entry.total
                ? `If this stops working, ${entry.total} entry point${entry.total === 1 ? '' : 's'} break${entry.total === 1 ? 's' : ''}`
                : impact.dependents
                  ? `If this stops working, ${impact.dependents} places depend on it; no entry point reached`
                  : 'Nothing depends on it'}
        </h3>
        {entry?.rows.map((r, i) => (
          <button key={i} type="button" className="dt-rowbtn" disabled={!r.file || !r.line} onClick={() => r.file && r.line && goTo(r.file, r.line, r.title)}>
            <span className="dt-rowbtn-i" aria-hidden="true">{r.icon}</span>
            <span className="dt-rowbtn-t">
              <b>{r.title}</b>
              <span>{r.words}</span>
            </span>
            <span className="dt-rowbtn-c" aria-hidden="true">›</span>
          </button>
        ))}
        {entry && entry.tests > 0 && <p className="dt-muted dt-small">{entry.tests} test{entry.tests === 1 ? '' : 's'} reach it too</p>}
      </section>
      {shared.length > 0 && (
        <section className="dt-code-section">
          <h3>Shares data with code it never imports</h3>
          {shared.map((c) => {
            // Name the other parts and what they do with it; code that only
            // carries the contract's types says nothing a reader needs.
            const acting = c.others.filter((o) => !/^carries/.test(o.role));
            const away = acting.filter((o) => o.elsewhere && o.component);
            const parts = [...new Map(away.map((o) => [`${o.role} ${o.component!.id}`, `${o.role} by ${shortName(o.component!.name)} ↗`])).values()];
            const rest = acting.length - away.length;
            const words = parts.length
              ? `${parts.slice(0, 2).join(', ')}${parts.length > 2 ? `, +${parts.length - 2} more` : ''}${rest ? ` · also ${rest} here` : ''}`
              : acting.length
                ? `also ${acting[0].role === 'writes' ? 'written' : 'used'} in ${acting.length} place${acting.length === 1 ? '' : 's'}`
                : `its types carried in ${c.other_count} place${c.other_count === 1 ? '' : 's'}`;
            return (
              <button key={c.contract.id} type="button" className="dt-rowbtn" onClick={() => onContract?.(c.contract.id, c.contract.name)}>
                <span className="dt-rowbtn-i" aria-hidden="true">{contractMark(c.contract.kind)?.icon ?? '⇄'}</span>
                <span className="dt-rowbtn-t">
                  <b>{c.contract.name}</b>
                  <span>
                    {contractKindWords(c.contract.kind ?? '')} · {words}
                  </span>
                </span>
                <span className="dt-rowbtn-c" aria-hidden="true">›</span>
              </button>
            );
          })}
        </section>
      )}
      {trail && trail.legs.length > 0 && (
        <button type="button" className="dt-openbar" onClick={() => setFollowing(true)}>
          Follow this request · {trail.legs.length}
          {trail.left_out ? '+' : ''} call{trail.legs.length === 1 ? '' : 's'} →
        </button>
      )}
    </>
  );
}

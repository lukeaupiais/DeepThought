import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useMemo, useState } from 'react';
import type { HostBridge } from './bridge';
import type { GraphClient } from './client';
import { Drawn } from './Drawn';
import { PANEL_MAX, foldAround } from './drawn';
import { shortName } from './names';
import { Lens } from './Lens';
import type { ArchitectureView, Box, DrawnBox, DrawnLine, InsideView, LensView, Line, OpenAt } from './view';

/**
 * The side panel: one focused picture of where the cursor is, at one of five
 * levels, with the others a click away (docs/viewer-levels.md).
 *
 * - System: the areas of the system.
 * - Area: the runnable parts of one area, and what outside it they talk to.
 * - Service: the folders of one component.
 * - Folder: the files of one folder.
 * - Code: the declaration at the cursor (the Lens).
 *
 * The first picture comes from the line under the cursor (``/api/open``): a
 * declaration opens the code; a line whose links leave its component opens
 * the area with that hop; a line touching a table, column or topic opens who
 * else uses it. Going up keeps the focus highlighted; clicking a box goes
 * down into it. Every picture keeps the focus and its neighbours and lists
 * the rest, so it stays readable in a narrow panel.
 */

export type Level = 'system' | 'area' | 'service' | 'folder' | 'code' | 'data';
const LEVELS: { id: Level; name: string }[] = [
  { id: 'system', name: 'System' },
  { id: 'area', name: 'Area' },
  { id: 'service', name: 'Service' },
  { id: 'folder', name: 'Folder' },
  { id: 'code', name: 'Code' },
];

export interface Spot {
  level: Level;
  area?: string | null;
  /** The drawn box of the component in view. */
  drawn?: string | null;
  component?: string | null;
  folder?: string;
  file?: string;
  lens?: { path: string; line: number } | null;
  toward?: string | null;
  contract?: string;
  reason?: string;
}

export interface PanelProps {
  client: GraphClient;
  bridge: HostBridge;
  elk: ELK;
  repo: string;
  snapshot: string;
  /** Where the editor's cursor is, if the host follows one. */
  cursor?: { path: string; line: number } | null;
  /** A place to start from instead of the cursor. */
  start?: Spot;
}

function dirname(path: string): string {
  const i = path.lastIndexOf('/');
  return i < 0 ? '' : path.slice(0, i);
}

export function spotFor(open: OpenAt, at: { path: string; line: number }, now: Spot | null): Spot | null {
  const base = {
    area: open.area ?? null,
    drawn: open.drawn ?? null,
    component: open.component ?? null,
    lens: open.lens ?? { path: at.path, line: at.line },
    folder: dirname(at.path),
    file: at.path,
    reason: open.reason,
  };
  switch (open.level) {
    case null:
      return now ? { ...now, lens: base.lens, file: at.path, folder: base.folder } : { level: 'code', ...base };
    case 'code':
      return { level: 'code', ...base };
    case 'area':
      return { level: 'area', ...base, toward: open.toward ?? null };
    case 'service':
      return { level: 'service', ...base };
    case 'data':
      return { level: 'data', ...base, contract: open.contract };
    case 'system':
      return { level: 'system', ...base };
  }
  return null;
}

export function Panel({ client, bridge, elk, repo, snapshot, cursor, start }: PanelProps) {
  const [spot, setSpot] = useState<Spot | null>(start ?? null);
  const [back, setBack] = useState<Spot[]>([]);
  const [held, setHeld] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Follow the cursor unless held.
  useEffect(() => {
    if (!cursor || held) return;
    let live = true;
    client
      .openAt(repo, snapshot, cursor.path, cursor.line)
      .then((open) => {
        if (!live) return;
        setError(null);
        setSpot((now) => spotFor(open, cursor, now));
      })
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, cursor?.path, cursor?.line, held]); // eslint-disable-line react-hooks/exhaustive-deps

  const go = (next: Spot) => {
    if (spot) setBack((b) => [...b.slice(-20), spot]);
    setSpot(next);
  };

  if (error && !spot) return <div className="dt-panel"><p className="dt-error dt-small">{error}</p></div>;
  if (!spot) return <div className="dt-panel"><p className="dt-muted dt-small">Put the cursor in a file of the indexed repository.</p></div>;

  const can: Record<Level, boolean> = {
    system: true,
    area: !!spot.area,
    service: !!spot.component,
    folder: !!spot.component && spot.folder !== undefined,
    code: !!spot.lens,
    data: !!spot.contract,
  };
  // With one area, the system is that area: one picture, one button.
  const whole = spot.area === 'area:.';
  if (whole) can.area = false;
  const shown = spot.level === 'data' ? 'code' : whole && spot.level === 'area' ? 'system' : spot.level;

  return (
    <div className="dt-panel">
      <div className="dt-panel-top">
        <button type="button" className="dt-panel-back" disabled={!back.length} onClick={() => {
          setSpot(back[back.length - 1]);
          setBack((b) => b.slice(0, -1));
        }} aria-label="Back">←</button>
        <div className="dt-switch dt-levels" role="group" aria-label="Level">
          {LEVELS.map((l) => (
            <button
              key={l.id}
              type="button"
              aria-pressed={shown === l.id}
              disabled={!can[l.id]}
              onClick={() => go({ ...spot, level: l.id, toward: null })}
            >
              {l.name}
            </button>
          ))}
        </div>
        <button
          type="button"
          className={`dt-panel-hold${held ? ' is-held' : ''}`}
          aria-pressed={held}
          onClick={() => setHeld((h) => !h)}
          title={held ? 'The panel stays here while you move around the code' : 'The panel follows the cursor'}
        >
          {held ? 'Held' : 'Following'}
        </button>
      </div>
      {spot.reason && <p className="dt-panel-why dt-muted">Opened here because {spot.reason}.</p>}
      {spot.level === 'system' && <SystemLevel {...{ client, elk, repo, snapshot, spot, go, bridge }} />}
      {spot.level === 'area' && <AreaLevel {...{ client, elk, repo, snapshot, spot, go }} />}
      {(spot.level === 'service' || spot.level === 'folder') && (
        <InsideLevel {...{ client, elk, repo, snapshot, spot, go, bridge }} />
      )}
      {spot.level === 'data' && <DataLevel {...{ client, elk, repo, snapshot, spot }} />}
      {spot.level === 'code' && spot.lens && (
        <Lens client={client} bridge={bridge} repo={repo} snapshot={snapshot} path={spot.lens.path} line={spot.lens.line} />
      )}
    </div>
  );
}

interface LevelProps {
  client: GraphClient;
  elk: ELK;
  repo: string;
  snapshot: string;
  spot: Spot;
  go(next: Spot): void;
}

function useLoad<T>(load: () => Promise<T>, deps: unknown[]): { value: T | null; error: string | null } {
  const [value, setValue] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setValue(null);
    setError(null);
    load()
      .then((v) => live && setValue(v))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, deps); // eslint-disable-line react-hooks/exhaustive-deps
  return { value, error };
}

function More<B extends Box>({ more, onExpand }: { more: B[]; onExpand(id: string): void }) {
  if (!more.length) return null;
  return (
    <details className="dt-panel-more">
      <summary>
        +{more.length} more not drawn
      </summary>
      <ul>
        {more.map((b) => (
          <li key={b.id}>
            <button type="button" onClick={() => onExpand(b.id)}>
              {b.name}
            </button>
          </li>
        ))}
      </ul>
    </details>
  );
}

function SystemLevel({ client, elk, repo, snapshot, spot, go, bridge }: LevelProps & { bridge: HostBridge }) {
  const { value: view, error } = useLoad(() => client.architecture(repo, snapshot), [client, repo, snapshot]);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const folded = useMemo(
    () => (view ? foldAround<DrawnBox, DrawnLine>(view.boxes, view.lines, spot.area ?? null, expanded) : null),
    [view, spot.area, expanded],
  );
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view || !folded) return <p className="dt-muted dt-small">Loading…</p>;
  const one = view.level === 'area';
  const only = one && view.boxes.length === 1 && view.boxes[0].open ? view.boxes[0] : null;
  if (only) {
    // A system that runs as one part has nothing to draw between parts:
    // its picture is the inside of that part.
    const inside: Spot = { ...spot, level: 'service', component: only.open!.component, drawn: only.id };
    return (
      <>
        <p className="dt-muted dt-small">
          The whole system runs as one part, {only.name}; showing what is inside it.
        </p>
        <InsideLevel {...{ client, elk, repo, snapshot, go, bridge }} spot={inside} />
      </>
    );
  }
  return (
    <>
      <h2 className="dt-panel-title">{one ? 'Whole system' : 'System'}</h2>
      <p className="dt-muted dt-small">
        {view.summary.areas} area{view.summary.areas === 1 ? '' : 's'} · {view.summary.drawn_boxes} running parts
        {view.summary.built_in ? ` · ${view.summary.built_in} libraries not drawn` : ''}
      </p>
      <Drawn
        elk={elk}
        boxes={folded.boxes}
        lines={folded.lines}
        focus={one ? spot.drawn : spot.area}
        label={`The system in ${view.summary.areas} areas`}
        onOpen={(b) =>
          one
            ? go({ ...spot, level: 'service', component: b.open?.component ?? b.id, drawn: b.id, area: (b as DrawnBox).area })
            : go({ ...spot, level: 'area', area: b.id, toward: null })
        }
      />
      <More more={folded.more} onExpand={(id) => setExpanded((s) => new Set([...s, id]))} />
    </>
  );
}

function AreaLevel({ client, elk, repo, snapshot, spot, go }: LevelProps) {
  const { value: view, error } = useLoad<ArchitectureView>(
    () => client.architecture(repo, snapshot, spot.area ?? undefined),
    [client, repo, snapshot, spot.area],
  );
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const pinned = useMemo(() => new Set(spot.toward ? [spot.toward] : []), [spot.toward]);
  const folded = useMemo(
    () =>
      view ? foldAround<DrawnBox, DrawnLine>(view.boxes, view.lines, spot.drawn ?? null, expanded, PANEL_MAX, pinned) : null,
    [view, spot.drawn, expanded, pinned],
  );
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view || !folded) return <p className="dt-muted dt-small">Loading…</p>;
  const inner = view.boxes.filter((b) => !b.outside).length;
  return (
    <>
      <h2 className="dt-panel-title">{view.area?.name ?? 'Area'}</h2>
      <p className="dt-muted dt-small">
        {inner} running part{inner === 1 ? '' : 's'} here · {view.boxes.length - inner} outside it that they talk to
      </p>
      <Drawn
        elk={elk}
        boxes={folded.boxes}
        lines={folded.lines}
        focus={spot.drawn}
        toward={spot.toward}
        label={`The area ${view.area?.name ?? ''}`}
        onOpen={(b) =>
          b.outside
            ? go({ ...spot, level: 'area', area: (b as DrawnBox).area, drawn: b.id, toward: null })
            : go({ ...spot, level: 'service', component: b.open?.component ?? b.id, drawn: b.id, toward: null })
        }
      />
      <More more={folded.more} onExpand={(id) => setExpanded((s) => new Set([...s, id]))} />
    </>
  );
}

function InsideLevel({ client, elk, repo, snapshot, spot, go, bridge }: LevelProps & { bridge: HostBridge }) {
  const at =
    spot.level === 'folder' ? { component: spot.component ?? '', path: spot.folder ?? '' } : { component: spot.component ?? '' };
  const { value: view, error } = useLoad<InsideView>(
    () => client.inside(repo, snapshot, at),
    [client, repo, snapshot, at.component, at.path],
  );
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  // The box holding the cursor's file: the deepest whose path contains it.
  const focus = useMemo(() => {
    if (!view || !spot.file) return null;
    let best: { id: string; depth: number } | null = null;
    for (const b of view.boxes) {
      const p = b.open?.path ?? b.file_path;
      if (!p || b.group !== 'inside') continue;
      if (spot.file === p || spot.file.startsWith(p.endsWith('/') ? p : `${p}/`)) {
        if (!best || p.length > best.depth) best = { id: b.id, depth: p.length };
      }
    }
    return best?.id ?? null;
  }, [view, spot.file]);
  const folded = useMemo(
    () => (view ? foldAround<Box, Line>(view.boxes, view.lines, focus, expanded) : null),
    [view, focus, expanded],
  );
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view || !folded) return <p className="dt-muted dt-small">Loading…</p>;
  return (
    <>
      <h2 className="dt-panel-title">{view.scope.name}</h2>
      <p className="dt-muted dt-small">
        {view.scope.kind === 'folder' && !view.scope.path ? view.scope.component_kind.replace(/_/g, ' ') : view.scope.kind}
        {' · '}
        {view.boxes.filter((b) => b.group === 'inside').length} parts inside
      </p>
      <Drawn
        elk={elk}
        boxes={folded.boxes}
        lines={folded.lines}
        focus={focus}
        label={`Inside ${view.scope.name}`}
        onOpen={(b) => {
          if (b.group !== 'inside' || !b.open) return;
          if (b.kind === 'folder') go({ ...spot, level: 'folder', folder: b.open.path ?? '' });
          else if (b.open.path && !b.open.symbol) bridge.openFile(b.open.path, null);
          else if (b.file_path) bridge.openFile(b.file_path, b.line ?? null);
        }}
      />
      <More more={folded.more} onExpand={(id) => setExpanded((s) => new Set([...s, id]))} />
    </>
  );
}

/** Who writes and who reads the table, column or topic on the cursor's line. */
function DataLevel({ client, elk, repo, snapshot, spot }: Omit<LevelProps, 'go'>) {
  const lensAt = spot.lens!;
  const { value: lens, error } = useLoad<LensView>(
    () => client.lens(repo, snapshot, lensAt.path, lensAt.line),
    [client, repo, snapshot, lensAt.path, lensAt.line],
  );
  const picture = useMemo(() => (lens ? dataPicture(lens, spot.contract) : null), [lens, spot.contract]);
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!lens || !picture) return <p className="dt-muted dt-small">Loading…</p>;
  return (
    <>
      <h2 className="dt-panel-title">{picture.name}</h2>
      <p className="dt-muted dt-small">
        {picture.kind} · used in {picture.boxes.length - 1} component{picture.boxes.length === 2 ? '' : 's'} · yours is marked
      </p>
      <Drawn
        elk={elk}
        boxes={picture.boxes}
        lines={picture.lines}
        focus={picture.contract}
        toward={picture.here}
        label={`Who uses ${picture.name}`}
      />
    </>
  );
}

const WRITE_WORDS = new Set(['writes', 'publishes to', 'defines', 'declares', 'maps to', 'handles']);

/** The contract in the data layer, the components touching it above, arrows the way the data goes. */
export function dataPicture(lens: LensView, contract?: string) {
  const entry = lens.coupling.find((c) => c.contract.id === contract) ?? lens.coupling[0];
  if (!entry) return null;
  const k = entry.contract;
  const kind = (k.kind ?? 'contract').replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase();
  const boxes: (Box & { layer: 'services' | 'data' })[] = [
    { id: k.id, name: k.name ?? k.id, kind, group: 'contract', root: null, manifest: null, files: 0, shared_name: false, layer: 'data' },
  ];
  const lines: (Line & { label: string })[] = [];
  const here = lens.here.component?.id ?? 'here';
  const touch = new Map<string, { name: string; roles: Set<string> }>();
  touch.set(here, { name: shortName(lens.here.component?.name ?? 'this code'), roles: new Set(entry.here) });
  for (const o of entry.others) {
    const id = o.component?.id ?? `${o.file}`;
    const t = touch.get(id) ?? { name: shortName(o.component?.name ?? o.file ?? '?'), roles: new Set<string>() };
    t.roles.add(o.role);
    touch.set(id, t);
  }
  for (const [id, t] of touch) {
    boxes.push({ id, name: t.name, kind: 'component', group: 'drawn', root: null, manifest: null, files: 1, shared_name: false, layer: 'services' });
    const roles = [...t.roles].sort();
    const writes = roles.filter((r) => WRITE_WORDS.has(r));
    const reads = roles.filter((r) => !WRITE_WORDS.has(r));
    if (writes.length)
      lines.push({ id: `w:${id}`, from: id, to: k.id, kind: 'DATA', reads_as: writes.join(', '), label: writes.join(', '), links: 1, evidence_type: 'resolved', evidence_counts: {}, rules: [], contracts: [] });
    if (reads.length)
      lines.push({ id: `r:${id}`, from: k.id, to: id, kind: 'DATA', reads_as: reads.join(', '), label: `${reads.join(', ')}`, links: 1, evidence_type: 'resolved', evidence_counts: {}, rules: [], contracts: [] });
  }
  return { name: k.name ?? k.id, kind, boxes, lines, here, contract: k.id };
}

import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useMemo, useState } from 'react';
import type { HostBridge } from './bridge';
import type { GraphClient } from './client';
import { Drawn } from './Drawn';
import { Focused } from './Focused';
import { shortName } from './names';
import { CodeLevel } from './CodeLevel';
import { contractKindWords, kindWords, type ArchitectureView, type Box, type DrawnBox, type InsideView, type LensView, type Line, type OpenAt } from './view';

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
const KIND_WORDS: Record<string, string> = {
  node_package: 'JavaScript package',
  go_module: 'Go module',
  python_project: 'Python project',
  python_package: 'Python package',
};

const LEVELS: { id: Level; name: string }[] = [
  { id: 'system', name: 'System' },
  { id: 'area', name: 'Area' },
  { id: 'service', name: 'Service' },
  { id: 'folder', name: 'Folder' },
  { id: 'code', name: 'Code' },
];

/** A contract line in a few words: up to two contracts by name, else how many. */
export function contractLineWords(line: Pick<Line, 'contracts'>): string {
  const kinds = [...new Set(line.contracts.map((c) => c.kind))];
  const kind = kinds.length === 1 ? contractKindWords(kinds[0]).replace(/ method$/, '') : '';
  if (line.contracts.length > 2) return `${line.contracts.length} ${kind ? `${kind} ` : ''}contracts`.replace(/HTTP route contracts$/, 'HTTP routes');
  const names = line.contracts.map((c) => (/^(Grpc|JsonRpc)Method$/.test(c.kind) && c.name.includes('/') ? c.name.slice(c.name.lastIndexOf('/') + 1) : c.name));
  return kind && !/^HTTP route$/.test(kind) ? `${names.join(', ')} · ${kind}` : names.join(', ');
}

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

function upWords(level: Level, spot: Spot, names: Map<string, string>): string {
  if (level === 'folder') return spot.folder ? `folder ${spot.folder.split('/').slice(-1)[0]}/` : 'folder';
  if (level === 'service') return spot.drawn && names.get(spot.drawn) ? `inside ${names.get(spot.drawn)}` : 'the service';
  if (level === 'area') return spot.area && names.get(spot.area) ? `the ${names.get(spot.area)} area` : 'the area';
  return 'the whole system';
}

function downWords(level: Level, spot: Spot, names: Map<string, string>): string {
  if (level === 'code') return spot.lens ? `${spot.lens.path.split('/').pop()}:${spot.lens.line}` : 'the code';
  if (level === 'folder') {
    const name = spot.folder?.split('/').slice(-1)[0];
    return !name ? 'the folder' : name.includes('.') ? name : `${name}/`;
  }
  if (level === 'service') return (spot.drawn && names.get(spot.drawn)) || 'the service';
  return (spot.area && names.get(spot.area)) || 'the area';
}

/**
 * Where Open goes from the box in the middle of a System or Area picture:
 * into it, or when it has no code of its own (an image, a store declared
 * only in deploy files) into the busiest box linked to it that has.
 */
function openNear(b: Box, boxes: Box[], lines: { from: string; to: string }[], openOf: (b: Box) => Spot | null): [Spot | null, string] {
  const to = openOf(b);
  if (to) return [to, b.name];
  const count = new Map<string, number>();
  for (const l of lines) {
    const other = l.from === b.id ? l.to : l.to === b.id ? l.from : null;
    if (other) count.set(other, (count.get(other) ?? 0) + 1);
  }
  const near = boxes
    .filter((x) => count.has(x.id) && openOf(x))
    .sort((x, y) => count.get(y.id)! - count.get(x.id)! || x.name.localeCompare(y.name))[0];
  return near ? [openOf(near), near.name] : [null, ''];
}

/** What makes two places the same picture, for the Open move. */
function spotKey(s: Spot): string {
  return [s.level, s.area ?? '', s.component ?? '', s.folder ?? '', s.lens ? `${s.lens.path}:${s.lens.line}` : ''].join('|');
}

/** The names a drawn view gives its boxes and areas, so a move can say where it goes. */
function viewNames(view: ArchitectureView): [string, string][] {
  return [...view.boxes.map((b): [string, string] => [b.id, b.name]), ...view.areas.map((a): [string, string] => [a.id, a.name])];
}

export function Panel({ client, bridge, elk, repo, snapshot, cursor, start }: PanelProps) {
  const [spot, setSpot] = useState<Spot | null>(start ?? null);
  const [back, setBack] = useState<Spot[]>([]);
  const [held, setHeld] = useState(false);
  const [names, setNames] = useState<Map<string, string>>(new Map());
  // The box in the middle of a System or Area picture: where Open goes.
  const [middle, setMiddle] = useState<{ from: Spot; to: Spot | null; name: string } | null>(null);
  const learn = (pairs: [string, string][]) =>
    setNames((now) => (pairs.every(([id, n]) => now.get(id) === n) ? now : new Map([...now, ...pairs])));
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
  const order: Level[] = ['system', 'area', 'service', 'folder', 'code'];
  const at = order.indexOf(shown);
  const upId = order.slice(0, Math.max(at, 0)).reverse().find((l) => can[l]);
  const up = upId && shown !== 'system' ? LEVELS.find((l) => l.id === upId)! : null;
  const inPicture = shown === 'service' || shown === 'folder';
  const scopePath = shown === 'folder' ? spot.folder : undefined;
  // Open goes into the box in the middle of the picture shown, when the
  // picture has one that opens; else one level down.
  const ours = middle && spotKey(middle.from) === spotKey(spot);
  const downSpot: Spot | null =
    ours && (middle.to || shown === 'system' || shown === 'area')
      ? middle.to && !(middle.to.level === 'folder' && middle.to.folder === scopePath && inPicture) ? middle.to : null
      : (() => {
          const id = order.slice(at + 1).find((l) => can[l] && l !== 'folder');
          return id ? { ...spot, level: id, toward: null, reason: undefined } : null;
        })();

  return (
    <div className="dt-panel">
      {cursor !== undefined && (
        <div className="dt-panel-head">
          <span className="dt-panel-name">Lens</span>
          <button
            type="button"
            className={`dt-panel-hold${held ? ' is-held' : ''}`}
            aria-pressed={held}
            onClick={() => setHeld((h) => !h)}
            title={held ? 'The panel stays here while you move around the code' : 'The panel follows the cursor'}
          >
            <span className="dt-panel-dot" /> {held ? 'Held here' : 'Following cursor'}
          </button>
        </div>
      )}
      <div className="dt-panel-top">
        <button type="button" className="dt-panel-back" disabled={!back.length} onClick={() => {
          setSpot(back[back.length - 1]);
          setBack((b) => b.slice(0, -1));
        }} aria-label="Back">←</button>
        <div className="dt-tabs" role="group" aria-label="Level">
          {LEVELS.map((l) => (
            <button
              key={l.id}
              type="button"
              aria-pressed={shown === l.id}
              disabled={!can[l.id]}
              onClick={() => go({ ...spot, level: l.id, toward: null, reason: undefined })}
            >
              {l.name}
            </button>
          ))}
        </div>
      </div>
      {spot.reason && spot.level !== 'code' && <p className="dt-panel-why dt-muted">Opened here because {spot.reason}.</p>}
      {spot.level === 'system' && <SystemLevel {...{ client, elk, repo, snapshot, spot, go, bridge }} onNames={learn} onMiddle={(to, name) => setMiddle({ from: spot, to, name })} />}
      {spot.level === 'area' && <AreaLevel {...{ client, elk, repo, snapshot, spot, go }} onNames={learn} onMiddle={(to, name) => setMiddle({ from: spot, to, name })} />}
      {(spot.level === 'service' || spot.level === 'folder') && (
        <InsideLevel {...{ client, elk, repo, snapshot, spot, go, bridge }} onMiddle={(to, name) => setMiddle({ from: spot, to, name })} />
      )}
      {spot.level === 'data' && <DataLevel {...{ client, elk, repo, snapshot, spot }} />}
      {spot.level === 'code' && spot.lens && (
        <CodeLevel
          client={client}
          repo={repo}
          snapshot={snapshot}
          path={spot.lens.path}
          line={spot.lens.line}
          goTo={(path, line) => go({ ...spot, level: 'code', lens: { path, line }, file: path, folder: dirname(path) })}
        />
      )}
      {(up || downSpot) && (
        <div className="dt-panel-moves">
          {up && (
            <button type="button" className="dt-panel-up" onClick={() => go({ ...spot, level: up.id, toward: null, reason: undefined })}>
              ↑ Up: {upWords(up.id, spot, names)}
            </button>
          )}
          {downSpot && (
            <button type="button" className="dt-panel-up" onClick={() => go(downSpot)}>
              ↓ Open {middle && middle.to === downSpot ? middle.name : downWords(downSpot.level, downSpot, names)}
            </button>
          )}
        </div>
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


function SystemLevel({ client, elk, repo, snapshot, spot, go, bridge, onNames, onMiddle }: LevelProps & { bridge: HostBridge; onNames(pairs: [string, string][]): void; onMiddle(to: Spot | null, name: string): void }) {
  const { value: view, error } = useLoad(() => client.architecture(repo, snapshot), [client, repo, snapshot]);
  useEffect(() => {
    if (view) onNames(viewNames(view));
  }, [view]); // eslint-disable-line react-hooks/exhaustive-deps
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view) return <p className="dt-muted dt-small">Loading…</p>;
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
        <InsideLevel {...{ client, elk, repo, snapshot, go, bridge }} spot={inside} onMiddle={onMiddle} />
      </>
    );
  }
  // A part with no code of its own here (an image or a store declared only
  // in deploy files) has no inside to open.
  const openOf = (b: Box): Spot | null =>
    one
      ? b.open?.component
        ? { ...spot, level: 'service', component: b.open.component, drawn: b.id, area: (b as DrawnBox).area, toward: null, reason: undefined }
        : null
      : { ...spot, level: 'area', area: b.id, toward: null, reason: undefined };
  return (
    <>
      <h2 className="dt-panel-title">{one ? 'Whole system' : 'System'}</h2>
      <p className="dt-muted dt-small">
        {view.summary.areas} area{view.summary.areas === 1 ? '' : 's'} · {view.summary.drawn_boxes} running parts
        {view.summary.built_in ? ` · ${view.summary.built_in} libraries not drawn` : ''}
      </p>
      <Focused
        boxes={view.boxes}
        lines={view.lines}
        here={one ? spot.drawn : spot.area}
        label={`The system in ${view.summary.areas} areas`}
        saveKey={`${repo}|system`}
        onCentre={(b) => {
          const [to, name] = openNear(b, view.boxes, view.lines, openOf);
          onMiddle(to, name);
        }}
        onOpen={(b) => { const to = openOf(b); if (to) go(to); }}
        prefer={(b) => !!openOf(b) && !(b as DrawnBox).outside}
      />
    </>
  );
}

function AreaLevel({ client, repo, snapshot, spot, go, onNames, onMiddle }: LevelProps & { onNames(pairs: [string, string][]): void; onMiddle(to: Spot | null, name: string): void }) {
  const { value: view, error } = useLoad<ArchitectureView>(
    () => client.architecture(repo, snapshot, spot.area ?? undefined),
    [client, repo, snapshot, spot.area],
  );
  useEffect(() => {
    if (view) onNames(viewNames(view));
  }, [view]); // eslint-disable-line react-hooks/exhaustive-deps
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view) return <p className="dt-muted dt-small">Loading…</p>;
  const inner = view.boxes.filter((b) => !b.outside).length;
  const openOf = (b: Box): Spot | null =>
    (b as DrawnBox).outside
      ? { ...spot, level: 'area', area: (b as DrawnBox).area, drawn: b.id, toward: null, reason: undefined }
      : b.open?.component
        ? { ...spot, level: 'service', component: b.open.component, drawn: b.id, toward: null, reason: undefined }
        : null;
  return (
    <>
      <h2 className="dt-panel-title">{view.area?.name ?? 'Area'}</h2>
      <p className="dt-muted dt-small">
        {inner} running part{inner === 1 ? '' : 's'} here · {view.boxes.length - inner} outside it that they talk to
      </p>
      <Focused
        boxes={view.boxes}
        lines={view.lines}
        here={spot.drawn}
        toward={spot.toward}
        saveKey={`${repo}|area|${view.area?.id ?? ''}`}
        frame={view.area?.name}
        label={`The area ${view.area?.name ?? ''}`}
        onCentre={(b) => {
          const [to, name] = openNear(b, view.boxes, view.lines, openOf);
          onMiddle(to, name);
        }}
        onOpen={(b) => { const to = openOf(b); if (to) go(to); }}
        prefer={(b) => !!openOf(b) && !(b as DrawnBox).outside}
      />
    </>
  );
}

function InsideLevel({ client, repo, snapshot, spot, go, bridge, onMiddle }: LevelProps & { bridge: HostBridge; onMiddle?(to: Spot | null, name: string): void }) {
  const at =
    spot.level === 'folder' ? { component: spot.component ?? '', path: spot.folder ?? '' } : { component: spot.component ?? '' };
  const { value: view, error } = useLoad<InsideView>(
    () => client.inside(repo, snapshot, at),
    [client, repo, snapshot, at.component, at.path],
  );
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
  // The box in the middle of the picture (the cursor's, else the one the
  // picture centres on): Open goes one step into it, a folder or a file.
  const [centre, setCentre] = useState<string | null>(null);
  const focusBox = view?.boxes.find((b) => b.id === (focus ?? centre));
  const into: { to: Spot; name: string } | null = !focusBox || focusBox.group !== 'inside' || !focusBox.open
    ? null
    : focusBox.open.path && !focusBox.open.symbol && focusBox.open.path !== (spot.level === 'folder' ? spot.folder : undefined)
      ? {
          to: { ...spot, level: 'folder', folder: focusBox.open.path, toward: null, reason: undefined },
          name: focusBox.kind === 'folder' ? `${focusBox.name.replace(/\/$/, '')}/` : focusBox.name,
        }
      : (focusBox.file_path ?? focusBox.open.path)
        ? (() => {
            const path = (focusBox.file_path ?? focusBox.open.path)!;
            const line = focusBox.line ?? 1;
            return { to: { ...spot, level: 'code', lens: { path, line }, file: path, toward: null, reason: undefined }, name: focusBox.line ? focusBox.name : path.split('/').pop()! };
          })()
        : null;
  const intoKey = into ? spotKey(into.to) : '';
  useEffect(() => {
    onMiddle?.(into?.to ?? null, into?.name ?? '');
  }, [intoKey]); // eslint-disable-line react-hooks/exhaustive-deps
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view) return <p className="dt-muted dt-small">Loading…</p>;
  const whole = view.scope.kind === 'folder' && (!view.scope.path || view.scope.name === view.scope.component_name);
  const inside = view.boxes.filter((b) => b.group === 'inside');
  const folders = inside.filter((b) => b.kind === 'folder').length;
  const files = inside.reduce((n, b) => n + (b.kind === 'folder' ? b.files : 1), 0);
  // What it serves or calls through contracts sits outside it: dashed, named by what it is.
  const shown = view.boxes.map((b) =>
    b.group === 'contract' && b.contracts !== undefined
      ? { ...b, name: `${b.contracts} ${contractKindWords(b.kind)}${b.contracts === 1 ? '' : 's'}`, outside: true, role: 'not linked to another part' }
      : b.group === 'outside' && b.open?.component && !b.open.path
        ? { ...b, name: shortName(b.name), outside: true, role: KIND_WORDS[b.kind] ?? kindWords(b.kind) }
        : b,
  );
  // A picture of how the code runs: boxes holding only tests are counted, not drawn.
  const testIds = new Set(view.boxes.filter((b) => b.test).map((b) => b.id));
  const worded = view.lines
    .filter((l) => !testIds.has(l.from) && !testIds.has(l.to))
    .map((l) => (l.kind === 'CONTRACT' && l.contracts.length ? { ...l, label: contractLineWords(l) } : l));
  const drawnBoxes = shown.filter((b) => !testIds.has(b.id));
  return (
    <>
      <h2 className="dt-panel-title">
        {whole ? shortName(view.scope.name) : `${view.scope.path?.split('/').pop() ?? view.scope.name}${view.scope.kind === 'file' ? '' : '/'}`}
      </h2>
      <p className="dt-muted dt-small">
        {whole ? KIND_WORDS[view.scope.component_kind] ?? view.scope.component_kind.replace(/_/g, ' ') : `${view.scope.kind === 'file' ? 'file' : 'folder'} in ${shortName(view.scope.component_name)}`}
        {' · '}
        {folders} folder{folders === 1 ? '' : 's'} · {files} file{files === 1 ? '' : 's'}
      </p>
      <Focused
        boxes={drawnBoxes}
        lines={worded}
        here={focus}
        label={`Inside ${view.scope.name}`}
        saveKey={`${repo}|inside|${view.scope.component}|${view.scope.path ?? ''}`}
        onCentre={(b) => setCentre(b.id)}
        prefer={(b) => b.group === 'inside' && !!b.open}
        onOpen={(b) => {
          if (b.group === 'outside' && b.open?.component && !b.open.path) {
            go({ ...spot, level: 'service', component: b.open.component, drawn: b.open.component, folder: undefined, file: undefined });
            return;
          }
          if (b.group !== 'inside' || !b.open) return;
          if (b.kind === 'folder') go({ ...spot, level: 'folder', folder: b.open.path ?? '' });
          else if (b.open.path && !b.open.symbol) bridge.openFile(b.open.path, null);
          else if (b.file_path) bridge.openFile(b.file_path, b.line ?? null);
        }}
      />
      {testIds.size > 0 && (
        <p className="dt-muted dt-small">
          {testIds.size} {testIds.size === 1 ? 'box' : 'boxes'} of tests not drawn
        </p>
      )}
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

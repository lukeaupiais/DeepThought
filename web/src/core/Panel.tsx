import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { HostBridge } from './bridge';
import type { GraphClient } from './client';
import { Drawn } from './Drawn';
import { headline, splitNotes, Focused, Skeleton } from './Focused';
import { choiceLabel, groupingLine, insideWords, loadGroupBy, offered, saveGroupBy } from './grouping';
import { MARKS } from './marks';
import { GraphPlanCheck, PlanCheck, useLiveSnapshot } from './Live';
import { shortName, plainName } from './names';
import { CodeLevel } from './CodeLevel';
import type { Jump } from './Search';
import { Flows } from './Flows';
import { JourneyOf } from './Journey';
import type { OverlayEntry } from './view';
import { contractKindWords, kindWords, type ArchitectureView, type Box, type DrawnBox, type InsideView, type LensView, type Line, type OpenAt, type PlanFile, type PlanView, type FieldView } from './view';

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

export type Level = 'system' | 'area' | 'service' | 'folder' | 'code' | 'data' | 'field';
const KIND_WORDS: Record<string, string> = {
  node_package: 'Node package',
  go_module: 'Go module',
  python_project: 'Python project',
  python_package: 'Python package',
};

/** A contract line in a few words: up to two contracts by name, else how many. */
export function contractLineWords(line: Pick<Line, 'contracts'>): string {
  const kinds = [...new Set(line.contracts.map((c) => c.kind))];
  const kind = kinds.length === 1 ? contractKindWords(kinds[0]).replace(/ method$/, '') : '';
  if (line.contracts.length > 2) {
    // Two kinds are counted each (a table and its columns); more are only counted.
    if (kinds.length === 2) {
      return kinds
        .map((k) => [k, line.contracts.filter((c) => c.kind === k).length] as const)
        .map(([k, n]) => `${n} ${contractKindWords(k)}${n === 1 ? '' : 's'}`)
        .join(', ');
    }
    return `${line.contracts.length} ${kinds.length === 1 ? `${contractKindWords(kinds[0])}s` : 'contracts'}`;
  }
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
  /** The field or column whose path is drawn. */
  field?: string;
  reason?: string;
}

export interface PanelProps {
  client: GraphClient;
  bridge: HostBridge;
  elk: ELK;
  repo: string;
  snapshot: string;
  /** A place to move to, picked outside the panel (the search box); a new `at` moves again. */
  jump?: (Jump & { at: number }) | null;
  /** Told the code in view whenever the panel shows a line of code. */
  onCode?(at: { path: string; line: number }): void;
  /** Where the editor's cursor is, if the host follows one. */
  cursor?: { path: string; line: number } | null;
  /** A place to start from instead of the cursor. */
  start?: Spot;
  /** A wide screen: a large picture, with where it sits and what it does beside it. */
  wide?: boolean;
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

function downWords(level: Level, spot: Spot, names: Map<string, string>): string {
  if (level === 'code') return spot.lens ? `${spot.lens.path.split('/').pop()}:${spot.lens.line}` : 'the code';
  if (level === 'folder') {
    const name = spot.folder?.split('/').slice(-1)[0];
    return !name ? 'the folder' : name.includes('.') ? name : `${name}/`;
  }
  if (level === 'service') return (spot.drawn && names.get(spot.drawn)) || 'the service';
  return (spot.area && names.get(spot.area)) || 'the area';
}

/** A repository by the name people call it: the last part of its address. */
export function repoName(url: string): string {
  return url.replace(/\/+$/, '').split('/').pop() || url;
}

/** One step of the path trail: the level, and its words. */
function crumbWords(level: Level, spot: Spot, names: Map<string, string>): string {
  if (level === 'system') return 'System';
  if (level === 'area') return spot.area && names.get(spot.area) ? `${names.get(spot.area)} area` : 'Area';
  if (level === 'service') return (spot.drawn && names.get(spot.drawn)) || (spot.component && names.get(spot.component)) || componentWords(spot.component);
  if (level === 'folder') {
    const name = spot.folder?.split('/').slice(-1)[0] ?? '';
    return name.includes('.') ? name : `${name}/`;
  }
  if (level === 'data') return (spot.contract && names.get(spot.contract)) || 'who uses it';
  if (level === 'field') return (spot.field && names.get(spot.field)) || 'where it travels';
  return (spot.lens && names.get(codeKey(spot.lens))) || (spot.lens ? `${spot.lens.path.split('/').pop()}:${spot.lens.line}` : 'Code');
}

/** A component by its id when no picture has named it yet: the folder its manifest sits in. */
export function componentWords(id: string | null | undefined): string {
  if (!id) return 'Service';
  const parts = id.split('::');
  const manifest = parts.length >= 3 ? parts[1] : id;
  const folder = manifest.includes('/') ? manifest.slice(0, manifest.lastIndexOf('/')) : '';
  return shortName(folder || manifest || id);
}

function codeKey(at: { path: string; line: number }): string {
  return `code:${at.path}:${at.line}`;
}

/** What one box of a picture serves, calls and uses, from the lines touching it. */
export interface Details {
  name: string;
  serves: { words: string; other: string }[];
  calls: { words: string; other: string }[];
  data: { words: string; other: string }[];
}

/** What the system picture leaves out: libraries, and parts that are test or example code. */
/** A picker entry stays short; the picture below says the plan in full. */
function clip(text: string, n: number): string {
  return text.length <= n ? text : `${text.slice(0, n - 1).replace(/\s+\S*$/, '')}…`;
}

export function notDrawn(libraries: number, tests: number): string | undefined {
  const parts = [
    libraries ? `${libraries} ${libraries === 1 ? 'library' : 'libraries'}` : '',
    tests ? `${tests} test or example ${tests === 1 ? 'part' : 'parts'}` : '',
  ].filter(Boolean);
  return parts.length ? `${parts.join(' and ')} not drawn` : undefined;
}

export function centreDetails(b: Box, boxes: (Box & { layer?: string })[], lines: (Line & { label?: string })[]): Details {
  const byId = new Map(boxes.map((x) => [x.id, x]));
  const out: Details = { name: b.name, serves: [], calls: [], data: [] };
  for (const l of lines) {
    const words = l.label ?? l.reads_as ?? '';
    if (l.to === b.id && byId.has(l.from)) {
      const other = byId.get(l.from)!;
      (other.layer === 'data' ? out.data : out.serves).push({ words, other: other.name });
    } else if (l.from === b.id && byId.has(l.to)) {
      const other = byId.get(l.to)!;
      // A box standing for every contract of one kind is named by what it holds.
      const name = other.group === 'contract' && other.contracts !== undefined ? `${other.contracts} ${contractKindWords(other.kind)}${other.contracts === 1 ? '' : 's'}` : other.name;
      (other.layer === 'data' || other.group === 'contract' ? out.data : out.calls).push({ words, other: name });
    }
  }
  return out;
}

/** Ask now for the picture Open would show, so it is there when tapped. */
function prefetch(client: GraphClient, repo: string, snapshot: string, s: Spot, groupBy?: string) {
  const quiet = (p: Promise<unknown>) => void p.catch(() => undefined);
  if (s.level === 'system') quiet(client.architecture(repo, snapshot, undefined, undefined, groupBy));
  else if (s.level === 'area') quiet(client.architecture(repo, snapshot, s.area ?? undefined, undefined, groupBy));
  else if (s.level === 'service') quiet(client.inside(repo, snapshot, { component: s.component ?? '' }));
  else if (s.level === 'folder') quiet(client.inside(repo, snapshot, { component: s.component ?? '', path: s.folder ?? '' }));
  else if (s.level === 'code' && s.lens) {
    quiet(client.lens(repo, snapshot, s.lens.path, s.lens.line));
    quiet(client.requestPath(repo, snapshot, s.lens.path, s.lens.line));
  }
}

/** What each mark before a name means: shown once under the first picture, then behind "?". */
function Key() {
  return (
    <div className="dt-key" role="note">
      {MARKS.map((m) => (
        <span key={m.icon}>
          <b>{m.icon}</b> {m.means}
        </span>
      ))}
      <span>
        <b className="dt-key-dash">- - ↗</b> outside, tap to go
      </span>
    </div>
  );
}

/** A suggested area named after several of its parts reads, on a small tile, as its first part. */
function tileName(name: string): string {
  const first = name.split(', ')[0];
  return first === name ? name : `${first} +`;
}

/** The areas of the whole system, the one in view filled: where this picture sits. */
function Overview({ client, repo, snapshot, spot, go, groupBy }: { client: GraphClient; repo: string; snapshot: string; spot: Spot; go(next: Spot, name?: string): void; groupBy?: string }) {
  const { value: view } = useLoad(() => client.architecture(repo, snapshot, undefined, undefined, groupBy), [client, repo, snapshot, groupBy]);
  if (!view) return null;
  const areas = view.level === 'system';
  const current = areas ? spot.area : spot.drawn;
  return (
    <section className="dt-side-sec">
      <h3>Where this is in the system</h3>
      <div className="dt-overview">
        {view.boxes.map((b) => (
          <button
            key={b.id}
            type="button"
            className={b.id === current ? 'is-here' : undefined}
            title={b.name}
            onClick={() =>
              areas
                ? go({ ...spot, level: 'area', area: b.id, drawn: null, toward: null, reason: undefined }, `${b.name} area`)
                : b.open?.component && go({ ...spot, level: 'service', component: b.open.component, drawn: b.id, area: b.area, toward: null, reason: undefined }, b.name)
            }
          >
            {tileName(b.name)}
          </button>
        ))}
      </div>
    </section>
  );
}

function DetailsList({ details }: { details: Details }) {
  const part = (title: string, rows: { words: string; other: string }[], arrow: string) =>
    rows.length > 0 && (
      <section className="dt-side-sec">
        <h3>
          {details.name} {title}
        </h3>
        <ul className="dt-side-list">
          {rows.slice(0, 8).map((r, i) => (
            <li key={i}>
              {r.words ? `${r.words} ` : ''}
              <span className="dt-muted">
                {arrow} {r.other}
              </span>
            </li>
          ))}
          {rows.length > 8 && <li className="dt-muted">+{rows.length - 8} more</li>}
        </ul>
      </section>
    );
  return (
    <>
      {part('serves', details.serves, '←')}
      {part('calls', details.calls, '→')}
      {part('reads and writes', details.data, '→')}
    </>
  );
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

type Middle = { from: Spot; to: Spot | null; name: string; detail?: string; details?: Details };
type OnMiddle = (to: Spot | null, name: string, extra?: { detail?: string; details?: Details }) => void;

export function Panel({ client, bridge, elk, repo, snapshot, cursor, start, wide, onCode, jump }: PanelProps) {
  const [spot, setSpot] = useState<Spot | null>(start ?? null);
  const jumpTo = useRef<((to: Jump) => void) | null>(null);
  // The grouping the areas come from, as the person picked it for this repository.
  const [groupBy, setGroupBy] = useState<string | undefined>(() => loadGroupBy(repo));
  const onGroupBy = (by: string | undefined) => {
    saveGroupBy(repo, by);
    setGroupBy(by);
    // Areas of another grouping have other names: show the system again.
    setSpot((now) => (now ? { ...now, level: 'system', area: null, toward: null, reason: undefined } : now));
  };
  const [back, setBack] = useState<{ spot: Spot; name: string }[]>([]);
  const [held, setHeld] = useState(false);
  const [names, setNames] = useState<Map<string, string>>(new Map());
  // The box in the middle of the picture: where Open goes.
  const [middle, setMiddle] = useState<Middle | null>(null);
  // The name of what is being opened, drawn in the middle while it loads.
  const [opening, setOpening] = useState<string | null>(null);
  const [keyOpen, setKeyOpen] = useState(() => {
    try {
      return !localStorage.getItem('dt-key-seen');
    } catch {
      return false;
    }
  });
  const keyAuto = useRef(keyOpen);
  const trailRef = useRef<HTMLElement>(null);
  const mainRef = useRef<HTMLDivElement>(null);
  const [pictureWidth, setPictureWidth] = useState<number | undefined>(undefined);
  const learn = (pairs: [string, string][]) =>
    setNames((now) => (pairs.every(([id, n]) => now.get(id) === n) ? now : new Map([...now, ...pairs])));
  const [error, setError] = useState<string | null>(null);
  // Plans kept in the graph (and plan files) for this repository; one may be drawn.
  const [plans, setPlans] = useState<PlanFile[]>([]);
  const [plan, setPlan] = useState<string | undefined>(() => {
    try {
      return new URLSearchParams(window.location.search).get('plan') ?? undefined;
    } catch {
      return undefined;
    }
  });
  const [planView, setPlanView] = useState<PlanView | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    client
      .plans(repo)
      .then((p) => live && setPlans(p))
      .catch(() => live && setPlans([]));
    return () => {
      live = false;
    };
  }, [client, repo]);
  useEffect(() => {
    let live = true;
    setPlanView(null);
    setPlanError(null);
    if (plan)
      client
        .plan(repo, snapshot, plan)
        .then((v) => live && setPlanView(v))
        .catch((e: Error) => live && setPlanError(e.message));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, plan]);

  useEffect(() => {
    if (!keyOpen) return;
    try {
      localStorage.setItem('dt-key-seen', '1');
    } catch {
      /* the key shows again next time */
    }
  }, [keyOpen]);

  // On a wide screen the picture spreads to the room it has, at the same text size.
  useEffect(() => {
    if (!wide || !mainRef.current || typeof ResizeObserver === 'undefined') {
      setPictureWidth(undefined);
      return;
    }
    const el = mainRef.current;
    const on = () => setPictureWidth(Math.max(440, Math.min(1000, Math.floor(el.clientWidth))));
    on();
    const watch = new ResizeObserver(on);
    watch.observe(el);
    return () => watch.disconnect();
  }, [wide]);

  // Tell the host the code in view, so code beside the panel can show it.
  const lensPath = spot?.level === 'code' ? spot.lens?.path : undefined;
  const lensLine = spot?.level === 'code' ? spot.lens?.line : undefined;
  useEffect(() => {
    if (lensPath && lensLine) onCode?.({ path: lensPath, line: lensLine });
  }, [lensPath, lensLine]); // eslint-disable-line react-hooks/exhaustive-deps

  // Follow the cursor unless held.
  useEffect(() => {
    if (!cursor || held) return;
    let live = true;
    client
      .openAt(repo, snapshot, cursor.path, cursor.line, groupBy)
      .then((open) => {
        if (!live) return;
        setError(null);
        setOpening(null);
        setSpot((now) => spotFor(open, cursor, now));
      })
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, cursor?.path, cursor?.line, held, groupBy]); // eslint-disable-line react-hooks/exhaustive-deps

  const can: Record<Level, boolean> = {
    system: true,
    area: !!spot?.area,
    service: !!spot?.component,
    folder: !!spot?.component && spot?.folder !== undefined,
    code: !!spot?.lens,
    data: !!spot?.contract,
    field: !!spot?.field,
  };
  // With one area, the system is that area: one picture, one step.
  const whole = spot?.area === 'area:.';
  if (whole) can.area = false;
  const shown: Level = !spot ? 'system' : spot.level === 'data' || spot.level === 'field' ? 'code' : whole && spot.level === 'area' ? 'system' : spot.level;
  const order: Level[] = ['system', 'area', 'service', 'folder', 'code'];
  const at = order.indexOf(shown);
  const inPicture = shown === 'service' || shown === 'folder';
  const scopePath = shown === 'folder' ? spot?.folder : undefined;
  // Open goes into the box in the middle of the picture shown, when the
  // picture has one that opens; else one level down.
  const ours = !!spot && !!middle && spotKey(middle.from) === spotKey(spot);
  const downSpot: Spot | null = !spot
    ? null
    : ours && (middle!.to || shown === 'system' || shown === 'area')
      ? middle!.to && !(middle!.to.level === 'folder' && middle!.to.folder === scopePath && inPicture) ? middle!.to : null
      : (() => {
          const id = order.slice(at + 1).find((l) => can[l] && l !== 'folder');
          return id ? { ...spot, level: id, toward: null, reason: undefined } : null;
        })();
  const downKey = downSpot ? spotKey(downSpot) : '';
  // Only a box the picture centres on is fetched ahead: the level-down
  // fallback shown before the picture loads may name no declaration.
  useEffect(() => {
    if (downSpot && ours && middle!.to === downSpot) prefetch(client, repo, snapshot, downSpot, groupBy);
  }, [downKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // The trail: every level above the one shown that this place has, then the one shown.
  const crumbs: { label: string; to: Spot | null }[] = [];
  if (spot) {
    for (const l of order.slice(0, at + 1)) {
      if (l !== shown && !can[l]) continue;
      if (l === 'folder' && l !== shown && !spot.folder) continue;
      crumbs.push({ label: crumbWords(l, spot, names), to: l === shown && spot.level !== 'data' ? null : { ...spot, level: l, toward: null, reason: undefined } });
    }
    if (spot.level === 'data' || spot.level === 'field') crumbs.push({ label: crumbWords(spot.level, spot, names), to: null });
  }
  const trailKey = crumbs.map((c) => c.label).join('>');
  useEffect(() => {
    const el = trailRef.current;
    if (el) el.scrollLeft = el.scrollWidth;
  }, [trailKey]);

  // Move where the search box sent us (jumpTo is set below, once the spot is known).
  useEffect(() => {
    if (jump) jumpTo.current?.(jump);
  }, [jump?.at]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error && !spot) return <div className="dt-panel"><p className="dt-error dt-small">{error}</p></div>;
  if (!spot) return <div className="dt-panel"><p className="dt-muted dt-small">Put the cursor in a file of the indexed repository.</p></div>;

  const here = crumbs[crumbs.length - 1]?.label ?? '';
  const go = (next: Spot, name?: string) => {
    // The key shown by itself under the first picture folds into "?" on the first move.
    if (keyAuto.current) {
      keyAuto.current = false;
      setKeyOpen(false);
    }
    setBack((b) => [...b.slice(-20), { spot, name: here }]);
    setOpening(name ?? null);
    setSpot(next);
  };
  const loadingName = opening ?? here;
  const onMiddle: OnMiddle = (to, name, extra = {}) => setMiddle({ from: spot, to, name, ...extra });
  const openName = downSpot
    ? ours && middle!.to === downSpot
      ? downSpot.level === 'area' && shown === 'system'
        ? `the ${middle!.name} area`
        : middle!.name
      : downWords(downSpot.level, downSpot, names)
    : '';
  const openTo = downSpot && (() => go(downSpot, ours && middle!.to === downSpot ? middle!.name : openName));
  const openPlace = (p: { file?: string | null; line?: number | null; name?: string | null }) => {
    if (!p.file || !p.line) return;
    const at = { path: p.file, line: p.line };
    const there = { ...spot, level: 'code' as const, lens: at, file: at.path, folder: dirname(at.path) };
    client
      .openAt(repo, snapshot, at.path, at.line)
      .then((o) => {
        const s = spotFor(o, at, spot);
        go(s ? { ...s, level: 'code', lens: at, reason: undefined } : there, p.name ?? undefined);
      })
      .catch(() => go(there, p.name ?? undefined));
  };
  jumpTo.current = (to: Jump) => {
    if (to.to === 'code') openPlace({ file: to.path, line: to.line, name: to.name });
    else if (to.to === 'service')
      go({ ...spot, level: 'service', component: to.component, drawn: to.component, area: undefined, toward: null, folder: undefined, file: undefined, lens: null, contract: undefined, field: undefined, reason: undefined }, to.name);
    else go({ ...spot, level: 'data', contract: to.contract, lens: { path: to.path, line: to.line }, file: to.path, folder: dirname(to.path) }, to.name);
  };
  const level = (
    <>
      {spot.reason && spot.level !== 'code' && <p className="dt-panel-why dt-muted">Opened here because {spot.reason}.</p>}
      {spot.level === 'system' && <SystemLevel {...{ client, elk, repo, snapshot, spot, go, bridge, opening: loadingName, width: pictureWidth, plan, groupBy, onGroupBy, openPlace }} onNames={learn} onMiddle={onMiddle} />}
      {spot.level === 'area' && <AreaLevel {...{ client, elk, repo, snapshot, spot, go, opening: loadingName, width: pictureWidth, plan, groupBy, openPlace }} onNames={learn} onMiddle={onMiddle} />}
      {(spot.level === 'service' || spot.level === 'folder') && (
        <InsideLevel {...{ client, elk, repo, snapshot, spot, go, bridge, opening: loadingName, width: pictureWidth, plan, openPlace }} onMiddle={onMiddle} />
      )}
      {spot.level === 'service' && spot.component && (
        <Flows client={client} repo={repo} snapshot={snapshot} component={spot.component} plan={plan} goTo={(path, line, name) => go({ ...spot, level: 'code', lens: { path, line }, file: path, folder: dirname(path) }, name)} />
      )}
      {spot.level === 'data' && <DataLevel {...{ client, elk, repo, snapshot, spot, opening: loadingName, width: pictureWidth, openPlace }} />}
      {spot.level === 'field' && <FieldLevel {...{ client, elk, repo, snapshot, spot, opening: loadingName, width: pictureWidth, plan, openPlace }} />}
      {spot.level === 'code' && spot.lens && (
        <CodeLevel
          client={client}
          repo={repo}
          snapshot={snapshot}
          path={spot.lens.path}
          line={spot.lens.line}
          opening={loadingName}
          width={pictureWidth}
          places={plan && planView ? planView.places : undefined}
          overlay={plan && planView ? ((planView.report as unknown as { overlay?: OverlayEntry[] }).overlay ?? []) : undefined}
          onName={(name) => learn([[codeKey(spot.lens!), name]])}
          goTo={(path, line, name) => go({ ...spot, level: 'code', lens: { path, line }, file: path, folder: dirname(path) }, name)}
          onField={(id, name) => {
            learn([[id, name]]);
            go({ ...spot, level: 'field', field: id }, name);
          }}
          onContract={(id, name) => {
            learn([[id, name]]);
            go({ ...spot, level: 'data', contract: id }, name);
          }}
        />
      )}
      {keyOpen && !plan && spot.level !== 'code' && <Key />}
    </>
  );
  return (
    <div className={`dt-panel${wide ? ' is-wide' : ''}`}>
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
      <nav className="dt-trail" aria-label="Where you are">
        <button type="button" className="dt-trail-back" disabled={!back.length} aria-label="Back" onClick={() => {
          const last = back[back.length - 1];
          setBack((b) => b.slice(0, -1));
          setOpening(last.name);
          setSpot(last.spot);
        }}>
          ←
        </button>
        <span className="dt-trail-path" ref={trailRef}>
          {crumbs.map((c, i) => (
            <span key={i} className="dt-crumb">
              {i > 0 && <span className="dt-crumb-sep" aria-hidden="true">›</span>}
              {c.to ? (
                <button type="button" onClick={() => go(c.to!, c.label)}>
                  {c.label}
                </button>
              ) : (
                <b aria-current="location">{c.label}</b>
              )}
            </span>
          ))}
        </span>
        <button type="button" className="dt-trail-key" aria-pressed={keyOpen} aria-label="What the marks mean" onClick={() => {
          keyAuto.current = false;
          setKeyOpen((k) => !k);
        }}>
          ?
        </button>
      </nav>
      {keyOpen && spot.level === 'code' && <Key />}
      {plans.length > 0 && (
        <label className="dt-planpick">
          <span>Plan</span>
          <select value={plan ?? ''} onChange={(e) => { setPlan(e.target.value || undefined); if (e.target.value && spot.level !== 'system') go({ ...spot, level: 'system', toward: null, reason: undefined }); }}>
            <option value="">None drawn</option>
            {plans.map((p) => (
              <option key={p.name} value={p.name} disabled={p.error !== null}>
                {p.title ? clip(headline(p.title), 48) : p.name}
                {p.source === 'graph' ? '' : p.edits ? ` (${p.edits} edits)` : ''}
              </option>
            ))}
          </select>
        </label>
      )}
      {plan && planError && <p className="dt-error dt-small">{planError}</p>}
      {plan && planView?.review && <PlanCheck view={planView} />}
      {plan && planView?.conformance && <GraphPlanCheck check={planView.conformance} />}
      {wide ? (
        <div className="dt-wide">
          <div className="dt-wide-main" ref={mainRef}>
            {level}
          </div>
          <aside className="dt-wide-side">
            {!plan && <Overview {...{ client, repo, snapshot, spot, go, groupBy }} />}
            {!plan && ours && middle!.details && <DetailsList details={middle!.details} />}
            {openTo && (
              <button type="button" className="dt-cta" onClick={openTo}>
                ↓ Open {openName}
              </button>
            )}
          </aside>
        </div>
      ) : (
        <>
          {level}
          {openTo && (
            <button type="button" className="dt-openbar" onClick={openTo}>
              Open {openName} ↓{ours && middle!.to === downSpot && middle!.detail ? <small> · {middle!.detail}</small> : null}
            </button>
          )}
        </>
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
  go(next: Spot, name?: string): void;
  /** The name of what is being opened, drawn in the middle while it loads. */
  opening: string;
  /** The picture's width on a wide screen. */
  width?: number;
  /** A plan drawn on the picture: its places counted on each box. */
  plan?: string;
  /** Open the code a plan note is about. */
  openPlace?(place: { file?: string | null; line?: number | null; name?: string | null }): void;
  /** The grouping the areas come from; the server's default when unset. */
  groupBy?: string;
}

/** The next picture's outline while its answer comes: no blank page between pictures. */
function Loading({ name, width }: { name: string; width?: number }) {
  return (
    <>
      <h2 className="dt-panel-title">{name}</h2>
      <p className="dt-muted dt-small">reading…</p>
      <Skeleton name={name} width={width} />
    </>
  );
}

function useLoad<T>(load: () => Promise<T>, deps: unknown[]): { value: T | null; error: string | null } {
  const [value, setValue] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  // A re-index after a save (the live snapshot changed) refreshes the
  // picture in place: the last one stays until the new one is read.
  const snapshot = useLiveSnapshot();
  const loadedFor = useRef(snapshot);
  useEffect(() => {
    let live = true;
    const refresh = loadedFor.current !== snapshot;
    loadedFor.current = snapshot;
    if (!refresh) {
      setValue(null);
      setError(null);
    }
    load()
      .then((v) => live && setValue(v))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, deps); // eslint-disable-line react-hooks/exhaustive-deps
  return { value, error };
}


/**
 * Where the areas come from, and the other groupings to pick from: owners,
 * namespaces or profiles the repository declares, its folders, or the
 * runtime links (a suggestion). Each says how many lines stay inside an
 * area, so a grouping the code does not follow shows as such.
 */
function GroupChooser({ view, onPick }: { view: ArchitectureView; onPick(by: string | undefined): void }) {
  const choices = offered(view);
  const line = groupingLine(view);
  if (choices.length < 2 && !line) return null;
  return (
    <div className="dt-grouping dt-small">
      {line && <span className="dt-muted">{line} </span>}
      {choices.length > 1 && (
        <label>
          Group by{' '}
          <select
            value={view.grouping?.by ?? ''}
            onChange={(e) => onPick(e.target.value || undefined)}
            aria-label="Group the areas by"
          >
            {!view.grouping?.by && <option value="">One picture</option>}
            {choices.map((c) => (
              <option key={c.by} value={c.by} title={[c.words, insideWords(c)].filter(Boolean).join('; ')}>
                {choiceLabel(c)}
              </option>
            ))}
          </select>
        </label>
      )}
    </div>
  );
}

/**
 * A drawn view's boxes under the names a picture shows, kept the same while
 * the view is: the picture forgets a tapped box whenever it is given new
 * boxes, so boxes made afresh on each render would undo every tap.
 */
function usePlainBoxes(view: ArchitectureView | null | undefined, repo: string): Box[] {
  return useMemo(() => (view ? view.boxes.map((b) => ({ ...b, name: plainName(b.name, repoName(repo)) })) : []), [view, repo]);
}

function SystemLevel({ openPlace, client, elk, repo, snapshot, spot, go, bridge, onNames, onMiddle, opening, width, plan, groupBy, onGroupBy }: LevelProps & { bridge: HostBridge; onNames(pairs: [string, string][]): void; onMiddle: OnMiddle; onGroupBy(by: string | undefined): void }) {
  const { value: view, error } = useLoad(() => client.architecture(repo, snapshot, undefined, plan, groupBy), [client, repo, snapshot, plan, groupBy]);
  useEffect(() => {
    if (view) onNames(viewNames(view));
  }, [view]); // eslint-disable-line react-hooks/exhaustive-deps
  const boxes = usePlainBoxes(view, repo);
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view) return <Loading name={opening} width={width} />;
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
        <InsideLevel {...{ client, elk, repo, snapshot, go, bridge, opening: only.name, width, plan }} spot={inside} onMiddle={onMiddle} />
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
      <h2 className="dt-panel-title">{repoName(repo)}</h2>
      {!plan && (
        <>
          <p className="dt-muted dt-small">
            {one ? '' : `${view.summary.areas} area${view.summary.areas === 1 ? '' : 's'} · `}
            {view.summary.drawn_boxes} running part{view.summary.drawn_boxes === 1 ? '' : 's'}
          </p>
          <GroupChooser view={view} onPick={onGroupBy} />
        </>
      )}
      <Focused
        boxes={boxes}
        lines={view.lines}
        here={one ? spot.drawn : spot.area}
        width={width}
        label={`The system in ${view.summary.areas} areas`}
        marks={view.marks}
        planned={view.planned_lines}
        planTitle={view.plan?.title}
        {...splitNotes(view.plan_notes)}
        newBoxes={view.planned_boxes}
        decisions={view.decisions}
        onNote={openPlace}
        saveKey={`${repo}|system`}
        note={notDrawn(view.summary.built_in, view.summary.test_parts ?? 0)}
        onCentre={(b) => {
          const [to, name] = openNear(b, view.boxes, view.lines, openOf);
          onMiddle(to, name, { details: centreDetails(b, view.boxes, view.lines) });
        }}
        onOpen={(b) => { const to = openOf(b); if (to) go(to, one ? b.name : `${b.name} area`); }}
        prefer={(b) => !!openOf(b) && !(b as DrawnBox).outside}
      />
    </>
  );
}

function AreaLevel({ openPlace, client, repo, snapshot, spot, go, onNames, onMiddle, opening, width, plan, groupBy }: LevelProps & { onNames(pairs: [string, string][]): void; onMiddle: OnMiddle }) {
  const { value: view, error } = useLoad<ArchitectureView>(
    () => client.architecture(repo, snapshot, spot.area ?? undefined, plan, groupBy),
    [client, repo, snapshot, spot.area, plan, groupBy],
  );
  useEffect(() => {
    if (view) onNames(viewNames(view));
  }, [view]); // eslint-disable-line react-hooks/exhaustive-deps
  const boxes = usePlainBoxes(view, repo);
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view) return <Loading name={opening} width={width} />;
  const inner = view.boxes.filter((b) => !b.outside).length;
  const openOf = (b: Box): Spot | null =>
    (b as DrawnBox).outside
      ? { ...spot, level: 'area', area: (b as DrawnBox).area, drawn: b.id, toward: null, reason: undefined }
      : b.open?.component
        ? { ...spot, level: 'service', component: b.open.component, drawn: b.id, toward: null, reason: undefined }
        : null;
  return (
    <>
      <h2 className="dt-panel-title">{view.area ? `${view.area.name} area` : 'Area'}</h2>
      {!view.marks && <p className="dt-muted dt-small">
        {inner} running part{inner === 1 ? '' : 's'} here
        {inner > 1 && inner <= 4 ? `: ${view.boxes.filter((b) => !b.outside).map((b) => b.name).join(', ')}` : ''} · {view.boxes.length - inner} outside it
      </p>}
      <Focused
        boxes={boxes}
        lines={view.lines}
        here={spot.drawn}
        toward={spot.toward}
        width={width}
        saveKey={`${repo}|area|${view.area?.id ?? ''}`}
        frame={view.area?.name}
        label={`The area ${view.area?.name ?? ''}`}
        marks={view.marks}
        planned={view.planned_lines}
        planTitle={view.plan?.title}
        {...splitNotes(view.plan_notes)}
        newBoxes={view.planned_boxes}
        decisions={view.decisions}
        onNote={openPlace}
        onCentre={(b) => {
          const [to, name] = openNear(b, view.boxes, view.lines, openOf);
          onMiddle(to, name, { details: centreDetails(b, view.boxes, view.lines) });
        }}
        onOpen={(b) => { const to = openOf(b); if (to) go(to, b.outside ? `${b.area_name ?? b.name} area` : b.name); }}
        prefer={(b) => !!openOf(b) && !(b as DrawnBox).outside}
      />
    </>
  );
}

function InsideLevel({ openPlace, client, repo, snapshot, spot, go, bridge, onMiddle, opening, width, plan }: LevelProps & { bridge: HostBridge; onMiddle?: OnMiddle }) {
  const at =
    spot.level === 'folder' ? { component: spot.component ?? '', path: spot.folder ?? '' } : { component: spot.component ?? '' };
  const { value: view, error } = useLoad<InsideView>(
    () => client.inside(repo, snapshot, at, plan),
    [client, repo, snapshot, at.component, at.path, plan],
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
  const into: { to: Spot; name: string; detail?: string } | null = !focusBox || focusBox.group !== 'inside' || !focusBox.open
    ? null
    : focusBox.open.path && !focusBox.open.symbol && focusBox.open.path !== (spot.level === 'folder' ? spot.folder : undefined)
      ? {
          to: { ...spot, level: 'folder', folder: focusBox.open.path, toward: null, reason: undefined },
          name: focusBox.kind === 'folder' ? `${focusBox.name.replace(/\/$/, '')}/` : focusBox.name,
          detail: focusBox.kind === 'folder' ? `${focusBox.files} file${focusBox.files === 1 ? '' : 's'}` : undefined,
        }
      : focusBox.kind !== 'folder' && !(focusBox.open.path === spot.folder && !focusBox.line) && (focusBox.file_path ?? focusBox.open.path)
        ? (() => {
            const path = (focusBox.file_path ?? focusBox.open.path)!;
            const line = focusBox.line ?? 1;
            return { to: { ...spot, level: 'code', lens: { path, line }, file: path, toward: null, reason: undefined }, name: focusBox.line ? focusBox.name : path.split('/').pop()! };
          })()
        : null;
  const intoKey = into ? spotKey(into.to) : '';
  const detailsKey = `${intoKey}|${focusBox?.id ?? ''}|${view ? 1 : 0}`;
  useEffect(() => {
    onMiddle?.(into?.to ?? null, into?.name ?? '', {
      detail: into?.detail,
      details: view && focusBox ? centreDetails(focusBox, view.boxes, view.lines) : undefined,
    });
  }, [detailsKey]); // eslint-disable-line react-hooks/exhaustive-deps
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view) return <Loading name={opening} width={width} />;
  const whole = view.scope.kind === 'folder' && (!view.scope.path || view.scope.name === view.scope.component_name);
  const inside = view.boxes.filter((b) => b.group === 'inside');
  const folders = inside.filter((b) => b.kind === 'folder').length;
  const files = inside.reduce((n, b) => n + (b.kind === 'folder' ? b.files : 1), 0);
  // What it serves or calls through contracts sits outside it: dashed, named by what it is.
  const shown = view.boxes.map((b) =>
    b.group === 'contract' && b.contracts !== undefined
      ? { ...b, name: `${b.contracts} ${contractKindWords(b.kind)}${b.contracts === 1 ? '' : 's'}`, outside: true, role: b.also_used_by?.length ? `also used by ${b.also_used_by.map(shortName).join(', ')}` : `nothing else uses ${b.contracts === 1 ? 'it' : 'them'}` }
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
        {view.scope.kind === 'file'
          ? `${inside.length} declaration${inside.length === 1 ? '' : 's'}`
          : `${folders} folder${folders === 1 ? '' : 's'} · ${files} file${files === 1 ? '' : 's'}`}
      </p>
      <Focused
        boxes={drawnBoxes}
        lines={worded}
        here={focus}
        width={width}
        note={testIds.size ? `${testIds.size} test ${testIds.size === 1 ? 'box' : 'boxes'} hidden` : undefined}
        label={`Inside ${view.scope.name}`}
        marks={view.marks as never}
        planned={view.planned_lines}
        planTitle={view.plan?.title}
        {...splitNotes(view.plan_notes)}
        newBoxes={view.planned_boxes}
        decisions={view.decisions}
        onNote={openPlace}
        saveKey={`${repo}|inside|${view.scope.component}|${view.scope.path ?? ''}`}
        onCentre={(b) => setCentre(b.id)}
        prefer={(b) => b.group === 'inside' && !!b.open}
        onOpen={(b) => {
          if (b.group === 'outside' && b.open?.component && !b.open.path) {
            go({ ...spot, level: 'service', component: b.open.component, drawn: b.open.component, folder: undefined, file: undefined }, b.name);
            return;
          }
          if (b.group !== 'inside' || !b.open) return;
          if (b.kind === 'folder') go({ ...spot, level: 'folder', folder: b.open.path ?? '' }, `${b.name.replace(/\/$/, '')}/`);
          else if (b.open.path && !b.open.symbol) bridge.openFile(b.open.path, null);
          else if (b.file_path) bridge.openFile(b.file_path, b.line ?? null);
        }}
      />
    </>
  );
}

/** Who writes and who reads the table, column or topic on the cursor's line. */
function DataLevel({ client, elk, repo, snapshot, spot, opening, width, openPlace }: Omit<LevelProps, 'go'>) {
  const [follow, setFollow] = useState(false);
  const lensAt = spot.lens!;
  const { value: lens, error } = useLoad<LensView>(
    () => client.lens(repo, snapshot, lensAt.path, lensAt.line),
    [client, repo, snapshot, lensAt.path, lensAt.line],
  );
  const picture = useMemo(() => (lens ? dataPicture(lens, spot.contract) : null), [lens, spot.contract]);
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!lens || !picture) return <Loading name={opening} width={width} />;
  return (
    <>
      <h2 className="dt-panel-title">{picture.name}</h2>
      <p className="dt-muted dt-small">
        {picture.kind} · used in {picture.boxes.length - 1} component{picture.boxes.length === 2 ? '' : 's'} · yours is marked
      </p>
      <PictureOrJourney follow={follow} onFollow={setFollow} />
      {follow ? (
        <JourneyOf client={client} repo={repo} snapshot={snapshot} subject={picture.contract} onOpen={(p) => openPlace?.(p)} />
      ) : (
        <Drawn
          elk={elk}
          boxes={picture.boxes}
          lines={picture.lines}
          focus={picture.contract}
          toward={picture.here}
          label={`Who uses ${picture.name}`}
        />
      )}
    </>
  );
}

const WRITE_WORDS = new Set(['writes', 'publishes to', 'defines', 'declares', 'maps to', 'handles']);

/** The contract in the data layer, the components touching it above, arrows the way the data goes. */
/** Where one field's value travels: copied into other fields, mapped to columns, the same field on the wire. */
function FieldLevel({ client, repo, snapshot, spot, opening, width, plan, openPlace }: Omit<LevelProps, 'go'>) {
  const [chosen, setFollow] = useState<boolean | null>(null);
  const { value: view, error } = useLoad<FieldView>(() => client.fieldPath(repo, snapshot, spot.field ?? '', plan), [client, repo, snapshot, spot.field, plan]);
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!view) return <Loading name={opening} width={width} />;
  // A field copied nowhere has a picture of one box: its journey says more.
  const follow = chosen ?? view.summary.places <= 1;
  const start = view.boxes.find((b) => b.id === view.start);
  return (
    <>
      <h2 className="dt-panel-title">{start?.name ?? opening}</h2>
      <p className="dt-muted dt-small">
        Where its value goes: {view.summary.places} place{view.summary.places === 1 ? '' : 's'} in {view.summary.components} part
        {view.summary.components === 1 ? '' : 's'}
        {view.complete ? '' : ' · the walk stopped early'}
      </p>
      <PictureOrJourney follow={follow} onFollow={setFollow} />
      {follow ? (
        <JourneyOf client={client} repo={repo} snapshot={snapshot} subject={view.start} onOpen={(p) => openPlace?.(p)} />
      ) : (
        <Focused
          boxes={view.boxes}
          lines={view.lines}
          here={view.start}
          width={width}
          label={`Where ${start?.name ?? 'the field'} travels`}
          marks={view.marks}
          planTitle={view.plan?.title}
          {...splitNotes(view.plan_notes)}
          onNote={openPlace}
        />
      )}
    </>
  );
}

/** The two ways to see one datum: the picture of who touches it, or its journey stop by stop. */
function PictureOrJourney({ follow, onFollow }: { follow: boolean; onFollow(follow: boolean): void }) {
  return (
    <div className="dt-switch dt-j-switch" role="group" aria-label="How to show it">
      <button type="button" aria-pressed={!follow} onClick={() => onFollow(false)}>
        Picture
      </button>
      <button type="button" aria-pressed={follow} onClick={() => onFollow(true)}>
        Follow it
      </button>
    </div>
  );
}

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

import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useMemo, useState } from 'react';
import type { GraphClient } from './client';
import { DRAWN_HEIGHT, GUTTER, META_MAX, NAME_MAX, drawnMeta, layoutDrawn, type DrawnPlaced } from './drawn';

function clip(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}
import { routePath } from './layout';
import type { ArchitectureView, DrawnBox, DrawnLine, Layer } from './view';

/** About the most boxes one picture holds and stays readable (docs/viewer-levels.md). */
export const MAP_BOXES = 15;

const LAYER_NAMES: Record<Layer, string> = {
  clients: 'People and clients',
  entry: 'Entry points',
  services: 'Services',
  background: 'Background work',
  data: 'Data and storage',
};

export interface MapPicture {
  boxes: DrawnBox[];
  lines: DrawnLine[];
  /** Named frames: the boxes of each area, when the picture shows services. */
  frames: { id: string; name: string; members: string[] }[];
}

/**
 * The main map: the whole system in its layers. When the services of every
 * area fit one picture, they are drawn in their layers with each area as a
 * named frame; otherwise the areas are the boxes, one click from their
 * services.
 */
export function mapPicture(system: ArchitectureView, areas: ArchitectureView[]): MapPicture {
  const inside = areas.flatMap((a) => a.boxes.filter((b) => !b.outside));
  if (!areas.length || inside.length > MAP_BOXES) return { boxes: system.boxes, lines: system.lines, frames: [] };
  const ids = new Set(inside.map((b) => b.id));
  const lines = new Map<string, DrawnLine>();
  for (const a of areas) {
    for (const l of a.lines) {
      if (ids.has(l.from) && ids.has(l.to) && !lines.has(`${l.from}\n${l.to}`)) lines.set(`${l.from}\n${l.to}`, l);
    }
  }
  const frames = areas.length > 1 ? areas.filter((a) => a.area).map((a) => ({ id: a.area!.id, name: a.area!.name, members: a.boxes.filter((b) => !b.outside).map((b) => b.id) })) : [];
  return { boxes: inside, lines: [...lines.values()], frames };
}

/** Boxes that more than this many others link to are shared by everything (a collector, a common store). */
export const SHARED_BY = 5;

/**
 * Lines into a box most of the system links to say little and cross
 * everything: they are not drawn, and the box says how many use it.
 */
export function sharedBoxes(lines: { from: string; to: string }[]): Map<string, number> {
  const users = new Map<string, Set<string>>();
  for (const l of lines) {
    if (!users.has(l.to)) users.set(l.to, new Set());
    users.get(l.to)!.add(l.from);
  }
  return new Map([...users].filter(([, from]) => from.size > SHARED_BY).map(([id, from]) => [id, from.size]));
}

/** Each frame's rectangle, when it holds no box of another frame. */
export function frameRects(placed: DrawnPlaced, frames: MapPicture['frames']): { id: string; name: string; x: number; y: number; w: number; h: number }[] {
  const out = [];
  for (const f of frames) {
    const at = f.members.map((id) => placed.boxes.get(id)).filter((b): b is NonNullable<typeof b> => !!b);
    if (!at.length) continue;
    const x = Math.min(...at.map((b) => b.x)) - 10;
    const y = Math.min(...at.map((b) => b.y)) - 20;
    const r = Math.max(...at.map((b) => b.x + b.width)) + 10;
    const bottom = Math.max(...at.map((b) => b.y + b.height)) + 10;
    const members = new Set(f.members);
    const clash = [...placed.boxes].some(([id, b]) => !members.has(id) && b.x < r && b.x + b.width > x && b.y < bottom && b.y + b.height > y);
    if (!clash) out.push({ id: f.id, name: f.name, x, y, w: r - x, h: bottom - y });
  }
  return out;
}

/**
 * The box a map with nothing picked starts on: most lines, highest layer
 * first. A box shared by everything is never the start: its lines are not
 * routed on the map, so the map would open with none drawn.
 */
export function busiestBox(picture: Pick<MapPicture, 'boxes' | 'lines'>, shared: Map<string, number> = new Map()): string | null {
  const order = ['clients', 'entry', 'services', 'background', 'data'];
  const count = new Map<string, number>();
  for (const l of picture.lines) {
    if (shared.has(l.to)) continue;
    count.set(l.from, (count.get(l.from) ?? 0) + 1);
    count.set(l.to, (count.get(l.to) ?? 0) + 1);
  }
  const rank = (b: DrawnBox) => (b.layer ? order.indexOf(b.layer) : order.length);
  return [...picture.boxes].filter((b) => !shared.has(b.id)).sort((a, b) => (count.get(b.id) ?? 0) - (count.get(a.id) ?? 0) || rank(a) - rank(b) || a.name.localeCompare(b.name))[0]?.id ?? null;
}

type Pt = { x: number; y: number };
type Rect = { x: number; y: number; width: number; height: number };
type Routed = { points: Pt[]; words: Pt };

/**
 * Plainer routes for the lines of the box in the middle of the map, so a
 * line bends only when it must. In turn for each line: straight when its
 * two boxes share some width; else one bend (down from one box, then across
 * into the side of the other, or across then down); else two bends, across
 * in the gap just before the far box; else the route the layout gave it.
 * A route is taken only when
 * it passes through no other box and crosses, touches or runs along no
 * other drawn line, so boxes never move and no crossing is added.
 */
export function straightLines(
  placed: Pick<DrawnPlaced, 'boxes'> & { routes?: DrawnPlaced['routes'] },
  lines: { id: string; from: string; to: string }[],
  centre: string | null,
): Map<string, Routed> {
  // Lines that keep the layout's route: those no plainer route fits. Their
  // routes are obstacles for the rest; when one of them would touch a
  // plainer route, it is routed again with it as an obstacle.
  const kept = new Set<string>();
  let out = new Map<string, Routed>();
  for (let round = 0; round < 6; round++) {
    out = new Map();
    const routeOf = (id: string): Pt[] => out.get(id)?.points ?? (kept.has(id) ? placed.routes?.get(id) ?? [] : []);
    const clear = (line: { id: string; from: string; to: string }, points: Pt[]) =>
      ![...placed.boxes.entries()].some(([id, o]) => id !== line.from && id !== line.to && pairs(points).some(([p, q]) => hitsBox(p, q, o))) &&
      !lines.some((o) => o.id !== line.id && pairs(points).some(([p, q]) => pairs(routeOf(o.id)).some(([r, t]) => touch(p, q, r, t))));
    // Straight lines first, then one bend, then two.
    for (const pass of ['straight', 'elbow', 'step'] as const) {
      for (const line of lines) {
        if (out.has(line.id) || kept.has(line.id)) continue;
        const a = placed.boxes.get(line.from);
        const b = placed.boxes.get(line.to);
        if (!a || !b) continue;
        const near = line.from === centre ? a : b;
        const far = near === a ? b : a;
        const tries = pass === 'straight' ? straightTries(near, far) : pass === 'elbow' ? elbowTries(near, far) : stepTries(near, far);
        for (const t of tries) {
          const points = near === a ? t : [...t].reverse();
          if (!clear(line, points)) continue;
          out.set(line.id, { points, words: wordsAt(points) });
          break;
        }
      }
    }
    // Lines left over keep the layout's route, if it touches nothing drawn.
    let again = false;
    for (const line of lines) {
      if (out.has(line.id) || kept.has(line.id)) continue;
      kept.add(line.id);
      const route = placed.routes?.get(line.id) ?? [];
      if ([...out.values()].some((o) => pairs(route).some(([p, q]) => pairs(o.points).some(([r, t]) => touch(p, q, r, t))))) again = true;
    }
    if (!again) break;
  }
  return out;
}

/** Two bends: out of the top or bottom, across in the gap just before the far box, then into it. */
function stepTries(near: Rect, far: Rect): Pt[][] {
  if (near.y === far.y) return [];
  const down = far.y > near.y;
  const fx = Math.round(far.x + far.width / 2);
  const tries: Pt[][] = [];
  const steps = Math.max(1, Math.floor((near.width - 20) / 12));
  for (let k = 0; k < 4; k++) {
    const y = down ? far.y - 10 - k * 6 : far.y + far.height + 10 + k * 6;
    for (let i = 0; i <= steps; i++) {
      const right = fx > near.x + near.width / 2;
      const x = Math.round(right ? near.x + near.width - 10 - i * 12 : near.x + 10 + i * 12);
      tries.push([{ x, y: down ? near.y + near.height : near.y }, { x, y }, { x: fx, y }, { x: fx, y: down ? far.y : far.y + far.height }]);
    }
  }
  return tries;
}

/** Straight down (or up) where two boxes share width: nearest the far box's centre first. */
function straightTries(near: Rect, far: Rect): Pt[][] {
  if (near.y === far.y) return [];
  const lo = Math.max(near.x, far.x) + 10;
  const hi = Math.min(near.x + near.width, far.x + far.width) - 10;
  if (lo > hi) return [];
  const want = Math.round(Math.max(lo, Math.min(hi, far.x + far.width / 2)));
  const xs = [want, ...[12, -12, 24, -24, 36, -36].map((d) => want + d).filter((x) => x >= lo && x <= hi)];
  const down = far.y > near.y;
  return xs.map((x) => (down ? [{ x, y: near.y + near.height }, { x, y: far.y }] : [{ x, y: near.y }, { x, y: far.y + far.height }]));
}

/** One bend: out of the near box's top or bottom, then into the far box's side; or out of its side, then into the far box's top or bottom. */
function elbowTries(near: Rect, far: Rect): Pt[][] {
  if (near.y === far.y) return [];
  const down = far.y > near.y;
  const farMid = far.y + far.height / 2;
  const nearMid = near.y + near.height / 2;
  const right = far.x > near.x + near.width / 2;
  const tries: Pt[][] = [];
  // Out of the top or bottom, across into the far box's side.
  const sideX = right ? far.x : far.x + far.width;
  const steps = Math.max(1, Math.floor((near.width - 20) / 12));
  for (let i = 0; i <= steps; i++) {
    // From the corner nearest the far box inward, 12 apart.
    const x = Math.round(right ? near.x + near.width - 10 - i * 12 : near.x + 10 + i * 12);
    if ((right && x >= far.x) || (!right && x <= far.x + far.width)) continue;
    tries.push([{ x, y: down ? near.y + near.height : near.y }, { x, y: farMid }, { x: sideX, y: farMid }]);
  }
  // Out of the side, then down (or up) into the far box.
  const fx = Math.round(far.x + far.width / 2);
  const nx = right ? near.x + near.width : near.x;
  if ((right && fx > nx) || (!right && fx < nx)) {
    for (const d of [0, 8, -8]) {
      const y = Math.round(nearMid + d);
      tries.push([{ x: nx, y }, { x: fx, y }, { x: fx, y: down ? far.y : far.y + far.height }]);
    }
  }
  return tries;
}

/** The words of a line: beside its longest upright stretch, half way along. */
function wordsAt(points: Pt[]): Pt {
  const upright = pairs(points)
    .filter(([p, q]) => p.x === q.x)
    .sort(([p, q], [r, t]) => Math.abs(t.y - r.y) - Math.abs(q.y - p.y))[0];
  const [p, q] = upright ?? [points[0], points[points.length - 1]];
  return { x: p.x + 6, y: Math.round((p.y + q.y) / 2) + 4 };
}

function pairs(points: Pt[]): [Pt, Pt][] {
  return points.slice(1).map((q, i) => [points[i], q]);
}

/** Whether a straight stretch passes through a box (with a little room around it). */
function hitsBox(p: Pt, q: Pt, o: Rect): boolean {
  const pad = 4;
  return Math.min(p.x, q.x) < o.x + o.width + pad && Math.max(p.x, q.x) > o.x - pad && Math.min(p.y, q.y) < o.y + o.height + pad && Math.max(p.y, q.y) > o.y - pad;
}

/** Whether two upright or level stretches cross, touch or run along each other. */
function touch(p: Pt, q: Pt, r: Pt, t: Pt): boolean {
  const gap = 4;
  const [ax1, ax2, ay1, ay2] = [Math.min(p.x, q.x), Math.max(p.x, q.x), Math.min(p.y, q.y), Math.max(p.y, q.y)];
  const [bx1, bx2, by1, by2] = [Math.min(r.x, t.x), Math.max(r.x, t.x), Math.min(r.y, t.y), Math.max(r.y, t.y)];
  return ax1 <= bx2 + gap && bx1 <= ax2 + gap && ay1 <= by2 + gap && by1 <= ay2 + gap;
}

export interface MainMapProps {
  client: GraphClient;
  elk: ELK;
  repo: string;
  snapshot: string;
  /** The box the panel beside it shows. */
  selected: string | null;
  onPick(box: DrawnBox): void;
}

/** The whole system, drawn the way an engineer sketches it: layers top to bottom, areas as frames, one labelled line per pair. */
export function MainMap({ client, elk, repo, snapshot, selected, onPick }: MainMapProps) {
  const [picture, setPicture] = useState<MapPicture | null>(null);
  const [placed, setPlaced] = useState<DrawnPlaced | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setPicture(null);
    setPlaced(null);
    client
      .architecture(repo, snapshot)
      .then(async (system) => {
        const many = system.areas.length > 1;
        const total = system.boxes.reduce((n, b) => n + (b.members?.length ?? 1), 0);
        const areas =
          !many ? [system] : total <= MAP_BOXES ? await Promise.all(system.areas.map((a) => client.architecture(repo, snapshot, a.id))) : [];
        return mapPicture(system, many ? areas : []);
      })
      .then((p) => live && setPicture(p))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot]);
  // Progressive disclosure: every box is placed in its layer, but only the
  // lines of one box are drawn, the box picked or else the busiest one, so
  // lines never cross into a web. Positions come from all the lines, so a
  // box stays where it is whichever one is picked.
  const shared = useMemo(() => sharedBoxes(picture?.lines ?? []), [picture]);
  const centre = useMemo(() => (picture ? selected && picture.boxes.some((b) => b.id === selected) ? selected : busiestBox(picture, shared) : null), [picture, selected, shared]);
  const lines = useMemo(() => (picture && centre ? picture.lines.filter((l) => l.from === centre || l.to === centre) : []), [picture, centre]);
  useEffect(() => {
    if (!picture) return;
    let live = true;
    layoutDrawn(elk, picture.boxes, picture.lines.filter((l) => !shared.has(l.to)), null)
      .then((p) => live && setPlaced(p))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [elk, picture, shared]);
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!picture || !placed) return <p className="dt-muted dt-small">Drawing…</p>;
  const frames = frameRects(placed, picture.frames);
  const straight = straightLines(placed, lines, centre);
  const left = GUTTER + 96;
  const W = placed.width + left - GUTTER;
  return (
    <figure className="dt-map">
      <svg viewBox={`0 0 ${W} ${placed.height}`} style={{ maxWidth: W * 1.25 }} role="img" aria-label="The system in its layers">
        <defs>
          <marker id="dt-map-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M0 0L10 5L0 10z" className="dt-drawn-head" />
          </marker>
          <marker id="dt-map-arrow-hot" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M0 0L10 5L0 10z" className="dt-drawn-head-hot" />
          </marker>
        </defs>
        {placed.bands.map((band, i) => (
          <g key={band.layer}>
            <rect className={`dt-drawn-band${i % 2 ? ' is-odd' : ''}`} x={0} y={band.top} width={W} height={band.bottom - band.top} />
            <text className="dt-map-layer" x={10} y={(band.top + band.bottom) / 2 + 4}>
              {LAYER_NAMES[band.layer]}
            </text>
          </g>
        ))}
        <g transform={`translate(${left - GUTTER} 0)`}>
          {frames.map((f) => (
            <g key={f.id} className="dt-f-frame">
              <rect x={f.x} y={f.y} width={f.w} height={f.h} rx={6} />
              <text x={f.x + 8} y={f.y + 13}>
                {f.name}
              </text>
            </g>
          ))}
          {lines.map((line) => {
            const route = straight.get(line.id)?.points ?? placed.routes.get(line.id);
            if (!route) return null;
            // A line between areas is where something crosses: drawn hot.
            const hot = picture.frames.length > 0 && line.crosses_areas;
            return (
              <g key={line.id} className={`dt-drawn-line${hot ? ' is-hot' : ''}`}>
                <path d={routePath(route)} markerEnd={`url(#${hot ? 'dt-map-arrow-hot' : 'dt-map-arrow'})`} />
              </g>
            );
          })}
          {lines.map((line) => {
            const laid = placed.labels.get(line.id);
            const beside = straight.get(line.id)?.words;
            const at = beside
              ? { x: beside.x, y: beside.y, anchor: 'start' as const, rows: laid?.rows ?? (line.reads_as ? [line.reads_as] : []) }
              : laid;
            if (!at) return null;
            return (
              <text key={line.id} className="dt-drawn-words" x={at.x} y={at.y} textAnchor={at.anchor}>
                {at.rows.map((row, i) => (
                  <tspan key={i} x={at.x} dy={i === 0 ? 0 : 12}>
                    {row}
                  </tspan>
                ))}
              </text>
            );
          })}
          {picture.boxes.map((box) => {
            const at = placed.boxes.get(box.id);
            if (!at) return null;
            const store = box.layer === 'data' && !box.files;
            const linked = box.id === centre || lines.some((l) => l.from === box.id || l.to === box.id);
            return (
              <g
                key={box.id}
                className={`dt-drawn-box can-open${box.id === centre ? ' is-focus' : ''}${linked ? '' : ' is-faded'}`}
                transform={`translate(${at.x} ${at.y})`}
                onClick={() => onPick(box)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => e.key === 'Enter' && onPick(box)}
              >
                <title>{[box.name, box.role].filter(Boolean).join('\n')}</title>
                <rect width={at.width} height={DRAWN_HEIGHT} rx={store ? 14 : 5} />
                <text className="dt-drawn-name" x={at.width / 2} y={19} textAnchor="middle">
                  {clip(box.name, NAME_MAX)}
                </text>
                <text className="dt-drawn-meta" x={at.width / 2} y={34} textAnchor="middle">
                  {clip(shared.has(box.id) ? `used by ${shared.get(box.id)} parts` : drawnMeta(box), META_MAX)}
                </text>
              </g>
            );
          })}
        </g>
      </svg>
      <figcaption className="dt-muted dt-small">
        Clients at the top, data at the bottom. The lines of the highlighted box are drawn; pick another box to see its lines and open it beside the map.
      </figcaption>
    </figure>
  );
}

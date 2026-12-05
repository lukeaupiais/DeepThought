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

/**
 * A straight line for each drawn line whose two boxes share some width and
 * have no other box between them; the others keep the route the layout gave
 * them. Each straight line sits on the shared width nearest the centre of
 * its far box, and its words go beside it half way down.
 */
export function straightLines(
  placed: Pick<DrawnPlaced, 'boxes'> & { routes?: DrawnPlaced['routes'] },
  lines: { id: string; from: string; to: string }[],
  centre: string | null,
): Map<string, { points: { x: number; y: number }[]; words: { x: number; y: number } }> {
  const out = new Map<string, { points: { x: number; y: number }[]; words: { x: number; y: number } }>();
  const used: number[] = [];
  const routeOf = (id: string) => out.get(id)?.points ?? placed.routes?.get(id) ?? [];
  for (const line of lines) {
    const a = placed.boxes.get(line.from);
    const b = placed.boxes.get(line.to);
    if (!a || !b || a.y === b.y) continue;
    const lo = Math.max(a.x, b.x) + 10;
    const hi = Math.min(a.x + a.width, b.x + b.width) - 10;
    if (lo > hi) continue;
    const far = line.from === centre ? b : a;
    let x = Math.round(Math.max(lo, Math.min(hi, far.x + far.width / 2)));
    // Keep apart from another straight line leaving the same box.
    while (used.includes(x) && x + 12 <= hi) x += 12;
    const [top, bottom] = a.y < b.y ? [a, b] : [b, a];
    const y1 = top.y + top.height;
    const y2 = bottom.y;
    const blocked = [...placed.boxes.entries()].some(
      ([id, o]) => id !== line.from && id !== line.to && o.x - 4 < x && x < o.x + o.width + 4 && o.y < y2 && o.y + o.height > y1,
    );
    if (blocked) continue;
    const points = a.y < b.y ? [{ x, y: y1 }, { x, y: y2 }] : [{ x, y: y2 }, { x, y: y1 }];
    // Never trade a bend for a crossing: keep the laid-out route if the
    // straight one would cross or run along another drawn line.
    if (lines.some((o) => o.id !== line.id && meets(points, routeOf(o.id)))) continue;
    used.push(x);
    out.set(line.id, { points, words: { x: x + 6, y: Math.round((y1 + y2) / 2) + 4 } });
  }
  return out;
}

type Pt = { x: number; y: number };

/** Whether a vertical straight line crosses, touches mid-way or runs along a route. */
function meets(straight: Pt[], route: Pt[]): boolean {
  const x = straight[0].x;
  const [y1, y2] = [Math.min(straight[0].y, straight[1].y), Math.max(straight[0].y, straight[1].y)];
  for (let i = 1; i < route.length; i++) {
    const p = route[i - 1];
    const q = route[i];
    if (p.y === q.y) {
      if (p.y > y1 + 1 && p.y < y2 - 1 && Math.min(p.x, q.x) <= x + 3 && Math.max(p.x, q.x) >= x - 3) return true;
    } else if (Math.abs(p.x - x) < 4 && Math.min(Math.max(p.y, q.y), y2) - Math.max(Math.min(p.y, q.y), y1) > 2) return true;
  }
  return false;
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

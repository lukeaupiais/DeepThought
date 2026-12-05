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
  // Every line is drawn while the picture is small enough to read; above
  // that, only the lines of the box picked.
  const shared = useMemo(() => sharedBoxes(picture?.lines ?? []), [picture]);
  const lines = useMemo(() => {
    if (!picture) return [];
    if (selected && (picture.boxes.length > MAP_BOXES || shared.has(selected)))
      return picture.lines.filter((l) => l.from === selected || l.to === selected);
    if (picture.boxes.length > MAP_BOXES) return [];
    return picture.lines.filter((l) => !shared.has(l.to));
  }, [picture, selected, shared]);
  useEffect(() => {
    if (!picture) return;
    let live = true;
    layoutDrawn(elk, picture.boxes, lines, null)
      .then((p) => live && setPlaced(p))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [elk, picture, lines]);
  if (error) return <p className="dt-error dt-small">{error}</p>;
  if (!picture || !placed) return <p className="dt-muted dt-small">Drawing…</p>;
  const frames = frameRects(placed, picture.frames);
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
            const route = placed.routes.get(line.id);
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
            const at = placed.labels.get(line.id);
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
            return (
              <g
                key={box.id}
                className={`dt-drawn-box can-open${box.id === selected ? ' is-focus' : ''}`}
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
                  {clip(shared.has(box.id) && !lines.some((l) => l.to === box.id) ? `${shared.get(box.id)} use it · not drawn` : drawnMeta(box), META_MAX)}
                </text>
              </g>
            );
          })}
        </g>
      </svg>
      <figcaption className="dt-muted dt-small">
        {picture.boxes.length > MAP_BOXES
          ? 'Too many boxes to draw every line: pick a box to see its lines and open it beside the map.'
          : 'Clients at the top, data at the bottom. Pick a box to open it beside the map.'}
      </figcaption>
    </figure>
  );
}

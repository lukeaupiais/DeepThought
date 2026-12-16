import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useMemo, useState } from 'react';
import { DRAWN_HEIGHT, GUTTER, META_MAX, NAME_MAX, STAR_META_MAX, STAR_NAME_MAX, drawnMeta, layoutDrawn, layoutStar, routePath, type DrawnPlaced } from './drawn';
import type { Box, Layer, Line } from './view';
import { ChangeRing, useChangedLines } from './Live';

const LAYER_SHORT: Record<Layer, string> = {
  clients: 'Clients',
  entry: 'Entry',
  services: 'Services',
  background: 'Background',
  data: 'Data',
};

type DrawnBoxLike = Box & { layer?: Layer; outside?: boolean; role?: string; area_name?: string };
type DrawnLineLike = Line & { label?: string; crosses_areas?: boolean };

export interface DrawnProps {
  elk: ELK;
  boxes: DrawnBoxLike[];
  lines: DrawnLineLike[];
  /** The box holding the cursor, highlighted. */
  focus?: string | null;
  /** A box to bring forward with the focus: the other end of a call, say. */
  toward?: string | null;
  onOpen?(box: DrawnBoxLike): void;
  onSelectLine?(line: DrawnLineLike): void;
  /** Accessible summary of the picture. */
  label: string;
}

function clip(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}

/**
 * A small, fixed picture for a side panel: SVG laid out once, scaled to the
 * panel's width. Layers are bands with their names in the left margin; the
 * focus is filled, boxes outside the area in view are dashed, and every line
 * carries its words.
 */
/** The box a picture with no focus starts on: the one with most lines, from the top layer down. */
function startBox(boxes: DrawnBoxLike[], lines: DrawnLineLike[]): string | null {
  const count = new Map<string, number>();
  for (const l of lines) {
    count.set(l.from, (count.get(l.from) ?? 0) + 1);
    count.set(l.to, (count.get(l.to) ?? 0) + 1);
  }
  const order: Layer[] = ['clients', 'entry', 'services', 'background', 'data'];
  const rank = (b: DrawnBoxLike) => (b.layer ? order.indexOf(b.layer) : order.length);
  const best = [...boxes].sort(
    (a, b) => (count.get(b.id) ?? 0) - (count.get(a.id) ?? 0) || rank(a) - rank(b) || a.name.localeCompare(b.name),
  )[0];
  return best?.id ?? null;
}

export function Drawn({ elk, boxes, lines: given, focus, toward, onOpen, onSelectLine, label }: DrawnProps) {
  // Links that changed since the live picture's base.
  const { lines, kinds: changed } = useChangedLines(boxes, given);
  const [placed, setPlaced] = useState<DrawnPlaced | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Progressive disclosure: one box is selected and only its own lines are
  // drawn. Tapping another box selects it; tapping the selected box opens it.
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => setSelected(null), [boxes, focus]);
  const centre = selected ?? (focus && boxes.some((b) => b.id === focus) ? focus : startBox(boxes, lines));
  const own = useMemo(
    () => (centre ? lines.filter((l) => l.from === centre || l.to === centre) : lines),
    [lines, centre],
  );
  useEffect(() => {
    let live = true;
    setError(null);
    const star = centre ? layoutStar(boxes, own, centre) : null;
    (star ? Promise.resolve({ ...star, hidden: lines.length - own.length }) : layoutDrawn(elk, boxes, lines, null))
      .then((p) => live && setPlaced(p))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [elk, boxes, lines, own, centre]);
  const tap = (box: DrawnBoxLike) => {
    if (box.id !== centre) setSelected(box.id);
    else onOpen?.(box);
  };
  if (error) return <p className="dt-error dt-small">Layout failed: {error}</p>;
  if (!placed) return <p className="dt-muted dt-small">Drawing…</p>;
  if (!boxes.length) return <p className="dt-muted dt-small">Nothing to draw here.</p>;
  const W = Math.max(placed.width, 200);
  const H = placed.height;
  return (
    <>
    <svg
      className="dt-drawn"
      viewBox={`0 0 ${W} ${H}`}
      style={{ maxWidth: Math.max(W, 260) }}
      role="img"
      aria-label={label}
    >
      <defs>
        <marker id="dt-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M0 0L10 5L0 10z" className="dt-drawn-head" />
        </marker>
        <marker id="dt-arrow-hot" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M0 0L10 5L0 10z" className="dt-drawn-head-hot" />
        </marker>
      </defs>
      {placed.bands.map((band, i) => (
        <g key={band.layer}>
          <rect className={`dt-drawn-band${i % 2 ? ' is-odd' : ''}`} x={0} y={band.top} width={W} height={band.bottom - band.top} />
          <text
            className="dt-drawn-layer"
            transform={`translate(${GUTTER - 8} ${(band.top + band.bottom) / 2}) rotate(-90)`}
            textAnchor="middle"
          >
            {LAYER_SHORT[band.layer]}
          </text>
        </g>
      ))}
      {own.map((line) => {
        const route = placed.routes.get(line.id);
        if (!route) return null;
        // The hop the cursor's line takes is drawn hot; with no such hop,
        // lines that leave the area are.
        const hot = !!toward && (line.from === toward || line.to === toward);
        return (
          <g
            key={line.id}
            className={`dt-drawn-line${hot ? ' is-hot' : ''}${changed.has(line.id) ? ` is-live-${changed.get(line.id)}` : ''}`}
            onClick={() => onSelectLine?.(line)}
            role={onSelectLine ? 'button' : undefined}
          >
            <path d={routePath(route)} markerEnd={`url(#${hot ? 'dt-arrow-hot' : 'dt-arrow'})`} />
            <path d={routePath(route)} className="dt-drawn-hit" />
          </g>
        );
      })}
      {own.map((line) => {
        const at = placed.labels.get(line.id);
        if (!at) return null;
        return (
          <text key={line.id} className={`dt-drawn-words${changed.has(line.id) ? ` is-live-${changed.get(line.id)}` : ''}`} x={at.x} y={at.y} textAnchor={at.anchor}>
            <title>{line.label ?? line.reads_as}</title>
            {at.rows.map((row, i) => (
              <tspan key={i} x={at.x} dy={i === 0 ? 0 : 12}>
                {row}
              </tspan>
            ))}
          </text>
        );
      })}
      {boxes.map((box) => {
        const at = placed.boxes.get(box.id);
        if (!at) return null;
        const cls = `dt-drawn-box${box.id === centre ? ' is-focus' : ''}${box.id === focus && box.id !== centre ? ' is-here' : ''}${box.id === toward ? ' is-toward' : ''}${
          box.outside ? ' is-outside' : ''
        }${onOpen && (box.open || box.group === 'area' || box.group === 'drawn') ? ' can-open' : ''}`;
        return (
          <g
            key={box.id}
            className={cls}
            transform={`translate(${at.x} ${at.y})`}
            onClick={() => tap(box)}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === 'Enter') tap(box);
            }}
          >
            <title>{[box.name, box.role, box.root ? `${box.root}/` : null].filter(Boolean).join('\n')}</title>
            <rect width={at.width} height={DRAWN_HEIGHT} rx={box.layer === 'data' && !box.files ? 14 : 5} />
            <ChangeRing box={box} width={at.width} height={DRAWN_HEIGHT} rx={box.layer === 'data' && !box.files ? 14 : 5} />
            <text className="dt-drawn-name" x={at.width / 2} y={19} textAnchor="middle">
              {clip(box.name, placed.wide ? STAR_NAME_MAX : NAME_MAX)}
            </text>
            <text className="dt-drawn-meta" x={at.width / 2} y={34} textAnchor="middle">
              {clip(placed.boxWords.get(box.id) ?? drawnMeta(box), placed.wide ? STAR_META_MAX : META_MAX)}
            </text>
          </g>
        );
      })}
    </svg>
    <p className="dt-muted dt-small dt-drawn-hint">
      {own.length ? 'Showing what the highlighted box talks to. ' : 'The highlighted box talks to nothing else drawn here. '}
      Tap another box to see its links; tap the highlighted one to look inside it.
    </p>
    </>
  );
}

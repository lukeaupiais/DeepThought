import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useState } from 'react';
import { DRAWN_HEIGHT, GUTTER, PANEL_WIDTH, META_MAX, NAME_MAX, STAR_META_MAX, STAR_NAME_MAX, drawnMeta, layoutDrawn, layoutStar, type DrawnPlaced } from './drawn';
import { routePath } from './layout';
import type { Box, Layer, Line } from './view';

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
export function Drawn({ elk, boxes, lines, focus, toward, onOpen, onSelectLine, label }: DrawnProps) {
  const [placed, setPlaced] = useState<DrawnPlaced | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setError(null);
    const star = focus ? layoutStar(boxes, lines, focus) : null;
    (star ? Promise.resolve(star) : layoutDrawn(elk, boxes, lines, focus ?? null))
      .then((p) => {
        // Too wide for a side panel: keep every box, draw only the focus's
        // own lines, one column.
        if (!star && focus && p.width > PANEL_WIDTH) {
          const own = lines.filter((l) => l.from === focus || l.to === focus);
          const column = layoutStar(boxes, own, focus);
          if (column) return { ...column, hidden: lines.length - own.length };
        }
        return p;
      })
      .then((p) => live && setPlaced(p))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [elk, boxes, lines, focus]);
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
      {lines.map((line) => {
        const route = placed.routes.get(line.id);
        if (!route) return null;
        // The hop the cursor's line takes is drawn hot; with no such hop,
        // lines that leave the area are.
        const hot = toward
          ? !!focus && (line.from === focus || line.to === focus) && (line.from === toward || line.to === toward)
          : !placed.wide && !!line.crosses_areas;
        return (
          <g
            key={line.id}
            className={`dt-drawn-line${hot ? ' is-hot' : ''}`}
            onClick={() => onSelectLine?.(line)}
            role={onSelectLine ? 'button' : undefined}
          >
            <path d={routePath(route)} markerEnd={`url(#${hot ? 'dt-arrow-hot' : 'dt-arrow'})`} />
            <path d={routePath(route)} className="dt-drawn-hit" />
          </g>
        );
      })}
      {lines.map((line) => {
        const at = placed.labels.get(line.id);
        if (!at) return null;
        return (
          <text key={line.id} className="dt-drawn-words" x={at.x} y={at.y} textAnchor={at.anchor}>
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
        const cls = `dt-drawn-box${box.id === focus ? ' is-focus' : ''}${box.id === toward ? ' is-toward' : ''}${
          box.outside ? ' is-outside' : ''
        }${onOpen && (box.open || box.group === 'area' || box.group === 'drawn') ? ' can-open' : ''}`;
        return (
          <g
            key={box.id}
            className={cls}
            transform={`translate(${at.x} ${at.y})`}
            onClick={() => onOpen?.(box)}
            role={onOpen ? 'button' : undefined}
            tabIndex={onOpen ? 0 : undefined}
            onKeyDown={(e) => {
              if (e.key === 'Enter') onOpen?.(box);
            }}
          >
            <title>{[box.name, box.role, box.root ? `${box.root}/` : null].filter(Boolean).join('\n')}</title>
            <rect width={at.width} height={DRAWN_HEIGHT} rx={box.layer === 'data' && !box.files ? 14 : 5} />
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
    {!!placed.hidden && (
      <p className="dt-muted dt-small">
        Showing the lines of the marked box only; {placed.hidden} line{placed.hidden === 1 ? '' : 's'} between the
        others left out. Click a box to centre on it.
      </p>
    )}
    </>
  );
}

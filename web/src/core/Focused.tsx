import { useEffect, useMemo, useState } from 'react';
import { FOCUS_BOX_HEIGHT as H, framePath, layoutFocus, type FocusBox } from './focus';
import { NO_PINS, applyPins, loadPins, savePins, type Pins } from './pins';
import { drawnMeta } from './drawn';
import type { Line } from './view';

type Shown = FocusBox & { role?: string; role_known?: boolean; area_name?: string; files?: number };

export interface FocusedProps {
  boxes: Shown[];
  lines: (Line & { label?: string })[];
  /** Where you are: drawn filled and marked "you are here". */
  here?: string | null;
  /** The box at the other end of the cursor's line: its line is drawn hot. */
  toward?: string | null;
  /** Words under the focus instead of its usual second line. */
  hereWords?: string;
  /** Open a box one level down. */
  onOpen?(box: Shown): void;
  /** Told which box is in the middle, so a move can open it. */
  onCentre?(box: Shown): void;
  /** Boxes to start on when nothing is picked: the busiest of these (say, those that open). */
  prefer?(box: Shown): boolean;
  /** Keep renames, hidden boxes and a pinned centre for this picture under this key. */
  saveKey?: string;
  /** Draw a dashed frame named this around the boxes not outside. */
  frame?: string;
  /** Every tap opens, instead of first moving the box to the middle. */
  tapOpens?: boolean;
  label: string;
}

function clip(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}

function busiest(boxes: Shown[], lines: Line[]): string | null {
  const count = new Map<string, number>();
  for (const l of lines) {
    count.set(l.from, (count.get(l.from) ?? 0) + 1);
    count.set(l.to, (count.get(l.to) ?? 0) + 1);
  }
  // Start on running code, not on the stores everything touches.
  const code = boxes.filter((b) => b.layer !== 'data' && b.layer !== 'clients');
  const from = code.length ? code : boxes;
  return [...from].sort((a, b) => (count.get(b.id) ?? 0) - (count.get(a.id) ?? 0) || a.name.localeCompare(b.name))[0]?.id ?? null;
}

/** A store or a ready-made image outside the code: drawn as a drum. */
function isStore(b: Shown): boolean {
  return b.layer === 'data' && !b.files;
}

function Drum({ w }: { w: number }) {
  const r = 7;
  return (
    <>
      <path d={`M0 ${r} V${H - r} A${w / 2} ${r} 0 0 0 ${w} ${H - r} V${r}`} />
      <ellipse cx={w / 2} cy={r} rx={w / 2} ry={r} />
    </>
  );
}

/**
 * One focused picture: the focus, what leads into it above, what it leads to
 * below and one step further, every line labelled. Tap a box to put it in the
 * middle; tap the middle box to open it.
 */
/** Text cut to the room it has, at the frame's font size. */
function fit(text: string, room: number): string {
  const chars = Math.floor(room / 6.2);
  return text.length <= chars ? text : chars > 3 ? `${text.slice(0, chars - 1)}…` : '';
}

export function Focused({ boxes: given, lines, here, toward, hereWords, onOpen, onCentre, tapOpens, frame, label, saveKey, prefer }: FocusedProps) {
  const [picked, setPicked] = useState<string | null>(null);
  const [pins, setPins] = useState<Pins>(() => (saveKey ? loadPins(saveKey) : NO_PINS));
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  useEffect(() => setPins(saveKey ? loadPins(saveKey) : NO_PINS), [saveKey]);
  const change = (next: Pins) => {
    setPins(next);
    if (saveKey) savePins(saveKey, next);
  };
  const boxes = useMemo(() => applyPins(given, pins), [given, pins]);
  useEffect(() => setPicked(null), [given, here]);
  const pinned = pins.centre && boxes.some((b) => b.id === pins.centre) ? pins.centre : null;
  const centre = picked ?? (here && boxes.some((b) => b.id === here) ? here : pinned ?? ((prefer && busiest(boxes.filter(prefer), lines)) || busiest(boxes, lines)));
  const placed = useMemo(() => (centre ? layoutFocus(boxes, lines, centre) : null), [boxes, lines, centre]);
  const centreBox = boxes.find((b) => b.id === centre);
  useEffect(() => {
    if (centreBox) onCentre?.(centreBox);
  }, [centreBox?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!placed || !centre) return <p className="dt-muted dt-small">Nothing to draw here.</p>;
  const byId = new Map(boxes.map((b) => [b.id, b]));
  const left = placed.left.map((id) => byId.get(id)!).filter(Boolean);
  // The area's frame: around its own boxes, when no outside box falls inside it.
  const box = frame
    ? framePath(
        placed,
        new Set(boxes.filter((b) => !b.outside).map((b) => b.id)),
        new Set(boxes.filter((b) => b.outside).map((b) => b.id)),
      )
    : null;
  const tap = (b: Shown) => {
    if (saveKey && editing !== null) {
      setEditing(b.id);
      setDraft(b.name);
      return;
    }
    return tapOpens || b.id === centre ? onOpen?.(b) : setPicked(b.id);
  };
  const chosen = editing ? boxes.find((b) => b.id === editing) : null;
  return (
    <div className="dt-focused">
      <svg viewBox={`0 0 ${placed.width} ${placed.height}`} role="img" aria-label={label}>
        <defs>
          <marker id="dt-f-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M0 0L10 5L0 10z" className="dt-f-head" />
          </marker>
          <marker id="dt-f-arrow-hot" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M0 0L10 5L0 10z" className="dt-f-head-hot" />
          </marker>
        </defs>
        {box && (
          <g className="dt-f-frame">
            <path d={box.d} />
            <text x={box.label.x} y={box.label.y}>{fit(frame ?? '', box.label.room)}</text>
          </g>
        )}
        {placed.lines.map((l) => {
          const hot = !!toward && (l.from === toward || l.to === toward);
          return (
            <g key={l.id} className={`dt-f-line${hot ? ' is-hot' : ''}`}>
              <polyline points={l.points.map((p) => `${p.x},${p.y}`).join(' ')} markerEnd={`url(#${hot ? 'dt-f-arrow-hot' : 'dt-f-arrow'})`} />
              {l.words && (
                <text x={l.at.x} y={l.at.y} className="dt-f-words">
                  <title>{l.words}</title>
                  {clip(l.words, Math.max(4, Math.floor(l.room / 6.3)))}
                </text>
              )}
            </g>
          );
        })}
        {boxes.map((b) => {
          const at = placed.boxes.get(b.id);
          if (!at) return null;
          const isHere = b.id === centre;
          const meta = isHere && b.id === here ? hereWords ?? 'you are here' : drawnMeta(b);
          const max = Math.max(8, Math.floor((at.width - 12) / 8.2));
          const metaMax = Math.max(10, Math.floor((at.width - 10) / 6.4));
          return (
            <g
              key={b.id}
              className={`dt-f-box${isHere ? ' is-here' : ''}${b.outside ? ' is-outside' : ''}${isStore(b) ? ' is-store' : ''}`}
              transform={`translate(${at.x} ${at.y})`}
              role="button"
              tabIndex={0}
              onClick={() => tap(b)}
              onKeyDown={(e) => e.key === 'Enter' && tap(b)}
            >
              <title>{[b.name, b.role].filter(Boolean).join('\n')}</title>
              {isStore(b) ? <Drum w={at.width} /> : <rect width={at.width} height={H} rx={4} />}
              <text className="dt-f-name" x={at.width / 2} y={isStore(b) ? 27 : 20} textAnchor="middle">
                {clip(b.name, max)}
                {b.outside ? ' ↗' : ''}
              </text>
              {!isStore(b) && meta && (
                <text className="dt-f-meta" x={at.width / 2} y={36} textAnchor="middle">
                  {clip(meta, metaMax)}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      {saveKey && (
        <div className="dt-pins">
          {editing === null ? (
            <button type="button" className="dt-linkbtn dt-small" onClick={() => setEditing('')}>
              Edit picture
            </button>
          ) : (
            <>
              {!chosen && <span className="dt-muted dt-small">Tap a box to rename, hide or pin it.</span>}
              {chosen && (
                <form
                  className="dt-pins-edit"
                  onSubmit={(e) => {
                    e.preventDefault();
                    const original = given.find((b) => b.id === chosen.id)?.name;
                    const names = { ...pins.names };
                    if (draft.trim() && draft.trim() !== original) names[chosen.id] = draft.trim();
                    else delete names[chosen.id];
                    change({ ...pins, names });
                  }}
                >
                  <input aria-label="Name" value={draft} onChange={(e) => setDraft(e.target.value)} />
                  <button type="submit">Rename</button>
                  <button type="button" onClick={() => {
                      change({ ...pins, hidden: [...pins.hidden, chosen.id] });
                      setEditing('');
                    }}>
                    Hide
                  </button>
                  <button type="button" onClick={() => change({ ...pins, centre: pins.centre === chosen.id ? null : chosen.id })}>
                    {pins.centre === chosen.id ? 'Unpin centre' : 'Pin as centre'}
                  </button>
                </form>
              )}
              <span className="dt-small">
                {pins.hidden.length > 0 && (
                  <button type="button" className="dt-linkbtn" onClick={() => change({ ...pins, hidden: [] })}>
                    Show {pins.hidden.length} hidden
                  </button>
                )}{' '}
                <button type="button" className="dt-linkbtn" onClick={() => change(NO_PINS)}>
                  Reset
                </button>{' '}
                <button type="button" className="dt-linkbtn" onClick={() => setEditing(null)}>
                  Done
                </button>
              </span>
            </>
          )}
        </div>
      )}
      {left.length > 0 && (
        <details className="dt-f-left">
          <summary>
            {left.length} more not drawn here; tap one to centre it
          </summary>
          <ul>
            {left.map((b) => (
              <li key={b.id}>
                <button type="button" onClick={() => setPicked(b.id)}>
                  {b.name}
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

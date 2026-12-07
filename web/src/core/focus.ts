import type { Box, Layer, Line } from './view';

/**
 * The picture a side panel shows at every level (docs/viewer-levels.md): the
 * focus in the middle, what leads into it in one row above, what it leads to
 * in a row below, and one more step down from those, the way people sketch
 * around the thing they are looking at. Lines run down the page, each with
 * its words beside it. Nothing else is drawn: boxes with no line to the focus
 * are listed under the picture, so it never turns into a web.
 */

export type FocusBox = Box & { layer?: Layer; outside?: boolean };

export interface FocusPlaced {
  width: number;
  height: number;
  boxes: Map<string, { x: number; y: number; width: number; height: number }>;
  /** Each drawn line: its points, and its words beside its last leg. */
  lines: { id: string; from: string; to: string; points: { x: number; y: number }[]; words: string; at: { x: number; y: number }; room: number }[];
  /** Boxes in the view not drawn: no line to the focus, or a row was full. */
  left: string[];
}

export const FOCUS_WIDTH = 440;
/** The least height of a box; a box whose name needs more lines is taller. */
export const FOCUS_BOX_HEIGHT = 52;

/** How tall a box of ``width`` must be to hold its words in full. */
export type HeightOf = (box: FocusBox, width: number, focus: boolean) => number;

export interface FocusOptions {
  /** The picture's width: wider screens spread the same picture out. */
  width?: number;
  heightOf?: HeightOf;
  /** How wide a box would like to be to show its words on one line. */
  widthOf?: (box: FocusBox) => number;
  /** How much a box should go first in its row (say, what a plan touches most): higher first. */
  first?: (id: string) => number;
  /** Boxes in a row at most (3 by default). */
  perRow?: number;
  /** Boxes a person kept in the picture, in their order: first in their row. */
  kept?: string[];
}
const ROW_GAP = 80;
const PER_ROW = 3;
const SECOND_PER_PARENT = 1;
const GAP = 12;
const CHAR = 7.4;

function strength(lines: Line[], a: string, b: string): number {
  return lines.filter((l) => (l.from === a && l.to === b) || (l.from === b && l.to === a)).reduce((n, l) => n + (l.links || 1), 0);
}

/** Every box of a row as tall as the tallest, so the row reads as one. */
function evenRow(ids: string[], out: FocusPlaced, heightOf: HeightOf | undefined, byId: Map<string, FocusBox>, focus: string): number {
  let h = FOCUS_BOX_HEIGHT;
  for (const id of ids) {
    const at = out.boxes.get(id)!;
    if (heightOf) h = Math.max(h, Math.ceil(heightOf(byId.get(id)!, at.width, id === focus)));
  }
  for (const id of ids) out.boxes.set(id, { ...out.boxes.get(id)!, height: h });
  return h;
}

function rowOf(ids: string[], byId: Map<string, FocusBox>, y: number, out: FocusPlaced, W: number, widthOf?: (box: FocusBox) => number) {
  const n = ids.length;
  if (!n) return;
  const slot = (W - GAP * (n + 1)) / n;
  ids.forEach((id, i) => {
    const b = byId.get(id)!;
    // A wider picture gives each box more room, as a person drawing on a larger sheet would.
    const want = Math.max(widthOf ? widthOf(b) : b.name.length * CHAR + 28, W > FOCUS_WIDTH ? Math.min(220, slot) : 104);
    const width = Math.round(Math.min(slot, n === 1 ? Math.max(want, 220) : want, W > FOCUS_WIDTH ? 340 : 300));
    const centre = GAP + slot / 2 + i * (slot + GAP);
    out.boxes.set(id, { x: Math.round(centre - width / 2), y, width, height: FOCUS_BOX_HEIGHT });
  });
}

/** The viewer's own link verbs: an arrow already says one thing uses another. */
const VERBS = new Set(['calls', 'requests', 'imports', 'uses', 'uses types of', 'reads', 'writes', 'reads and writes', 'publishes', 'publishes to', 'handles', 'handles and requests', 'shares', 'sends', 'serves', 'extends', 'implements', 'connects to', 'depends on']);

/**
 * A line names only what travels on it (a method, a route, a topic, a port),
 * the first of them when several do; a bare verb or a "+N more" count says
 * nothing the arrow does not.
 */
export function lineLabel(text: string): string {
  const first = text.split('; ').map((part) => {
    const bits = part.split(' · ');
    const rest = VERBS.has(bits[0].trim()) ? bits.slice(1) : bits;
    return rest.join(' · ').replace(/\s*\+\d+( more)?$/, '').trim();
  }).find((x) => x && !/^\+\d+( more)?$/.test(x));
  return first ?? '';
}

function words(line: Line & { label?: string }): string {
  return lineLabel(line.label ?? line.reads_as ?? '');
}

export function layoutFocus(boxes: FocusBox[], lines: (Line & { label?: string })[], focus: string, options: FocusOptions = {}): FocusPlaced {
  const W = options.width ?? FOCUS_WIDTH;
  const heightOf = options.heightOf;
  const byId = new Map(boxes.map((b) => [b.id, b]));
  const out: FocusPlaced = { width: W, height: 0, boxes: new Map(), lines: [], left: [] };
  // Words that only repeat the name of a box at either end say nothing new.
  const sameAsEnd = (w: string, line: Line) => (w && (w === byId.get(line.from)?.name || w === byId.get(line.to)?.name) ? '' : w);
  if (!byId.has(focus)) {
    out.left = boxes.map((b) => b.id);
    return out;
  }
  const kept = options.kept ?? [];
  const keptAt = (id: string) => (kept.includes(id) ? kept.indexOf(id) : kept.length);
  const rank = (ids: string[], other: string) =>
    [...new Set(ids)].sort(
      (a, b) =>
        keptAt(a) - keptAt(b) ||
        (options.first?.(b) ?? 0) - (options.first?.(a) ?? 0) ||
        strength(lines, b, other) - strength(lines, a, other) ||
        byId.get(a)!.name.localeCompare(byId.get(b)!.name),
    );
  const below = rank(lines.filter((l) => l.from === focus && byId.has(l.to) && l.to !== focus).map((l) => l.to), focus);
  const aboveAll = rank(
    lines.filter((l) => l.to === focus && byId.has(l.from) && l.from !== focus && !below.includes(l.from)).map((l) => l.from),
    focus,
  );
  // In a row, the boxes of the picture's own part come first, so a frame
  // around them stays one shape.
  // Boxes a person kept keep their order.
  const own = (ids: string[]) =>
    kept.some((k) => ids.includes(k)) ? ids : [...ids.filter((id) => !byId.get(id)!.outside), ...ids.filter((id) => byId.get(id)!.outside)];
  const perRow = options.perRow ?? PER_ROW;
  const above = own(aboveAll.slice(0, perRow));
  const first = own(below.slice(0, perRow));
  const placed = new Set([focus, ...above, ...first]);
  // One more step down from each box below, so a call is followed to the
  // store or service it ends at.
  const second: { parent: string; id: string; line: Line & { label?: string } }[] = [];
  for (const parent of first) {
    let taken = 0;
    for (const l of lines) {
      if (taken >= SECOND_PER_PARENT || second.length >= perRow) break;
      if (l.from === parent && byId.has(l.to) && !placed.has(l.to) && (!options.first || options.first(l.to) > 0)) {
        second.push({ parent, id: l.to, line: l });
        placed.add(l.to);
        taken++;
      }
    }
  }
  let y = 24;
  if (above.length) {
    rowOf(above, byId, y, out, W, options.widthOf);
    y += evenRow(above, out, heightOf, byId, focus) + ROW_GAP;
  }
  rowOf([focus], byId, y, out, W, options.widthOf);
  const focusAt = out.boxes.get(focus)!;
  // With more than one box above or below, the focus spans the row, so each
  // of their lines drops straight into it with no bend.
  if (above.length > 1 || first.length > 1) out.boxes.set(focus, { ...focusAt, x: GAP, width: W - 2 * GAP });
  y += evenRow([focus], out, heightOf, byId, focus) + ROW_GAP;
  if (first.length) {
    rowOf(first, byId, y, out, W, options.widthOf);
    y += evenRow(first, out, heightOf, byId, focus) + ROW_GAP;
  }
  if (second.length) {
    // Each one sits under its parent where there is room.
    second.forEach((s, i) => {
      const p = out.boxes.get(s.parent)!;
      const b = byId.get(s.id)!;
      const width = Math.round(Math.min(Math.max(options.widthOf ? options.widthOf(b) : b.name.length * CHAR + 28, 104), (W - GAP * 4) / 3));
      let x = p.x + p.width / 2 - width / 2;
      x = Math.max(GAP, Math.min(W - GAP - width, x));
      const prev = second[i - 1] && out.boxes.get(second[i - 1].id);
      if (prev && x < prev.x + prev.width + GAP) x = prev.x + prev.width + GAP;
      out.boxes.set(s.id, { x: Math.round(x), y, width, height: FOCUS_BOX_HEIGHT });
    });
    y += evenRow(second.map((s) => s.id), out, heightOf, byId, focus) + 8;
  } else {
    y -= ROW_GAP - 8;
  }
  out.height = y;
  const down = (fromId: string, toId: string, line: Line & { label?: string }, spreadFrom: boolean) => {
    const a = out.boxes.get(fromId)!;
    const b = out.boxes.get(toId)!;
    const H = a.height;
    // Straight down wherever the two boxes share some width: at the point
    // of that shared width nearest the centre of the box that has many
    // lines spread along it. A bend only when they share none.
    const lo = Math.max(a.x, b.x) + 14;
    const hi = Math.min(a.x + a.width, b.x + b.width) - 14;
    const want = spreadFrom ? b.x + b.width / 2 : a.x + a.width / 2;
    let sx: number;
    let ex: number;
    if (lo <= hi) {
      sx = ex = Math.round(Math.max(lo, Math.min(hi, want)));
    } else {
      sx = spreadFrom ? Math.max(a.x + 14, Math.min(a.x + a.width - 14, want)) : want;
      ex = spreadFrom ? want : Math.max(b.x + 14, Math.min(b.x + b.width - 14, want));
    }
    const mid = Math.round(a.y + H + (b.y - a.y - H) / 2);
    const points =
      sx === ex
        ? [{ x: sx, y: a.y + H }, { x: ex, y: b.y }]
        : [{ x: sx, y: a.y + H }, { x: sx, y: mid }, { x: ex, y: mid }, { x: ex, y: b.y }];
    out.lines.push({ id: line.id, from: line.from, to: line.to, points, words: sameAsEnd(words(line), line), at: { x: ex + 6, y: Math.round((mid + b.y) / 2) + 4 }, room: 0 });
  };
  for (const id of above) {
    const l = lines.find((x) => x.from === id && x.to === focus)!;
    down(id, focus, l, false);
  }
  for (const id of first) {
    const l = lines.find((x) => x.from === focus && x.to === id)!;
    down(focus, id, l, true);
  }
  for (const s of second) down(s.parent, s.id, s.line, true);
  // Each line's words run right from its leg up to the next leg in the same gap.
  for (const l of out.lines) {
    const next = out.lines
      .filter((o) => o !== l && Math.abs(o.at.y - l.at.y) < 14 && o.at.x > l.at.x)
      .reduce((m, o) => Math.min(m, o.at.x - 6), W);
    l.room = Math.max(0, next - l.at.x - 6);
  }
  out.left = boxes.map((b) => b.id).filter((id) => !out.boxes.has(id));
  void focusAt;
  return out;
}

/**
 * A dashed frame around the boxes of the picture's own part (an area's
 * services): one plain rectangle holding exactly those boxes. None when an
 * outside box would fall inside it, when a line would cross its edge more
 * often than it must, or when the part's boxes skip a row.
 */
export function framePath(
  placed: FocusPlaced,
  mine: Set<string>,
  theirs: Set<string>,
): { d: string; label: { x: number; y: number; room: number } } | null {
  const rows = new Map<number, { l: number; r: number; h: number }>();
  const heightAt = new Map<number, number>();
  for (const b of placed.boxes.values()) heightAt.set(b.y, Math.max(heightAt.get(b.y) ?? 0, b.height));
  for (const [id, b] of placed.boxes) {
    if (!mine.has(id)) continue;
    const row = rows.get(b.y) ?? { l: Infinity, r: -Infinity, h: b.height };
    row.l = Math.min(row.l, b.x - 8);
    row.r = Math.max(row.r, b.x + b.width + 8);
    rows.set(b.y, row);
  }
  if (!rows.size) return null;
  const ys = [...rows.keys()].sort((a, b) => a - b);
  const allRows = [...new Set([...placed.boxes.values()].map((b) => b.y))].sort((a, b) => a - b);
  const span = allRows.slice(allRows.indexOf(ys[0]), allRows.indexOf(ys[ys.length - 1]) + 1);
  if (span.length !== ys.length) return null;
  // Each row's band: from half way up the gap above to half way down the gap below.
  const bands = ys.map((y, i) => {
    const row = rows.get(y)!;
    const top = i === 0 ? y - 22 : Math.round((ys[i - 1] + heightAt.get(ys[i - 1])! + y) / 2);
    const bottom = i === ys.length - 1 ? y + row.h + 8 : Math.round((y + row.h + ys[i + 1]) / 2);
    return { ...row, l: Math.max(1, row.l), r: Math.min(placed.width - 1, row.r), top: Math.max(1, top), bottom };
  });
  const outline = (ks: typeof bands) => {
    const right = ks.flatMap((k) => [{ x: k.r, y: k.top }, { x: k.r, y: k.bottom }]);
    const left = [...ks].reverse().flatMap((k) => [{ x: k.l, y: k.bottom }, { x: k.l, y: k.top }]);
    return [...right, ...left];
  };
  // A frame is only drawn if it adds no crossing: it holds no outside box,
  // and each line crosses its edge only as often as it must (once from a box
  // inside to one outside, never between two inside or two outside).
  const clashes = (ks: typeof bands) =>
    [...placed.boxes].some(([id, b]) => theirs.has(id) && ks.some((k) => b.x < k.r && b.x + b.width > k.l && b.y < k.bottom && b.y + b.height > k.top)) ||
    placed.lines.some((l) => edgeCrossings(l.points, outline(ks)) > (mine.has(l.from) !== mine.has(l.to) ? 1 : 0));
  // Only ever one plain rectangle: a frame stepped around rows reads as
  // more lines, so with no clean rectangle the title alone names the area.
  const wide = bands.map((k) => ({ ...k, l: Math.min(...bands.map((x) => x.l)), r: Math.max(...bands.map((x) => x.r)) }));
  if (clashes(wide)) return null;
  bands.splice(0, bands.length, ...wide);
  const right = bands.flatMap((k) => [`${k.r} ${k.top}`, `${k.r} ${k.bottom}`]);
  const left = [...bands].reverse().flatMap((k) => [`${k.l} ${k.bottom}`, `${k.l} ${k.top}`]);
  // The name sits in the top left corner, up to the first line crossing the top edge.
  const top = bands[0];
  const x = top.l + 8;
  const crossing = placed.lines
    .flatMap((l) => l.points.slice(1).map((p, i) => [l.points[i], p] as const))
    .filter(([a, b]) => a.x === b.x && Math.min(a.y, b.y) <= top.top + 16 && Math.max(a.y, b.y) >= top.top && a.x > x)
    .map(([a]) => a.x);
  const room = Math.max(0, Math.min(top.r - 8, ...crossing) - x - 6);
  return { d: `M${[...right, ...left].join(' L')} Z`, label: { x, y: top.top + 14, room } };
}

type P = { x: number; y: number };

/** How many times a drawn line crosses the edge of a closed outline. */
function edgeCrossings(points: P[], ring: P[]): number {
  const side = (a: P, b: P, c: P) => Math.sign((b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x));
  let n = 0;
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1];
    const b = points[i];
    for (let j = 0; j < ring.length; j++) {
      const c = ring[j];
      const d = ring[(j + 1) % ring.length];
      if (side(a, b, c) * side(a, b, d) < 0 && side(c, d, a) * side(c, d, b) < 0) n++;
    }
  }
  return n;
}

/**
 * A container's picture: every part of it in one frame, the selected part in
 * its top right corner, what calls the selected part in a row above it and
 * what it calls in a column to its right. Lines run only to and from the
 * selected part, through the gaps beside the frame, so none crosses a box.
 * On a narrow screen there is no room for the column: use layoutFocus.
 */
export function layoutContainer(boxes: FocusBox[], lines: (Line & { label?: string })[], focus: string, options: FocusOptions & { most?: number } = {}): FocusPlaced & { frame?: { x: number; y: number; width: number; height: number } } {
  const W = options.width ?? FOCUS_WIDTH;
  const byId = new Map(boxes.map((b) => [b.id, b]));
  const out: FocusPlaced & { frame?: { x: number; y: number; width: number; height: number } } = { width: W, height: 0, boxes: new Map(), lines: [], left: [] };
  if (!byId.has(focus)) {
    out.left = boxes.map((b) => b.id);
    return out;
  }
  const sameAsEnd = (w: string, line: Line) => (w && (w === byId.get(line.from)?.name || w === byId.get(line.to)?.name) ? '' : w);
  const weight = (id: string) => lines.filter((l) => l.from === id || l.to === id).reduce((n, l) => n + (l.links || 1), 0);
  const most = options.most ?? 9;
  const inner = [focus, ...boxes.filter((b) => !b.outside && b.id !== focus).map((b) => b.id).sort((a, b) => weight(b) - weight(a) || byId.get(a)!.name.localeCompare(byId.get(b)!.name))].slice(0, most);
  const outsideOf = (ids: string[]) => [...new Set(ids)].filter((id) => byId.get(id)?.outside).slice(0, 4);
  const above = outsideOf(lines.filter((l) => l.to === focus && l.from !== focus).map((l) => l.from));
  const right = outsideOf(lines.filter((l) => l.from === focus && l.to !== focus).map((l) => l.to).filter((id) => !above.includes(id)));
  const rightW = right.length ? Math.min(260, Math.round(W * 0.26)) : 0;
  const lane = right.length ? 56 : 0;
  const frameW = W - rightW - lane - 2 * GAP;
  const cols = 3;
  const cellW = Math.floor((frameW - 16 - GAP * (cols - 1)) / cols);
  const heightOf = (id: string, w: number) => Math.max(FOCUS_BOX_HEIGHT, options.heightOf ? Math.ceil(options.heightOf(byId.get(id)!, w, id === focus)) : FOCUS_BOX_HEIGHT);
  let y = 24;
  // The callers, over the selected part's column.
  const fx = GAP + 8 + (cols - 1) * (cellW + GAP);
  if (above.length) {
    const w = Math.min(cellW, Math.floor((frameW - GAP * (above.length - 1)) / above.length));
    const total = above.length * w + (above.length - 1) * GAP;
    const start = Math.max(GAP, Math.min(fx + cellW - total, fx + cellW / 2 - total / 2));
    const h = Math.max(...above.map((id) => heightOf(id, w)));
    above.forEach((id, i) => out.boxes.set(id, { x: Math.round(start + i * (w + GAP)), y, width: w, height: h }));
    y += h + ROW_GAP;
  }
  // The frame: the selected part last in the first row, the rest in reading order.
  const frameTop = y;
  y += 26;
  const order = [...inner.slice(1, cols), focus, ...inner.slice(cols)];
  for (let r = 0; r * cols < order.length; r++) {
    const row = order.slice(r * cols, r * cols + cols);
    const h = Math.max(...row.map((id) => heightOf(id, cellW)));
    row.forEach((id, i) => {
      const col = r === 0 ? (id === focus ? cols - 1 : i) : i;
      out.boxes.set(id, { x: GAP + 8 + col * (cellW + GAP), y, width: cellW, height: h });
    });
    y += h + GAP;
  }
  out.frame = { x: GAP, y: frameTop, width: frameW, height: y - frameTop + 4 };
  y = out.frame.y + out.frame.height;
  const f = out.boxes.get(focus)!;
  // What it calls: a column right of the frame, starting level with it.
  let ry = f.y;
  const rx = W - GAP - rightW;
  for (const id of right) {
    const h = heightOf(id, rightW);
    out.boxes.set(id, { x: rx, y: ry, width: rightW, height: h });
    ry += h + GAP * 2;
  }
  out.height = Math.max(y, ry) + 8;
  // Each caller's line ends at its own point along the selected part's top,
  // in the callers' order, so no two lines share a leg.
  above.forEach((id, i) => {
    const l = lines.find((x) => x.from === id && x.to === focus)!;
    const a = out.boxes.get(id)!;
    const sx = Math.round(a.x + a.width / 2);
    const slot = Math.round(f.x + ((i + 1) * f.width) / (above.length + 1));
    const ex = a.x + a.width > f.x + 14 && a.x < f.x + f.width - 14 && above.length === 1 ? Math.round(Math.max(f.x + 14, Math.min(f.x + f.width - 14, sx))) : slot;
    const mid = Math.round(frameTop - ROW_GAP / 2 + 10 - i * 10);
    const points = sx === ex ? [{ x: sx, y: a.y + a.height }, { x: ex, y: f.y }] : [{ x: sx, y: a.y + a.height }, { x: sx, y: mid }, { x: ex, y: mid }, { x: ex, y: f.y }];
    out.lines.push({ id: l.id, from: l.from, to: l.to, points, words: sameAsEnd(words(l), l), at: { x: ex + 6, y: Math.round((frameTop + mid) / 2) + 4 }, room: 160 });
  });
  const gx = Math.round(GAP + frameW + lane / 2);
  for (const id of right) {
    const l = lines.find((x) => x.from === focus && x.to === id)!;
    const b = out.boxes.get(id)!;
    const sy = Math.round(f.y + f.height / 2);
    const ey = Math.round(b.y + b.height / 2);
    const points = sy === ey ? [{ x: f.x + f.width, y: sy }, { x: b.x, y: ey }] : [{ x: f.x + f.width, y: sy }, { x: gx, y: sy }, { x: gx, y: ey }, { x: b.x, y: ey }];
    out.lines.push({ id: l.id, from: l.from, to: l.to, points, words: '', at: { x: b.x, y: ey - b.height / 2 - 6 }, room: rightW });
  }
  out.left = boxes.map((b) => b.id).filter((id) => !out.boxes.has(id));
  return out;
}

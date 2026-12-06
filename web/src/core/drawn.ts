import type { ELK, ElkNode } from 'elkjs/lib/elk-api';
import { LAYER_ORDER, type Box, type Layer, type Line } from './view';

/**
 * Drawing a view the way people draw one (docs/viewer-levels.md): boxes in
 * fixed layers from the clients down to the data, few boxes per picture, and
 * the rest one step away. Used by the side panel at every level, so the same
 * rules hold whether it shows the whole system or one folder.
 */

/** The most boxes a side-panel picture shows before folding the rest. */
export const PANEL_MAX = 9;

export interface Folded<B extends Box, L extends Line> {
  boxes: B[];
  lines: L[];
  /** Boxes left out of the picture, listed under it. */
  more: B[];
}

/**
 * Progressive disclosure: with more than ``max`` boxes, keep the focus and
 * the boxes one line away from it; list the rest. Without a focus, keep the
 * boxes with the most lines. ``expanded`` boxes are always kept.
 */
export function foldAround<B extends Box, L extends Line>(
  boxes: B[],
  lines: L[],
  focus: string | null,
  expanded: Set<string> = new Set(),
  max = PANEL_MAX,
  pinned: Set<string> = new Set(),
): Folded<B, L> {
  if (boxes.length <= max) return { boxes, lines, more: [] };
  const keep = new Set([...expanded, ...pinned]);
  if (focus && boxes.some((b) => b.id === focus)) {
    keep.add(focus);
    const near = new Map<string, number>();
    for (const l of lines) {
      const other = l.from === focus ? l.to : l.to === focus ? l.from : null;
      if (other) near.set(other, (near.get(other) ?? 0) + l.links);
    }
    // The strongest neighbours first, so a busy box still fits one picture.
    const ranked = [...near].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
    for (const [id] of ranked) {
      if (keep.size >= Math.max(max, expanded.size + 1)) break;
      keep.add(id);
    }
    // A focus with no lines of its own: show it among the busiest boxes,
    // so the picture still says where it sits.
    if (!near.size) fillBusiest(boxes, lines, keep, max);
  } else {
    fillBusiest(boxes, lines, keep, max);
  }
  // Around a focus the picture is the focus and its hops: lines between two
  // neighbours are left out (they are one click away, on that neighbour).
  const star = !!focus && keep.has(focus) && lines.some((l) => l.from === focus || l.to === focus);
  const centre = (id: string) => id === focus || expanded.has(id);
  return {
    boxes: boxes.filter((b) => keep.has(b.id)),
    lines: lines.filter(
      (l) => keep.has(l.from) && keep.has(l.to) && (!star || centre(l.from) || centre(l.to)),
    ),
    more: boxes.filter((b) => !keep.has(b.id)),
  };
}

function fillBusiest(boxes: Box[], lines: Line[], keep: Set<string>, max: number) {
  const degree = new Map<string, number>();
  for (const l of lines) {
    degree.set(l.from, (degree.get(l.from) ?? 0) + 1);
    degree.set(l.to, (degree.get(l.to) ?? 0) + 1);
  }
  const ranked = [...boxes].sort(
    (a, b) => (degree.get(b.id) ?? 0) - (degree.get(a.id) ?? 0) || a.id.localeCompare(b.id),
  );
  for (const b of ranked) {
    if (keep.size >= max) break;
    keep.add(b.id);
  }
}

export const DRAWN_HEIGHT = 44;
const CHAR = 6.9;

/** The second line of a drawn box. */
const KIND_WORDS: Record<string, string> = {
  node_package: 'JavaScript package',
  go_module: 'Go module',
  python_project: 'Python project',
  python_package: 'Python package',
  compose_service: 'container',
  k8s_workload: 'Kubernetes workload',
  k8s_service: 'Kubernetes service',
};

/** What a box does, in a few plain words: the first part of its role. */
function roleWords(role: string): string {
  if (role.startsWith('runs an image')) return 'ready-made image';
  if (role.startsWith('builds from')) return role.split(';')[0];
  if (role.startsWith('linked at run time')) return '';
  return role
    .split(';')[0]
    .replace('HTTP routes', 'API routes')
    .replace('HTTP route', 'API route')
    .replace('message destinations', 'message topics')
    .replace('message destination', 'message topic');
}

export function drawnMeta(box: Box & { role?: string; role_known?: boolean; runs_as?: { name: string; kind: string }[]; members?: string[]; part_names?: string[]; area_name?: string; outside?: boolean }): string {
  if (box.members) {
    // An area says which parts it holds, busiest first.
    const names = box.part_names ?? [];
    if (names.length > 1) return names.length > 3 ? `${names.slice(0, 3).join(', ')} +${names.length - 3}` : names.join(', ');
    // A declared area (an owner, a namespace) of one part names that part.
    if (names.length === 1 && names[0] !== box.name) return names[0];
    return `${box.members.length} part${box.members.length === 1 ? '' : 's'}`;
  }
  if (box.outside && box.area_name) return `in ${box.area_name}`;
  const does = box.role ? roleWords(box.role) : '';
  if (does) return does;
  if (box.runs_as?.length) {
    const names = [...new Set(box.runs_as.map((u) => u.name))].filter((n) => n !== box.name);
    const kinds = [...new Set(box.runs_as.map((u) => KIND_WORDS[u.kind] ?? u.kind.replace(/_/g, ' ')))];
    return names.length ? `runs as ${names.join(', ')}` : `runs as ${kinds.join(', ')}`;
  }
  if (box.kind === 'folder') return box.files ? `folder · ${box.files} file${box.files === 1 ? '' : 's'}` : 'folder';
  return KIND_WORDS[box.kind] ?? box.kind.replace(/_/g, ' ');
}

function clip(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}

/** Longest name a narrow-panel box shows before cutting it. */
export const NAME_MAX = 18;
export const META_MAX = 24;

export function drawnWidth(box: Box, meta?: string, wide = false): number {
  const name = clip(box.name, wide ? STAR_NAME_MAX : NAME_MAX).length * (CHAR + 0.6);
  const second = clip(meta ?? drawnMeta(box), wide ? STAR_META_MAX : META_MAX).length * (CHAR - 0.8);
  return Math.round(Math.min(wide ? 290 : 136, Math.max(84, Math.max(name, second) + 18)));
}

/** In a one-column picture a box can take most of the panel's width. */
export const STAR_NAME_MAX = 34;
export const STAR_META_MAX = 44;

/** Wider than this, a picture with a focus is drawn as one column instead. */
export const PANEL_WIDTH = 460;

/** Boxes side by side in one row of a layer; more wrap to the next row. */
export const PER_ROW = 3;

const WORD = 5.7;
const WORD_LINE = 12;
const WORDS_MAX = 28;

/**
 * A line's words broken for a narrow panel: one row per thing that flows
 * (``calls 3 gRPC methods``), the verb on its own row when the rest is
 * long, a long contract name cut from the front so its own name shows, and
 * at most three rows.
 */
export function lineWords(label: string): string[] {
  const parts = label.split('; ').filter(Boolean);
  const rows: string[] = [];
  for (const part of parts) {
    const [verb, ...rest] = part.split(' · ');
    const what = rest.join(' · ');
    if (!what) rows.push(verb);
    else if (verb.length + what.length + 1 <= WORDS_MAX) rows.push(`${verb} ${what}`);
    else rows.push(verb, what.length <= WORDS_MAX ? what : `…${what.slice(what.length - WORDS_MAX + 1)}`);
  }
  if (rows.length <= 3) return rows;
  return [...rows.slice(0, 2), `+${rows.length - 2} more`];
}

export interface DrawnPlaced {
  boxes: Map<string, { x: number; y: number; width: number; height: number }>;
  routes: Map<string, { x: number; y: number }[]>;
  /** Where each line's words go. */
  labels: Map<string, { x: number; y: number; anchor: 'start' | 'middle'; rows: string[] }>;
  /** Lines between other boxes left out of a one-column picture. */
  hidden?: number;
  /** One box per row: names and words may run longer. */
  wide?: boolean;
  /** Words of a line to the focus, shown on the box at its other end. */
  boxWords: Map<string, string>;
  /** The vertical extent of each layer drawn, top to bottom. */
  bands: { layer: Layer; top: number; bottom: number }[];
  width: number;
  height: number;
}

/** Left margin for the layer names. */
export const GUTTER = 22;

/**
 * Lay out top to bottom. Boxes with a layer are held to it (ELK's
 * partitioning), so clients sit above entry points above services, whatever
 * the lines say. The same input always gives the same picture.
 */
export async function layoutDrawn(
  elk: ELK,
  boxes: (Box & { layer?: Layer })[],
  lines: Line[],
  focus: string | null = null,
): Promise<DrawnPlaced> {
  const layered = boxes.some((b) => b.layer);
  // A line to the focus says its words on the box at its other end, so the
  // picture keeps the width of its boxes and no words cross a line.
  const boxWords = new Map<string, string>();
  const labelled = new Set<string>();
  for (const l of lines) {
    const other = l.from === focus ? l.to : l.to === focus ? l.from : null;
    const words = lineWords((l as Line & { label?: string }).label ?? l.reads_as ?? '');
    if (other && focus && words.length && !boxWords.has(other)) {
      boxWords.set(other, `${l.from === focus ? '↓' : '↑'} ${words.length > 1 && words[0].length < 10 ? `${words[0]} ${words[1]}` : words[0]}`);
    } else if (words.length) labelled.add(l.id);
  }
  // Rows of at most PER_ROW boxes per layer, in the order given, focus first.
  const rowOf = new Map<string, number>();
  const seen = new Map<Layer, number>();
  const ordered = [...boxes].sort((a, b) => (a.id === focus ? -1 : b.id === focus ? 1 : 0));
  for (const b of ordered) {
    if (!b.layer) continue;
    const n = seen.get(b.layer) ?? 0;
    seen.set(b.layer, n + 1);
    rowOf.set(b.id, LAYER_ORDER.indexOf(b.layer) * 10 + Math.floor(n / PER_ROW));
  }
  const graph: ElkNode = {
    id: 'root',
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': 'DOWN',
      'elk.edgeRouting': 'ORTHOGONAL',
      'elk.spacing.nodeNode': '18',
      'elk.layered.spacing.nodeNodeBetweenLayers': '46',
      'elk.layered.spacing.edgeNodeBetweenLayers': '16',
      'elk.layered.spacing.edgeEdgeBetweenLayers': '8',
      'elk.layered.crossingMinimization.strategy': 'LAYER_SWEEP',
      'elk.layered.considerModelOrder.strategy': 'NODES_AND_EDGES',
      'elk.separateConnectedComponents': 'false',
      'elk.partitioning.activate': layered ? 'true' : 'false',
      'elk.randomSeed': '1',
      'elk.edgeLabels.placement': 'CENTER',
      'elk.layered.edgeLabels.centerLabelPlacementStrategy': 'MEDIAN_LAYER',
      'elk.padding': '[top=8,left=8,bottom=8,right=8]',
    },
    children: ordered.map((b) => ({
      id: b.id,
      width: drawnWidth(b, boxWords.get(b.id)),
      height: DRAWN_HEIGHT,
      ...(b.layer ? { layoutOptions: { 'elk.partitioning.partition': String(rowOf.get(b.id)) } } : {}),
    })),
    edges: lines.map((l) => {
      const rows = lineWords((l as Line & { label?: string }).label ?? l.reads_as ?? '');
      const width = Math.max(...rows.map((r) => r.length), 1) * WORD + 4;
      return {
        id: l.id,
        sources: [l.from],
        targets: [l.to],
        labels: rows.length && labelled.has(l.id) ? [{ id: `${l.id}#words`, text: rows.join('\n'), width, height: rows.length * WORD_LINE }] : [],
      };
    }),
  };
  const placed = await elk.layout(graph);
  const shift = layered ? GUTTER : 0;
  const out: DrawnPlaced = {
    boxes: new Map(),
    routes: new Map(),
    labels: new Map(),
    boxWords,
    bands: [],
    width: (placed.width ?? 0) + shift,
    height: placed.height ?? 0,
  };
  for (const c of placed.children ?? []) {
    out.boxes.set(c.id, { x: (c.x ?? 0) + shift, y: c.y ?? 0, width: c.width ?? 0, height: c.height ?? 0 });
  }
  for (const e of placed.edges ?? []) {
    const s = e.sections?.[0];
    if (!s) continue;
    const points = [s.startPoint, ...(s.bendPoints ?? []), s.endPoint].map((p) => ({ x: p.x + shift, y: p.y }));
    out.routes.set(e.id, points);
    const rows = (e.labels?.[0]?.text ?? '').split('\n').filter(Boolean);
    const lab = e.labels?.[0];
    if (!rows.length) continue;
    if (lab && lab.x !== undefined && lab.y !== undefined) {
      out.labels.set(e.id, { x: lab.x + shift + 2, y: lab.y + 9, anchor: 'start', rows });
    } else {
      out.labels.set(e.id, { ...labelAt(points), rows });
    }
  }
  if (layered) {
    const byLayer = new Map<Layer, { top: number; bottom: number }>();
    for (const b of boxes) {
      const at = out.boxes.get(b.id);
      if (!at || !b.layer) continue;
      const r = byLayer.get(b.layer) ?? { top: Infinity, bottom: -Infinity };
      r.top = Math.min(r.top, at.y);
      r.bottom = Math.max(r.bottom, at.y + at.height);
      byLayer.set(b.layer, r);
    }
    const bands = LAYER_ORDER.filter((l) => byLayer.has(l)).map((layer) => ({ layer, ...byLayer.get(layer)! }));
    // Bands meet halfway between their boxes, so they tile the picture.
    for (let i = 0; i < bands.length; i++) {
      const top = i === 0 ? 0 : (bands[i - 1].bottom + bands[i].top) / 2;
      const bottom = i === bands.length - 1 ? out.height : (bands[i].bottom + bands[i + 1].top) / 2;
      out.bands.push({ layer: bands[i].layer, top, bottom });
    }
  }
  return out;
}

/**
 * The picture around one focus, for a narrow panel: every box in its layer
 * band, one box per row, the focus first in its band and its hops indented
 * beneath (or above) it, joined to it by one trunk. Every line touches the
 * focus, so nothing crosses, and the words of each line sit on the box at
 * its other end. Returns null when a line does not touch the focus.
 */
export function layoutStar(
  boxes: (Box & { layer?: Layer })[],
  lines: Line[],
  focus: string,
): DrawnPlaced | null {
  if (!boxes.some((b) => b.id === focus) || lines.some((l) => l.from !== focus && l.to !== focus)) return null;
  const boxWords = new Map<string, string>();
  for (const l of lines) {
    const other = l.from === focus ? l.to : l.from;
    const words = lineWords((l as Line & { label?: string }).label ?? l.reads_as ?? '');
    if (words.length && !boxWords.has(other)) {
      boxWords.set(other, words.length > 1 && words[0].length < 10 ? `${words[0]} ${words[1]}` : words[0]);
    }
  }
  const layered = boxes.some((b) => b.layer);
  const rank = (b: Box & { layer?: Layer }) => (b.layer ? LAYER_ORDER.indexOf(b.layer) : LAYER_ORDER.length);
  const ordered = [...boxes].sort(
    (a, b) => rank(a) - rank(b) || (a.id === focus ? -1 : b.id === focus ? 1 : 0) || a.name.localeCompare(b.name),
  );
  const width = Math.max(...ordered.map((b) => drawnWidth(b, boxWords.get(b.id), true)));
  const left = (layered ? GUTTER : 0) + 8;
  const trunk = left + 12;
  const indent = trunk + 14;
  const out: DrawnPlaced = {
    boxes: new Map(),
    routes: new Map(),
    labels: new Map(),
    boxWords,
    wide: true,
    bands: [],
    width: indent + width + 8,
    height: 0,
  };
  const ROW = DRAWN_HEIGHT + 12;
  const BAND_GAP = 10;
  let y = 8;
  let last: Layer | undefined;
  const byLayer = new Map<Layer, { top: number; bottom: number }>();
  for (const b of ordered) {
    if (last !== undefined && b.layer !== last) y += BAND_GAP;
    last = b.layer;
    out.boxes.set(b.id, { x: b.id === focus ? left : indent, y, width, height: DRAWN_HEIGHT });
    if (b.layer) {
      const r = byLayer.get(b.layer) ?? { top: y, bottom: y };
      r.bottom = y + DRAWN_HEIGHT;
      byLayer.set(b.layer, r);
    }
    y += ROW;
  }
  out.height = y - 12 + 8;
  const at = out.boxes.get(focus)!;
  for (const l of lines) {
    const other = l.from === focus ? l.to : l.from;
    const o = out.boxes.get(other);
    if (!o) continue;
    const mid = o.y + DRAWN_HEIGHT / 2;
    const start = { x: trunk, y: mid < at.y ? at.y : at.y + DRAWN_HEIGHT };
    const path = [start, { x: trunk, y: mid }, { x: o.x, y: mid }];
    out.routes.set(l.id, l.from === focus ? path : [...path].reverse());
  }
  const bands = LAYER_ORDER.filter((l) => byLayer.has(l)).map((layer) => ({ layer, ...byLayer.get(layer)! }));
  for (let i = 0; i < bands.length; i++) {
    const top = i === 0 ? 0 : (bands[i - 1].bottom + bands[i].top) / 2;
    const bottom = i === bands.length - 1 ? out.height : (bands[i].bottom + bands[i + 1].top) / 2;
    out.bands.push({ layer: bands[i].layer, top, bottom });
  }
  return out;
}

/** The words of a line sit beside its longest stretch. */
function labelAt(points: { x: number; y: number }[]): { x: number; y: number; anchor: 'start' | 'middle' } {
  let best = 0;
  let at = 0;
  for (let i = 1; i < points.length; i++) {
    const d = Math.abs(points[i].x - points[i - 1].x) + Math.abs(points[i].y - points[i - 1].y);
    if (d > best) {
      best = d;
      at = i;
    }
  }
  const a = points[at - 1] ?? points[0];
  const b = points[at] ?? points[0];
  if (Math.abs(a.x - b.x) < 1) return { x: a.x + 5, y: (a.y + b.y) / 2 + 4, anchor: 'start' };
  return { x: (a.x + b.x) / 2, y: a.y - 4, anchor: 'middle' };
}

/** How many times two lines of a placed picture cross: a measure of how readable it is. */
export function crossings(placed: { routes: Map<string, { x: number; y: number }[]> }): number {
  const segments: { a: { x: number; y: number }; b: { x: number; y: number }; line: string }[] = [];
  for (const [line, points] of placed.routes) {
    for (let i = 1; i < points.length; i++) segments.push({ a: points[i - 1], b: points[i], line });
  }
  let count = 0;
  for (let i = 0; i < segments.length; i++) {
    for (let j = i + 1; j < segments.length; j++) {
      const s = segments[i];
      const t = segments[j];
      if (s.line === t.line) continue;
      if (properCross(s.a, s.b, t.a, t.b)) count++;
    }
  }
  return count;
}

function properCross(
  p1: { x: number; y: number },
  p2: { x: number; y: number },
  p3: { x: number; y: number },
  p4: { x: number; y: number },
): boolean {
  const d = (a: typeof p1, b: typeof p1, c: typeof p1) => (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
  const d1 = d(p3, p4, p1);
  const d2 = d(p3, p4, p2);
  const d3 = d(p1, p2, p3);
  const d4 = d(p1, p2, p4);
  return d1 * d2 < 0 && d3 * d4 < 0;
}

/** An SVG path through a route's points. */
export function routePath(points: { x: number; y: number }[]): string {
  return points.map((p, i) => `${i ? 'L' : 'M'}${p.x} ${p.y}`).join(' ');
}

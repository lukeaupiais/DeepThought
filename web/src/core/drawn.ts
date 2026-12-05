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
): Folded<B, L> {
  if (boxes.length <= max) return { boxes, lines, more: [] };
  const keep = new Set(expanded);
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
  } else {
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
  return {
    boxes: boxes.filter((b) => keep.has(b.id)),
    lines: lines.filter((l) => keep.has(l.from) && keep.has(l.to)),
    more: boxes.filter((b) => !keep.has(b.id)),
  };
}

export const DRAWN_HEIGHT = 44;
const CHAR = 6.9;

/** The second line of a drawn box. */
export function drawnMeta(box: Box & { role?: string; runs_as?: { name: string }[]; members?: string[]; area_name?: string; outside?: boolean }): string {
  if (box.members) return `${box.members.length} part${box.members.length === 1 ? '' : 's'}`;
  if (box.outside && box.area_name) return `in ${box.area_name}`;
  if (box.runs_as?.length) return `runs as ${box.runs_as.map((u) => u.name).join(', ')}`;
  if (box.kind === 'folder') return `folder · ${box.files} file${box.files === 1 ? '' : 's'}`;
  return box.kind.replace(/_/g, ' ');
}

function clip(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}

export function drawnWidth(box: Box): number {
  const name = clip(box.name, 30).length * (CHAR + 0.6);
  const meta = clip(drawnMeta(box), 34).length * (CHAR - 0.8);
  return Math.round(Math.min(230, Math.max(96, Math.max(name, meta) + 22)));
}

export interface DrawnPlaced {
  boxes: Map<string, { x: number; y: number; width: number; height: number }>;
  routes: Map<string, { x: number; y: number }[]>;
  /** Where each line's words go. */
  labels: Map<string, { x: number; y: number; anchor: 'start' | 'middle' }>;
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
): Promise<DrawnPlaced> {
  const layered = boxes.some((b) => b.layer);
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
      'elk.padding': '[top=8,left=8,bottom=8,right=8]',
    },
    children: boxes.map((b) => ({
      id: b.id,
      width: drawnWidth(b),
      height: DRAWN_HEIGHT,
      ...(b.layer ? { layoutOptions: { 'elk.partitioning.partition': String(LAYER_ORDER.indexOf(b.layer)) } } : {}),
    })),
    edges: lines.map((l) => ({ id: l.id, sources: [l.from], targets: [l.to] })),
  };
  const placed = await elk.layout(graph);
  const shift = layered ? GUTTER : 0;
  const out: DrawnPlaced = {
    boxes: new Map(),
    routes: new Map(),
    labels: new Map(),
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
    out.labels.set(e.id, labelAt(points));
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

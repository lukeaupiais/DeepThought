import type { ELK, ElkNode } from 'elkjs/lib/elk-api';
import { boxLabel, boxMeta, type Box, type Line } from './view';

type Drawn = { boxes: Box[]; lines: Line[] };

export interface Filters {
  /** Line kinds shown (REQUIRES, USES_CONTRACT_OF, ...). */
  kinds: Set<string>;
  /** Evidence types shown: a line shows when any of its links has one. */
  evidence: Set<string>;
  /** Show boxes that no shown line touches. */
  unlinked: boolean;
}

export function defaultFilters(map: Drawn): Filters {
  return {
    kinds: new Set(map.lines.map((l) => l.kind)),
    evidence: new Set(map.lines.flatMap((l) => Object.keys(l.evidence_counts))),
    // A large system reads better without its unlinked packages at first.
    unlinked: map.boxes.length <= 40,
  };
}

/** The boxes and lines the filters keep, in the view's own order. */
export function visible(map: Drawn, filters: Filters): { boxes: Box[]; lines: Line[] } {
  const lines = map.lines.filter(
    (l) =>
      filters.kinds.has(l.kind) &&
      Object.keys(l.evidence_counts).some((e) => filters.evidence.has(e)),
  );
  const linked = new Set(lines.flatMap((l) => [l.from, l.to]));
  const boxes = map.boxes.filter((b) => filters.unlinked || linked.has(b.id));
  const kept = new Set(boxes.map((b) => b.id));
  return { boxes, lines: lines.filter((l) => kept.has(l.from) && kept.has(l.to)) };
}

export const BOX_HEIGHT = 64;

/** A box wide enough for its name (13px semibold) and its kind line. */
export function boxWidth(box: Box): number {
  const manifest = box.shared_name ? (box.manifest ?? '').length * 6.4 : 0;
  const longest = Math.max(boxLabel(box).length * 7.6, boxMeta(box).length * 6.4, manifest);
  return Math.round(Math.min(340, Math.max(150, longest + 32)));
}

export interface Placed {
  boxes: Map<string, { x: number; y: number; width: number; height: number }>;
  /** Each line's route: start, bends, end. */
  routes: Map<string, { x: number; y: number }[]>;
  width: number;
  height: number;
}

/**
 * Lay the boxes out in layers with right-angle lines. The same view and
 * filters always give the same picture: ELK's layered algorithm is
 * deterministic and the input keeps the view's order.
 */
export async function layout(elk: ELK, boxes: Box[], lines: Line[]): Promise<Placed> {
  const graph: ElkNode = {
    id: 'root',
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': 'DOWN',
      'elk.edgeRouting': 'ORTHOGONAL',
      'elk.spacing.nodeNode': '32',
      'elk.layered.spacing.nodeNodeBetweenLayers': '64',
      'elk.layered.spacing.edgeNodeBetweenLayers': '24',
      'elk.separateConnectedComponents': 'true',
      'elk.layered.considerModelOrder.strategy': 'NODES_AND_EDGES',
      'elk.randomSeed': '1',
    },
    children: boxes.map((b) => ({
      id: b.id,
      width: boxWidth(b),
      height: b.shared_name ? BOX_HEIGHT + 16 : BOX_HEIGHT,
    })),
    edges: lines.map((l) => ({ id: l.id, sources: [l.from], targets: [l.to] })),
  };
  const placed = await elk.layout(graph);
  const result: Placed = {
    boxes: new Map(),
    routes: new Map(),
    width: placed.width ?? 0,
    height: placed.height ?? 0,
  };
  for (const child of placed.children ?? []) {
    result.boxes.set(child.id, {
      x: child.x ?? 0,
      y: child.y ?? 0,
      width: child.width ?? 0,
      height: child.height ?? 0,
    });
  }
  for (const edge of placed.edges ?? []) {
    const section = edge.sections?.[0];
    if (section) {
      result.routes.set(edge.id, [section.startPoint, ...(section.bendPoints ?? []), section.endPoint]);
    }
  }
  return result;
}

/** An SVG path through a route's points. */
export function routePath(points: { x: number; y: number }[]): string {
  return points.map((p, i) => `${i ? 'L' : 'M'}${p.x} ${p.y}`).join(' ');
}

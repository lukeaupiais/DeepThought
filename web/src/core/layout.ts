import type { ELK, ElkNode } from 'elkjs/lib/elk-api';
import { badgeTexts, boxLabel, boxMeta, type Box, type Line, type Marks } from './view';

type Drawn = { boxes: Box[]; lines: Line[] };

export interface Filters {
  /** Line kinds shown (REQUIRES, USES_CONTRACT_OF, ...). */
  kinds: Set<string>;
  /** Evidence types shown: a line shows when any of its links has one. */
  evidence: Set<string>;
  /** Show boxes that no shown line touches. */
  unlinked: boolean;
  /** Data-flow view: the contract kinds shown, and whether only contracts more than one component touches. */
  contractKinds: Set<string>;
  onlyShared: boolean;
}

export function defaultFilters(map: Drawn): Filters {
  return {
    kinds: new Set(map.lines.map((l) => l.kind)),
    evidence: new Set(map.lines.flatMap((l) => Object.keys(l.evidence_counts))),
    // A large system reads better without its unlinked packages at first.
    unlinked: map.boxes.length <= 40,
    contractKinds: dataKinds(map),
    onlyShared: false,
  };
}

/** The boxes and lines the filters keep, in the view's own order. */
/** Line kinds that carry a call rather than data: the service map already draws them. */
const CALL_KINDS = new Set(['REQUESTS', 'HANDLES']);

/**
 * The contract kinds a data-flow view starts with: every kind some data
 * reaches (written, read, published, consumed, defined). Kinds only ever
 * requested or handled, such as routes, start hidden when there are others,
 * because calls are what the service map shows and they crowd out the data.
 */
function dataKinds(map: Drawn): Set<string> {
  const contracts = new Map(map.boxes.filter((b) => b.components !== undefined).map((b) => [b.id, b.kind]));
  const all = new Set(contracts.values());
  const data = new Set<string>();
  for (const l of map.lines) {
    if (CALL_KINDS.has(l.kind)) continue;
    for (const end of [l.from, l.to]) {
      const kind = contracts.get(end);
      if (kind) data.add(kind);
    }
  }
  return data.size ? data : all;
}

export function visible(map: Drawn, filters: Filters): { boxes: Box[]; lines: Line[] } {
  const lines = map.lines.filter(
    (l) =>
      filters.kinds.has(l.kind) &&
      Object.keys(l.evidence_counts).some((e) => filters.evidence.has(e)),
  );
  const dropped = new Set(
    map.boxes
      .filter(
        (b) =>
          b.components !== undefined &&
          (!filters.contractKinds.has(b.kind) || (filters.onlyShared && !b.shared)),
      )
      .map((b) => b.id),
  );
  const keptLines = lines.filter((l) => !dropped.has(l.from) && !dropped.has(l.to));
  const linked = new Set(keptLines.flatMap((l) => [l.from, l.to]));
  const boxes = map.boxes.filter((b) => !dropped.has(b.id) && (filters.unlinked || linked.has(b.id)));
  const kept = new Set(boxes.map((b) => b.id));
  return { boxes, lines: keptLines.filter((l) => kept.has(l.from) && kept.has(l.to)) };
}

export const BOX_HEIGHT = 64;

/** A box wide enough for its name (13px semibold) and its kind line. */
export function boxWidth(box: Box): number {
  const manifest = box.shared_name ? (box.manifest ?? '').length * 6.4 : 0;
  const longest = Math.max(boxLabel(box).length * 7.6, boxMeta(box).length * 6.4, manifest);
  return Math.round(Math.min(340, Math.max(150, longest + 32)));
}

function badgesWidth(marks?: Marks[string]): number {
  if (!marks) return 0;
  const words = badgeTexts(marks).map((b) => b.text);
  return Math.min(340, words.reduce((n, w) => n + w.length * 6 + 16, 24));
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
export async function layout(elk: ELK, boxes: Box[], lines: Line[], marks?: Marks): Promise<Placed> {
  const down = await layoutOnce(elk, boxes, lines, marks, 'DOWN');
  // Many boxes in few layers (one deploy file starting twenty services)
  // make a strip too wide to read. Then layers run left to right instead,
  // when that is nearer the shape of a screen.
  if (boxes.length > 12 && down.width > 2.5 * down.height) {
    const right = await layoutOnce(elk, boxes, lines, marks, 'RIGHT');
    const off = (p: Placed) => Math.abs(Math.log(p.width / Math.max(1, p.height) / SCREEN_SHAPE));
    if (off(right) < off(down)) return right;
  }
  return down;
}

/** The width-to-height ratio of the screen a map is usually read on. */
const SCREEN_SHAPE = 1.6;

async function layoutOnce(
  elk: ELK,
  boxes: Box[],
  lines: Line[],
  marks: Marks | undefined,
  direction: 'DOWN' | 'RIGHT',
): Promise<Placed> {
  const graph: ElkNode = {
    id: 'root',
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': direction,
      'elk.edgeRouting': 'ORTHOGONAL',
      'elk.spacing.nodeNode': '32',
      'elk.layered.spacing.nodeNodeBetweenLayers': direction === 'DOWN' ? '64' : '96',
      'elk.layered.spacing.edgeNodeBetweenLayers': '24',
      'elk.separateConnectedComponents': 'true',
      'elk.layered.considerModelOrder.strategy': 'NODES_AND_EDGES',
      'elk.randomSeed': '1',
    },
    children: boxes.map((b) => ({
      id: b.id,
      width: Math.max(boxWidth(b), badgesWidth(marks?.[b.id])),
      height: BOX_HEIGHT + (b.shared_name ? 16 : 0) + (marks?.[b.id] ? 20 : 0),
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

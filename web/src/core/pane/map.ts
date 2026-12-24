import type { ELK, ElkNode } from 'elkjs/lib/elk-api';

/** One change a plan makes to a part or a table. */
export interface PaneChange {
  name: string;
  role: 'changed' | 'added' | 'deleted';
  step: string | null;
  note: string | null;
  file: string | null;
  line: number | null;
  /** Its code is written in the working copy. */
  done: boolean;
}

export interface PanePlace {
  name: string | null;
  file: string | null;
  line: number | null;
  why?: string | null;
}

export interface PaneNode {
  id: string;
  name: string;
  /** Something that runs, or data parts share. */
  group: 'part' | 'data';
  kind?: string | null;
  new?: boolean;
  changes: PaneChange[];
  /** Places no step or decision covers yet. */
  open: PanePlace[];
  done: boolean;
}

export interface PaneLine {
  id: string;
  from: string;
  to: string;
  kinds: string[];
  labels: string[];
}

export interface PaneDecision {
  id: string;
  text: string;
  about: string[];
  places: PanePlace[];
}

/** `GET /api/pane/picture`. */
export interface PanePicture {
  repo: string | null;
  snapshot: string | null;
  indexed: boolean;
  nodes?: PaneNode[];
  lines?: PaneLine[];
  decisions?: PaneDecision[];
  elsewhere?: { changes: PaneChange[]; open: PanePlace[] };
  hidden?: number;
  plan?: { id: string; title: string; steps: number; written: number; changes: number; open: number } | null;
}

export interface PaneStep {
  n: number;
  tool: string | null;
  /** `graph` for a call to DeepThought, else what the agent did itself. */
  kind: 'graph' | 'edit' | 'search' | 'read' | 'run' | 'plan' | 'other';
  title: string;
  state: 'running' | 'done' | 'failed';
  started: number;
  ended: number | null;
  /** The nodes the step named, and those its reply reached. */
  at: string[];
  reached: string[];
  /** What it named at a node, in a word: a file's name. */
  words: Record<string, string>;
}

/** The files the agent read and wrote at a node so far. */
export interface PaneTrail {
  read: string[];
  edited: string[];
}

/** `GET /api/pane/session`. */
export interface PaneSession {
  version: number;
  /** What the person asked for last. */
  asked: string | null;
  /** The agent has stopped: it is the person's turn. */
  waiting: boolean;
  steps: PaneStep[];
  trail: Record<string, PaneTrail>;
}

/** The steps going on now: those not over, else the latest one. */
export function current(session: PaneSession | null): PaneStep[] {
  if (!session || session.waiting) return [];
  const running = session.steps.filter((s) => s.state === 'running');
  return running.length ? running : session.steps.slice(-1);
}

/** The steps as the line under the map says them: the latest first, each once. */
export function latest(session: PaneSession | null, most: number): PaneStep[] {
  const out: PaneStep[] = [];
  for (const s of [...(session?.steps ?? [])].reverse()) {
    if (out.length === most) break;
    if (out[out.length - 1]?.title !== s.title) out.push(s);
  }
  return out;
}

export type Tone = 'open' | 'done' | 'new' | 'changed' | 'plain' | 'quiet';

/** How a node reads at a glance: what needs you first, then what changes. */
export function toneOf(node: PaneNode, planned: boolean, edited = false): Tone {
  if (node.open.length) return 'open';
  if (node.changes.length && node.done) return 'done';
  if (node.new) return 'new';
  if (node.changes.length || edited) return 'changed';
  return planned ? 'quiet' : 'plain';
}

/**
 * Data the plan does not change itself, between parts it does: one changed
 * part writes it and another reads it, so the change travels through it.
 */
export function carriers(nodes: PaneNode[], lines: PaneLine[]): Set<string> {
  const touched = new Set(nodes.filter((n) => n.changes.length || n.open.length).map((n) => n.id));
  const writers = lines.filter((l) => touched.has(l.from));
  const carries = (id: string) => writers.some((w) => w.to === id && lines.some((r) => r.from === id && r.to !== w.from && touched.has(r.to)));
  return new Set(nodes.filter((n) => n.group === 'data' && !touched.has(n.id) && carries(n.id)).map((n) => n.id));
}

export function clip(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1).trimEnd()}…`;
}

/** The one short line under a node's name: the latest thing the plan says there. */
export function subLine(node: PaneNode, max = 22): string {
  if (node.open.length) return `${node.open.length} open`;
  const notes = node.changes.map((c) => c.note).filter((n): n is string => !!n);
  const last = notes[notes.length - 1] ?? '';
  const more = node.changes.length > 1 ? ` +${node.changes.length - 1}` : '';
  return last ? `${clip(last, max - more.length)}${more}` : '';
}

/** The lines a step travels: from what it named to what it reached. */
export function travelled(step: PaneStep | null, lines: PaneLine[]): { id: string; back: boolean }[] {
  if (!step) return [];
  const at = new Set(step.at);
  const reached = new Set(step.reached);
  const out: { id: string; back: boolean }[] = [];
  for (const l of lines) {
    if (at.has(l.from) && (reached.has(l.to) || at.has(l.to))) out.push({ id: l.id, back: false });
    else if (at.has(l.to) && reached.has(l.from)) out.push({ id: l.id, back: true });
  }
  return out;
}

export interface Placed {
  nodes: Map<string, { x: number; y: number; width: number; height: number }>;
  routes: Map<string, { x: number; y: number }[]>;
  width: number;
  height: number;
}

export const NODE_HEIGHT = { part: 50, data: 58 };
export const PILL_HEIGHT = 27;
const PILL_CHARS = 28;

export const pillText = (d: PaneDecision) => clip(d.text, PILL_CHARS);

function widthOf(node: PaneNode): number {
  // Room for a sub line from the start, so the picture does not move when
  // the plan says something about the node.
  return Math.max(124, Math.min(200, clip(node.name, 22).length * 8.4 + 18));
}

/**
 * Where everything goes. The picture is laid out both ways, across and down,
 * and the one that fills the pane best is used.
 */
export async function layOut(
  elk: ELK,
  nodes: PaneNode[],
  lines: PaneLine[],
  decisions: PaneDecision[],
  pane: { width: number; height: number },
): Promise<Placed> {
  const ids = new Set(nodes.map((n) => n.id));
  const about = decisions.filter((d) => d.about.some((id) => ids.has(id)));
  const graph = (direction: string): ElkNode => ({
    id: 'root',
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': direction,
      'elk.edgeRouting': 'SPLINES',
      'elk.aspectRatio': String(pane.width / Math.max(pane.height, 1)),
      'elk.spacing.nodeNode': '10',
      'elk.layered.spacing.nodeNodeBetweenLayers': '40',
      'elk.layered.spacing.edgeNodeBetweenLayers': '14',
      'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX',
      'elk.layered.considerModelOrder.strategy': 'NODES_AND_EDGES',
      'elk.randomSeed': '1',
      'elk.padding': '[top=14,left=14,bottom=14,right=14]',
    },
    children: [
      ...nodes.map((n) => ({ id: n.id, width: widthOf(n), height: NODE_HEIGHT[n.group] })),
      ...about.map((d) => ({ id: d.id, width: pillText(d).length * 7 + 24, height: PILL_HEIGHT })),
    ],
    edges: [
      ...lines.map((l) => ({ id: l.id, sources: [l.from], targets: [l.to] })),
      ...about.flatMap((d) =>
        d.about
          .filter((id) => ids.has(id))
          .map((id) => ({ id: `${d.id}>${id}`, sources: [d.id], targets: [id], layoutOptions: { 'elk.layered.priority.direction': '0' } })),
      ),
    ],
  });
  const both = await Promise.all(['RIGHT', 'DOWN'].map((d) => elk.layout(graph(d))));
  const scale = (g: ElkNode) => Math.min(pane.width / (g.width || 1), pane.height / (g.height || 1));
  const best = scale(both[0]) >= scale(both[1]) ? both[0] : both[1];
  const out: Placed = { nodes: new Map(), routes: new Map(), width: best.width ?? 1, height: best.height ?? 1 };
  for (const c of best.children ?? []) {
    out.nodes.set(c.id, { x: c.x ?? 0, y: c.y ?? 0, width: c.width ?? 0, height: c.height ?? 0 });
  }
  for (const e of best.edges ?? []) {
    const s = e.sections?.[0];
    if (s) out.routes.set(e.id, [s.startPoint, ...(s.bendPoints ?? []), s.endPoint]);
  }
  return out;
}

/** An SVG path through ELK's spline points (a start, then control, control, point). */
export function curve(points: { x: number; y: number }[]): string {
  if (!points.length) return '';
  const p = (at: { x: number; y: number }) => `${at.x.toFixed(1)},${at.y.toFixed(1)}`;
  let d = `M${p(points[0])}`;
  const rest = points.slice(1);
  if (rest.length % 3 === 0) {
    for (let i = 0; i < rest.length; i += 3) d += `C${p(rest[i])} ${p(rest[i + 1])} ${p(rest[i + 2])}`;
  } else {
    for (const at of rest) d += `L${p(at)}`;
  }
  return d;
}

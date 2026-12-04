import type { Line } from './view';

/**
 * Line kinds through which one box needs another while running: it uses
 * the other's contracts (calls its API, reads what it writes, consumes what
 * it publishes), its configuration points at it, or it routes traffic to
 * it. A manifest dependency is built in, and a deployment runs it; neither
 * stops working when the other box is down.
 */
export const RUNTIME_KINDS = new Set(['USES_CONTRACT_OF', 'CONNECTS_TO', 'SELECTS']);

export interface Dependent {
  id: string;
  /** Steps from the boxes asked about: 1 uses them directly. */
  depth: number;
  /** The box it needs on the way, for depth above 1. */
  through: string | null;
  /** The lines from it into the box it needs. */
  lines: Line[];
}

/**
 * Everything that needs ``start`` while running, directly or through other
 * boxes: a breadth-first walk up runtime lines, each box at its shortest
 * distance. The boxes in ``start`` are not listed.
 */
export function dependents(start: Iterable<string>, lines: Line[]): Dependent[] {
  const into = new Map<string, Line[]>();
  for (const line of lines) {
    if (!RUNTIME_KINDS.has(line.kind) || line.from === line.to) continue;
    into.set(line.to, [...(into.get(line.to) ?? []), line]);
  }
  const seen = new Set(start);
  const found = new Map<string, Dependent>();
  let frontier = [...seen];
  for (let depth = 1; frontier.length; depth += 1) {
    const next: string[] = [];
    for (const needed of frontier) {
      for (const line of into.get(needed) ?? []) {
        const known = found.get(line.from);
        if (known && known.depth === depth) {
          if (!known.lines.includes(line)) known.lines.push(line);
          continue;
        }
        if (seen.has(line.from)) continue;
        seen.add(line.from);
        found.set(line.from, { id: line.from, depth, through: depth === 1 ? null : needed, lines: [line] });
        next.push(line.from);
      }
    }
    frontier = next;
  }
  return [...found.values()];
}

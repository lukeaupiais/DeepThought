import type { Box, Layer } from './view';

/**
 * A small mark before a box's name says what kind of thing it is, the same
 * way on every level (docs/viewer-levels.md): a running part with the
 * language its manifest builds, a store, a queue or topic, a file, a
 * function. Marks come from what the box is (its manifest kind, its
 * contract kind, its layer), never from its name.
 */
export interface Mark {
  icon: string;
  /** The language a running part is written in, from its manifest kind. */
  tag?: string;
  /** What the mark means, for the key. */
  means: string;
}

export const SERVICE: Mark = { icon: '●', means: 'service · language' };
export const STORE: Mark = { icon: '⛁', means: 'store' };
export const QUEUE: Mark = { icon: '≡', means: 'queue or topic' };
export const FILE: Mark = { icon: '▯', means: 'file' };
export const FUNCTION: Mark = { icon: 'ƒ', means: 'function' };
export const ROUTE: Mark = { icon: '⇄', means: 'route or method' };

/** Every mark, in the order the key lists them. */
export const MARKS: Mark[] = [STORE, QUEUE, ROUTE];

/** A contract kind that carries messages, rows or requests. */
export function contractMark(kind: string | null | undefined): Mark | null {
  const k = (kind ?? '').toLowerCase();
  if (/topic|queue|message|destination|channel|stream|event/.test(k)) return QUEUE;
  if (/table|column|collection|database|^db|store|bucket|document|cache|key/.test(k)) return STORE;
  if (/route|method|rpc|operation|endpoint|query|mutation/.test(k)) return ROUTE;
  return null;
}

export function markOf(b: Box & { layer?: Layer; members?: string[]; outside?: boolean }): Mark | null {
  if (b.members) return null;
  const kind = (b.kind ?? '').toLowerCase();
  if (b.group === 'contract') return contractMark(b.kind);
  if (b.group === 'drawn' || b.group === 'package' || b.group === 'deployment' || (b.group === 'outside' && b.open?.component && !b.open.path)) {
    // A running part is the plain box; only where data rests gets a mark.
    return b.layer === 'data' && !b.files ? STORE : null;
  }
  // Files and functions read as what they are from their names and level.
  if (kind === 'file' || /function|method|constructor|lambda/.test(kind)) return null;
  const contract = contractMark(b.kind);
  return contract;
}

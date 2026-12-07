import type { Box, Line } from './view';

/**
 * A file's picture shows one kind of thing on each side: inside, the
 * declarations of the file; outside, the folders whose code uses or is used
 * by them. Neighbouring files fold into their folder, and the file's own
 * top-level code (imports, module setup) is not a box of its own unless it
 * is all the file has. Works on the view's paths and kinds only, so it is the
 * same for every language and layout.
 */
export function oneKindPerSide(boxes: Box[], lines: Line[], file: string): { boxes: Box[]; lines: Line[] } {
  const inside = boxes.filter((b) => b.group === 'inside');
  const topLevel = new Set(inside.filter((b) => b.kind === 'module').map((b) => b.id));
  if (topLevel.size === inside.length) topLevel.clear();
  const here = dirname(file);
  const into = new Map<string, string>();
  const made = new Map<string, Box>();
  for (const b of boxes) {
    if (b.group !== 'outside' || b.kind !== 'file') continue;
    const path = b.open?.path ?? b.file_path ?? b.id;
    const dir = dirname(path);
    const existing = boxes.find((o) => o.group === 'outside' && o.kind === 'folder' && (o.open?.path ?? o.id) === dir);
    const id = existing?.id ?? `folder:${dir}`;
    into.set(b.id, id);
    if (!existing && !made.has(id)) {
      const last = dir.split('/').pop() || dir;
      made.set(id, {
        ...b,
        id,
        kind: 'folder',
        name: dir === here ? `other files in ${last}/` : `${last}/`,
        file_path: undefined,
        line: null,
        files: 0,
        open: b.open ? { ...b.open, path: dir, symbol: null } : undefined,
      } as Box);
    }
    const box = existing ?? made.get(id)!;
    box.files = (box.files ?? 0) + 1;
  }
  const kept = boxes.filter((b) => !topLevel.has(b.id) && !into.has(b.id));
  const out: Line[] = [];
  const seen = new Map<string, Line>();
  for (const l of lines) {
    if (topLevel.has(l.from) || topLevel.has(l.to)) continue;
    const from = into.get(l.from) ?? l.from;
    const to = into.get(l.to) ?? l.to;
    if (from === to) continue;
    const key = `${from}>${to}`;
    const had = seen.get(key);
    if (had) {
      had.links += l.links;
      continue;
    }
    const moved = { ...l, id: from === l.from && to === l.to ? l.id : `fold:${key}`, from, to };
    seen.set(key, moved);
    out.push(moved);
  }
  return { boxes: [...kept, ...made.values()], lines: out };
}

function dirname(path: string): string {
  const i = path.lastIndexOf('/');
  return i < 0 ? '' : path.slice(0, i);
}

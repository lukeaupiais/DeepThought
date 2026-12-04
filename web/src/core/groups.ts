import type { Box, Line } from './view';

/**
 * Folder groups for a large service map: the level above services.
 *
 * A map with more boxes than a person can read at once is drawn as groups
 * of boxes by the folder they live in (their root, or their manifest's
 * folder): first by top-level folder, and a group still too large is split
 * by the next folder level while that tells its boxes apart. A group of one
 * box is drawn as that box. Lines between groups add up the lines between
 * their boxes, one per kind and direction; lines inside a group are counted
 * on it. Opening a group draws its boxes in place, with the rest still
 * grouped. Nothing here knows a language or tool: it reads paths only.
 */

/** Group a map once it has more boxes than this. */
export const GROUP_OVER = 40;
/** Split a group by the next folder level while it has more boxes than this. */
export const GROUP_MAX = 16;
const MAX_DEPTH = 4;
/**
 * On a grouped map, a box that more than this many others point at is drawn
 * with "used by N" instead of its incoming lines: a shared library or a
 * common contract would otherwise cross every other line on the map.
 */
export const HUB_OVER = 8;

export interface GroupBox extends Box {
  group: 'folder';
  /** The ids of the boxes in it. */
  members: string[];
}

export interface GroupedLine extends Line {
  /** The ids of the lines it adds up. */
  members: string[];
}

export interface Grouped {
  boxes: (Box | GroupBox)[];
  lines: (Line | GroupedLine)[];
  /** Box id -> the group drawn for it, for boxes inside a closed group. */
  groupOf: Map<string, string>;
  /** Lines into a widely used box, listed on the box instead of drawn. */
  hidden: (Line | GroupedLine)[];
}

function folderOf(box: Box): string[] {
  if (box.root !== null && box.root !== undefined) return box.root.split('/').filter(Boolean);
  if (box.manifest) return box.manifest.split('/').filter(Boolean).slice(0, -1);
  return [];
}

/** The folder key of each box: shallow first, deeper where a group is too large. */
export function folderKeys(boxes: Box[]): Map<string, string> {
  const keys = new Map<string, string>();
  const split = (members: Box[], depth: number) => {
    const by = new Map<string, Box[]>();
    for (const box of members) {
      const parts = folderOf(box);
      const key = parts.length ? parts.slice(0, depth).join('/') : '.';
      by.set(key, [...(by.get(key) ?? []), box]);
    }
    for (const [key, group] of by) {
      const deeper = new Set(group.map((b) => folderOf(b).slice(0, depth + 1).join('/')));
      if (group.length > GROUP_MAX && depth < MAX_DEPTH && deeper.size > 1) split(group, depth + 1);
      else for (const box of group) keys.set(box.id, key);
    }
  };
  split(boxes, 1);
  return keys;
}

export function groupId(key: string): string {
  return `folder:${key}`;
}

/**
 * The boxes and lines to draw: boxes in closed groups are replaced by their
 * group. ``open`` holds the keys of the groups drawn as their boxes.
 */
export function groupView(boxes: Box[], lines: Line[], open: Set<string>): Grouped {
  const groupOf = new Map<string, string>();
  if (boxes.length <= GROUP_OVER) return { boxes, lines, groupOf, hidden: [] };
  const keys = folderKeys(boxes);
  const members = new Map<string, Box[]>();
  for (const box of boxes) {
    const key = keys.get(box.id)!;
    members.set(key, [...(members.get(key) ?? []), box]);
  }
  const drawn: (Box | GroupBox)[] = [];
  for (const [key, group] of [...members].sort(([a], [b]) => a.localeCompare(b))) {
    if (group.length === 1 || open.has(key)) {
      drawn.push(...group);
      continue;
    }
    const id = groupId(key);
    for (const box of group) groupOf.set(box.id, id);
    drawn.push({
      id,
      name: key === '.' ? '(repository root)' : `${key}/`,
      kind: 'folder',
      group: 'folder',
      root: key === '.' ? '' : key,
      manifest: null,
      files: group.reduce((n, b) => n + (b.files ?? 0), 0),
      shared_name: false,
      links_within: 0,
      members: group.map((b) => b.id),
      open: undefined,
    });
  }
  const byId = new Map(drawn.map((b) => [b.id, b]));
  const merged = new Map<string, GroupedLine>();
  const kept: (Line | GroupedLine)[] = [];
  for (const line of lines) {
    const from = groupOf.get(line.from) ?? line.from;
    const to = groupOf.get(line.to) ?? line.to;
    if (from === line.from && to === line.to) {
      kept.push(line);
      continue;
    }
    if (from === to) {
      const box = byId.get(from)!;
      box.links_within = (box.links_within ?? 0) + line.links;
      continue;
    }
    const id = `folder-line:${line.kind}:${from}->${to}`;
    let sum = merged.get(id);
    if (!sum) {
      sum = {
        ...line,
        id,
        from,
        to,
        links: 0,
        evidence_counts: {},
        rules: [],
        contracts: [],
        members: [],
      };
      merged.set(id, sum);
    }
    sum.links += line.links;
    sum.members.push(line.id);
    for (const [type, n] of Object.entries(line.evidence_counts)) {
      sum.evidence_counts[type] = (sum.evidence_counts[type] ?? 0) + n;
    }
    for (const rule of line.rules) if (!sum.rules.includes(rule)) sum.rules.push(rule);
    for (const contract of line.contracts) {
      if (!sum.contracts.some((c) => c.id === contract.id)) sum.contracts.push(contract);
    }
  }
  const order = ['resolved', 'pattern_matched', 'name_matched'];
  for (const sum of merged.values()) {
    sum.evidence_type = order.find((t) => sum.evidence_counts[t]) ?? Object.keys(sum.evidence_counts)[0];
    sum.rules.sort();
    kept.push(sum);
  }
  const folded = foldHubs(drawn, kept);
  return { ...folded, groupOf };
}

/**
 * Lines into boxes that more than HUB_OVER other boxes point at are taken
 * off the canvas; the box shows how many boxes use it.
 */
export function foldHubs<B extends Box, L extends Line>(boxes: B[], lines: L[]): { boxes: B[]; lines: L[]; hidden: L[] } {
  const users = new Map<string, Set<string>>();
  for (const line of lines) {
    if (!users.has(line.to)) users.set(line.to, new Set());
    users.get(line.to)!.add(line.from);
  }
  const hubs = new Set([...users].filter(([, from]) => from.size > HUB_OVER).map(([id]) => id));
  if (!hubs.size) return { boxes, lines, hidden: [] };
  return {
    boxes: boxes.map((b) => (hubs.has(b.id) ? { ...b, used_by: users.get(b.id)!.size } : b)),
    lines: lines.filter((l) => !hubs.has(l.to)),
    hidden: lines.filter((l) => hubs.has(l.to)),
  };
}

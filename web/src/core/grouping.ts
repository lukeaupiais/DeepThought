/**
 * How the areas of a system are grouped (docs/viewer-levels.md): by what
 * the repository declares (owners in CODEOWNERS, Kubernetes namespaces,
 * Compose profiles), else by folder, or by runtime links as a suggestion.
 * The grouping a person picks is kept per repository in the browser.
 */
import type { ArchitectureView, GroupingChoice } from './view';

const PREFIX = 'deepthought.groupBy:';

export function loadGroupBy(repo: string): string | undefined {
  try {
    return (typeof localStorage === 'undefined' ? null : localStorage.getItem(PREFIX + repo)) || undefined;
  } catch {
    return undefined;
  }
}

export function saveGroupBy(repo: string, by: string | undefined): void {
  try {
    if (typeof localStorage === 'undefined') return;
    if (by) localStorage.setItem(PREFIX + repo, by);
    else localStorage.removeItem(PREFIX + repo);
  } catch {
    /* storage refused: the choice lasts until the page closes */
  }
}

/** Short words for a grouping, as the chooser lists it. */
export const GROUP_NAMES: Record<string, string> = {
  owner: 'Owners',
  namespace: 'Namespaces',
  compose_profile: 'Compose profiles',
  folder: 'Folders',
  links: 'Runtime links',
};

/** "64% of lines stay inside an area", when there are lines. */
export function insideWords(c: Pick<GroupingChoice, 'lines' | 'lines_inside'>): string {
  if (!c.lines) return '';
  return `${Math.round((100 * (c.lines_inside ?? 0)) / c.lines)}% of lines stay inside an area`;
}

/** One option of the chooser: name, where it comes from, and how well it fits the links. */
export function choiceLabel(c: GroupingChoice): string {
  const name = GROUP_NAMES[c.by] ?? c.by;
  if (c.by === 'links') return `${name} (suggested)`;
  const groups = c.groups ? ` · ${c.groups} group${c.groups === 1 ? '' : 's'}` : '';
  return `${name}${groups}`;
}

/** The groupings worth offering: those that group the parts, and the one drawn. */
export function offered(view: ArchitectureView): GroupingChoice[] {
  const g = view.grouping;
  if (!g) return [];
  return g.choices.filter((c) => c.groups_parts || c.by === g.by);
}

/** The line under the system picture that says where its areas come from. */
export function groupingLine(view: ArchitectureView): string {
  const g = view.grouping;
  if (!g || !g.by) return '';
  const chosen = g.choices.find((c) => c.by === g.by);
  const inside = chosen ? insideWords(chosen) : '';
  const how = g.by === 'links' ? 'suggested from the runtime links' : `by ${g.words}`;
  return inside ? `Areas ${how}; ${inside}.` : `Areas ${how}.`;
}

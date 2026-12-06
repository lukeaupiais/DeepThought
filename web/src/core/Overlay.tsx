import type { OverlayEntry } from './view';

/**
 * A plan's proposed code (its overlay) in words, the same wherever it shows:
 * one accent colour for everything the plan changes (docs/plan-vocabulary.md):
 * "+ add" in a dashed box, "− remove" struck through, "~ modify" with what
 * changes, and a planned link as one dashed accent arrow, worded "link" or
 * "unlink". Every move reads the same at any level and for any language.
 */

function nameOf(e: OverlayEntry): string {
  return e.node?.name ?? e.target ?? e.name ?? '?';
}

const ASPECT_WORDS: Record<string, string> = {
  name: 'name',
  location: 'place',
  signature: 'signature',
  behaviour: 'behaviour',
};

/** One proposed change in the plan vocabulary's words (docs/plan-vocabulary.md). */
export function overlayWords(e: OverlayEntry): string {
  const x = nameOf(e);
  const links = (verb: string) => e.links.map((l) => `${verb} ${l.to} (${linkWords(l.type)})`).join(', ');
  switch (e.op) {
    case 'add':
      return `+ add ${e.name ?? x}${e.target ? ` in ${e.target}` : ''}`;
    case 'remove':
      return `− remove ${x}`;
    case 'modify':
      return `~ modify ${ASPECT_WORDS[e.aspect ?? 'behaviour'] ?? e.aspect} of ${x}${e.to ? ` → ${e.to}` : ''}`;
    case 'replace':
      return `− remove ${x}, + add ${e.to}`;
    case 'link':
      return `→ link ${x} ${links('to')}`;
    case 'unlink':
      return `↛ unlink ${x} ${links('from')}`;
    default:
      return x;
  }
}

export function linkWords(type: string | null | undefined): string {
  return (type ?? 'link').toLowerCase().replace(/_/g, ' ');
}

/** The overlay entries about one declaration: its own changes, and links proposed to it. */
export function overlayAt(overlay: OverlayEntry[], at: { file: string | null; line: number | null; name?: string | null }): OverlayEntry[] {
  if (!at.file) return [];
  return overlay.filter((e) => {
    const own = e.node?.file === at.file && (e.node?.line === at.line || (!!at.name && e.node?.name === at.name));
    const toward = e.links?.some((l) => typeof l.resolved === 'object' && l.resolved?.file === at.file && (l.resolved?.line === at.line || (!!at.name && l.resolved?.name === at.name)));
    return own || toward;
  });
}

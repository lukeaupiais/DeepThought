import type { ReactElement } from 'react';
import type { OverlayEntry } from './view';

/**
 * A plan's proposed code (its overlay), drawn the same way wherever it shows:
 * one accent colour for everything the plan changes (docs/plan-vocabulary.md):
 * "+ add" in a dashed box, "− remove" struck through, "~ modify" with what
 * changes, and a planned link as one dashed accent arrow, worded "link" or
 * "unlink". Every move reads the same at any level and for any language.
 */

type Node = { name: string; where?: string | null };

function nameOf(e: OverlayEntry): string {
  return e.node?.name ?? e.target ?? e.name ?? '?';
}

function whereOf(e: OverlayEntry): string | null {
  const file = e.node?.file ?? e.anchor ?? null;
  if (!file) return e.target ?? null;
  const short = file.split('/').slice(-2).join('/');
  return e.node?.line ? `${short}:${e.node.line}` : short;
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

function Chip({ node, tone, tag }: { node: Node; tone: 'add' | 'gone' | 'change' | 'same'; tag?: string }) {
  return (
    <span className={`dt-ov-node is-${tone}`}>
      {tag && <span className="dt-ov-tag">{tag}</span>}
      <b>{node.name}</b>
      {node.where && <small>{node.where}</small>}
    </span>
  );
}

function Arrow({ words, tone }: { words: string; tone: 'add' | 'gone' | 'same' }) {
  return (
    <span className={`dt-ov-arrow is-${tone}`}>
      <small>{words}</small>
      <span aria-hidden="true" className="dt-ov-shaft" />
    </span>
  );
}

/** The proposed change drawn as before and after boxes. */
export function OverlayPicture({ entry: e }: { entry: OverlayEntry }): ReactElement {
  const here: Node = { name: nameOf(e), where: whereOf(e) };
  const links = e.links ?? [];
  const linkTo = (l: OverlayEntry['links'][number]): Node => ({
    name: l.to,
    where: l.resolved === 'proposed' ? 'new in this plan' : l.component_name ?? (typeof l.resolved === 'object' && l.resolved?.file ? l.resolved.file.split('/').slice(-2).join('/') : null),
  });
  const linkRows = (tone: 'add' | 'gone', from: Node, fromTone: 'add' | 'gone' | 'change' | 'same') =>
    links.map((l, i) => (
      <span key={i} className="dt-ov-pair">
        <Chip node={from} tone={fromTone} />
        <Arrow words={`${tone === 'gone' ? 'unlink' : 'link'}: ${linkWords(l.type)}`} tone={tone} />
        <Chip node={linkTo(l)} tone={l.resolved === 'proposed' ? 'add' : 'same'} tag={l.resolved === 'proposed' ? '+ add' : undefined} />
      </span>
    ));
  switch (e.op) {
    case 'add': {
      const node = { name: e.name ?? here.name, where: e.target ?? here.where };
      return (
        <span className="dt-ov-pic">
          <Chip node={node} tone="add" tag="+ add" />
          {links.length > 0 && linkRows('add', { name: node.name }, 'add')}
        </span>
      );
    }
    case 'remove':
      return (
        <span className="dt-ov-pic">
          <Chip node={here} tone="gone" tag="− remove" />
        </span>
      );
    case 'modify':
      return (
        <span className="dt-ov-pic">
          <span className="dt-ov-pair">
            <Chip node={here} tone="change" tag={`~ modify · ${ASPECT_WORDS[e.aspect ?? 'behaviour']}`} />
            {(e.aspect === 'name' || e.aspect === 'location') && e.to && (
              <>
                <Arrow words="to" tone="same" />
                <Chip node={{ name: e.to }} tone="change" />
              </>
            )}
          </span>
          {links.length > 0 && linkRows('add', { name: here.name }, 'change')}
        </span>
      );
    case 'replace':
      return (
        <span className="dt-ov-pic">
          <span className="dt-ov-pair">
            <Chip node={here} tone="gone" tag="− remove" />
            <Arrow words="replaced by" tone="add" />
            <Chip node={{ name: e.to ?? '?', where: e.to_is_new ? 'new in this plan' : null }} tone={e.to_is_new ? 'add' : 'same'} tag={e.to_is_new ? '+ add' : undefined} />
          </span>
        </span>
      );
    case 'link':
      return <span className="dt-ov-pic">{linkRows('add', here, 'same')}</span>;
    case 'unlink':
      return <span className="dt-ov-pic">{linkRows('gone', here, 'same')}</span>;
    default:
      return <span className="dt-ov-pic">{overlayWords(e)}</span>;
  }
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

import { useEffect, useRef, useState } from 'react';
import type { GraphClient } from './client';
import type { SourceLink, SourceText } from './view';

/** Where the code pane is: a file and the line in focus. */
export interface CodeSpot {
  path: string;
  line: number;
}

const VERBS: Record<string, string> = {
  REQUESTS: 'requests',
  HANDLES: 'serves',
  READS: 'reads',
  WRITES: 'writes',
  PUBLISHES: 'sends',
  CONSUMES: 'listens to',
  CALLS: 'calls',
  DISPATCHES_TO: 'calls',
  REFERENCES_FUNCTION: 'passes',
};

/** The words on a chip: what the line does and with what. */
export function chipWords(link: SourceLink): string {
  const verb = VERBS[link.relation] ?? link.relation.toLowerCase().replace(/_/g, ' ');
  const arrow = link.relation === 'HANDLES' || link.relation === 'CONSUMES' ? '←' : '→';
  return `${arrow} ${verb} ${link.name}`;
}

/** The links of each line, one chip per relation and target. */
export function chipsByLine(links: SourceLink[]): Map<number, SourceLink[]> {
  const out = new Map<number, SourceLink[]>();
  const seen = new Set<string>();
  for (const link of links) {
    const key = `${link.line}|${chipWords(link)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.set(link.line, [...(out.get(link.line) ?? []), link]);
  }
  return out;
}

export interface CodePaneProps {
  client: GraphClient;
  repo: string;
  snapshot: string;
  spot: CodeSpot;
  /** A line was picked in the pane: the picture follows it. */
  onLine(line: number): void;
  /** A chip of a call was picked: open the code it calls. */
  onOpen(spot: CodeSpot): void;
  onClose?(): void;
}

/**
 * The code beside the picture, for hosts with no editor of their own (a
 * browser tab, the desktop app). It reads the file through the view
 * service, marks the line in focus, and puts chips over each line that
 * reaches another part of the system: a request, a served route, a table
 * read or written, a message sent, a call. Picking a line moves the
 * picture to it; picking a call's chip opens the code it calls.
 */
export function CodePane({ client, repo, snapshot, spot, onLine, onOpen, onClose }: CodePaneProps) {
  const [text, setText] = useState<SourceText | null>(null);
  const [chips, setChips] = useState<Map<number, SourceLink[]>>(new Map());
  const [error, setError] = useState<string | null>(null);
  const focusRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    let live = true;
    setError(null);
    client
      .source(repo, snapshot, spot.path)
      .then((t) => live && setText(t))
      .catch((e: Error) => live && setError(e.message));
    client
      .sourceLinks(repo, snapshot, spot.path)
      .then((l) => live && setChips(chipsByLine(l.links)))
      .catch(() => live && setChips(new Map()));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, spot.path]);
  useEffect(() => {
    focusRef.current?.scrollIntoView({ block: 'center' });
  }, [text, spot.line]);
  const head = (
    <header className="dt-code-head">
      <span className="dt-code-path" title={spot.path}>
        {spot.path}
      </span>
      {onClose && (
        <button type="button" className="dt-code-close" aria-label="Close the code" onClick={onClose}>
          ×
        </button>
      )}
    </header>
  );
  if (error) return <aside className="dt-code">{head}<p className="dt-error dt-small">{error}</p></aside>;
  if (!text || text.path !== spot.path) return <aside className="dt-code">{head}<p className="dt-muted dt-small">Loading…</p></aside>;
  if (!text.available)
    return (
      <aside className="dt-code">
        {head}
        <p className="dt-muted dt-small">
          The code isn't shown: {text.reason}. Start the viewer with <code>--source DIR</code>, the folder the system was indexed from.
        </p>
      </aside>
    );
  return (
    <aside className="dt-code" aria-label={`Code of ${spot.path}`}>
      {head}
      {text.changed && <p className="dt-code-note">This file changed since it was indexed: the picture shows the indexed version.</p>}
      <div className="dt-code-lines" role="list">
        {text.lines.map((code, i) => {
          const n = text.first + i;
          const here = n === spot.line;
          return (
            <div
              key={n}
              ref={here ? focusRef : undefined}
              role="listitem"
              className={here ? 'dt-code-line is-here' : 'dt-code-line'}
              onClick={() => onLine(n)}
            >
              {chips.has(n) && (
                <div className="dt-code-chips">
                  {chips.get(n)!.map((link) => (
                    <button
                      key={`${link.relation}|${link.id}`}
                      type="button"
                      className={link.contract ? 'dt-chip is-contract' : 'dt-chip'}
                      title={link.file ? `${link.file}:${link.target_line ?? 1}` : link.kind ?? ''}
                      onClick={(e) => {
                        e.stopPropagation();
                        if (!link.contract && link.file) onOpen({ path: link.file, line: link.target_line ?? 1 });
                        else onLine(n);
                      }}
                    >
                      {chipWords(link)}
                    </button>
                  ))}
                </div>
              )}
              <span className="dt-code-n">{n}</span>
              <code className="dt-code-text">{code || ' '}</code>
            </div>
          );
        })}
      </div>
    </aside>
  );
}

import { useEffect, useRef, useState } from 'react';
import type { GraphClient } from './client';
import { contractKindWords, kindWords, type SearchResult } from './view';

/** Where a pick in the search box takes the picture. */
export type Jump =
  | { to: 'service'; component: string; name: string }
  /** A contract, drawn from a line of code that uses it. */
  | { to: 'data'; contract: string; path: string; line: number; name: string }
  | { to: 'code'; path: string; line: number; name: string };

/** A place pasted from an editor or a stack trace: `path:line[:column]`. */
export function parsePlace(text: string): { path: string; line: number } | null {
  const m = /^\s*(?:\.\/)?([^\s:]+[^\s:/]):(\d+)(?::\d+)?\s*$/.exec(text);
  return m && Number(m[2]) > 0 ? { path: m[1], line: Number(m[2]) } : null;
}

/** Where a result opens (a contract no code uses has no picture to open). */
export function jumpFor(result: SearchResult): Jump | null {
  if (result.group === 'service') return { to: 'service', component: result.id, name: result.name };
  if (result.group === 'contract' && result.file && result.line)
    return { to: 'data', contract: result.id, path: result.file, line: result.line, name: result.name };
  if (result.group === 'contract') return null;
  return { to: 'code', path: result.file ?? result.id, line: result.line ?? 1, name: result.name };
}

/** A result's kind in words, the way the rest of the viewer says it. */
export function resultKind(r: SearchResult): string {
  if (!r.kind) return '';
  if (r.group === 'contract') return contractKindWords(r.kind);
  if (r.group === 'service') return kindWords(r.kind);
  return r.kind === 'file' ? '' : r.kind.toLowerCase();
}

const GROUPS: Record<SearchResult['group'], string> = {
  service: 'Services',
  contract: 'Routes, messages, data and settings',
  file: 'Files',
  code: 'Code',
};

export interface SearchProps {
  client: GraphClient;
  repo: string;
  snapshot: string;
  onPick(jump: Jump): void;
  onClose(): void;
}

/**
 * Go to anything: one box that finds services, contracts (routes, topics,
 * tables, columns, settings), files and declarations by name, or a pasted
 * `path:line`, and moves the picture there. Arrow keys move, Enter opens,
 * Escape closes.
 */
export function Search({ client, repo, snapshot, onPick, onClose }: SearchProps) {
  const [text, setText] = useState('');
  const [results, setResults] = useState<SearchResult[]>([]);
  const [busy, setBusy] = useState(false);
  const [at, setAt] = useState(0);
  const input = useRef<HTMLInputElement | null>(null);
  useEffect(() => input.current?.focus(), []);
  const place = parsePlace(text);
  useEffect(() => {
    const wanted = text.trim();
    if (!wanted || place) {
      setResults([]);
      return;
    }
    let live = true;
    setBusy(true);
    const wait = window.setTimeout(() => {
      client
        .search(repo, snapshot, wanted)
        .then((v) => live && setResults(v.results))
        .catch(() => live && setResults([]))
        .finally(() => live && setBusy(false));
    }, 150);
    return () => {
      live = false;
      window.clearTimeout(wait);
    };
  }, [client, repo, snapshot, text]); // eslint-disable-line react-hooks/exhaustive-deps
  const picks: (Jump | null)[] = place ? [{ to: 'code', ...place, name: `${place.path.split('/').pop()}:${place.line}` }] : results.map(jumpFor);
  useEffect(() => setAt(0), [text, results]);
  const pick = (i: number) => {
    const jump = picks[i];
    if (!jump) return;
    onPick(jump);
    onClose();
  };
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') onClose();
    else if (e.key === 'ArrowDown') setAt((n) => Math.min(n + 1, Math.max(picks.length - 1, 0)));
    else if (e.key === 'ArrowUp') setAt((n) => Math.max(n - 1, 0));
    else if (e.key === 'Enter') pick(at);
    else return;
    e.preventDefault();
  };
  let group: string | null = null;
  return (
    <div className="dt-search-back" onClick={onClose}>
      <div className="dt-search" role="dialog" aria-label="Go to anything" onClick={(e) => e.stopPropagation()}>
        <input
          ref={input}
          className="dt-search-input"
          placeholder="Go to a service, route, topic, table, file, function… or paste path:line"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKey}
          aria-controls="dt-search-list"
          aria-activedescendant={picks.length ? `dt-search-${at}` : undefined}
        />
        <ul id="dt-search-list" className="dt-search-list" role="listbox">
          {place && (
            <li id="dt-search-0" role="option" aria-selected className="dt-search-row is-at" onClick={() => pick(0)}>
              <span className="dt-search-name">
                Go to {place.path}:{place.line}
              </span>
            </li>
          )}
          {!place &&
            results.map((r, i) => {
              const head = r.group !== group ? GROUPS[r.group] : null;
              group = r.group;
              return (
                <li key={`${r.group}|${r.id}|${r.line ?? ''}`} role="presentation">
                  {head && <div className="dt-search-group">{head}</div>}
                  <div
                    id={`dt-search-${i}`}
                    role="option"
                    aria-selected={i === at}
                    className={i === at ? 'dt-search-row is-at' : 'dt-search-row'}
                    onMouseMove={() => i !== at && setAt(i)}
                    onClick={() => pick(i)}
                  >
                    <span className="dt-search-name">{r.name}</span>
                    <span className="dt-search-kind">{resultKind(r)}</span>
                    {r.file && r.group !== 'file' && (
                      <span className="dt-search-where">
                        {r.file}
                        {r.line ? `:${r.line}` : ''}
                      </span>
                    )}
                    {!!r.uses && <span className="dt-search-uses">used by {r.uses}</span>}
                  </div>
                </li>
              );
            })}
          {!place && text.trim() && !busy && !results.length && <li className="dt-search-none">Nothing in this system is named like that.</li>}
        </ul>
      </div>
    </div>
  );
}

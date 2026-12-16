import { useEffect, useRef, useState } from 'react';
import type { GraphClient } from './client';
import type { JourneyStop, JourneyView } from './view';
import { contractKindWords } from './view';
import { shortName } from './names';

/** A place a stop opens: its file and line. */
export interface JourneyPlace {
  file: string;
  line: number;
  name?: string;
}

/** The colour slot of each part of the main line, in the order it is first met; the datum itself has none. */
export function partColours(view: Pick<JourneyView, 'stops'>): Map<string, number> {
  const out = new Map<string, number>();
  for (const stop of view.stops) {
    if (stop.part && !out.has(stop.part.id)) out.set(stop.part.id, out.size % 6);
  }
  return out;
}

/** The name in a stop's pill: its part, else what the stop is (a table, a topic). */
export function pillWords(stop: JourneyStop): string {
  if (stop.part) return shortName(stop.part.name);
  return shortName(stop.code?.name ?? stop.file ?? '?');
}

/** The stop the arrow keys move to, kept inside the line. */
export function stepTo(active: number, key: string, count: number): number {
  if (key === 'ArrowRight' || key === 'ArrowDown') return Math.min(count - 1, active + 1);
  if (key === 'ArrowLeft' || key === 'ArrowUp') return Math.max(0, active - 1);
  if (key === 'Home') return 0;
  if (key === 'End') return count - 1;
  return active;
}

/** The contract crossed into a stop, in a few words. */
function acrossWords(stop: JourneyStop): string | null {
  if (!stop.across) return null;
  const kind = stop.across.kind ?? '';
  const words = /^HttpRoute$/.test(kind) ? '' : contractKindWords(kind);
  return words ? `${stop.across.name} · ${words}` : (stop.across.name ?? '');
}

/** One line of code per stop, read through the view service when it serves source. */
function useLines(client: GraphClient, repo: string, snapshot: string, stops: JourneyStop[]): Map<string, string> {
  const [lines, setLines] = useState<Map<string, string>>(new Map());
  const key = stops.map((s) => `${s.file}:${s.line}`).join('|');
  useEffect(() => {
    let live = true;
    const wanted = [...new Set(stops.filter((s) => s.file && s.line).map((s) => `${s.file}:${s.line}`))];
    Promise.all(
      wanted.map(async (at) => {
        const i = at.lastIndexOf(':');
        const file = at.slice(0, i);
        const line = Number(at.slice(i + 1));
        try {
          const text = await client.source(repo, snapshot, file, line, line);
          return text.available && text.lines.length ? ([at, text.lines[0].trim()] as const) : null;
        } catch {
          return null;
        }
      }),
    ).then((found) => {
      if (live) setLines(new Map(found.filter((x): x is readonly [string, string] => x !== null)));
    });
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, key]); // eslint-disable-line react-hooks/exhaustive-deps
  return lines;
}

export interface JourneyProps {
  client: GraphClient;
  repo: string;
  snapshot: string;
  view: JourneyView;
  /** Open the code of a stop: the host's editor, or the code pane. */
  onOpen(place: JourneyPlace): void;
}

/**
 * Where one piece of data goes, told as a story: one card per stop, in the
 * order the value reaches it, each with its part, what happens there and
 * the line of code. The arrow keys step along the line; the other branches
 * of the walk fold below it.
 */
export function Journey({ client, repo, snapshot, view, onOpen }: JourneyProps) {
  const [active, setActive] = useState(() => Math.max(0, view.stops.findIndex((s) => s.verb !== 'writes' && s.verb !== 'holds')));
  const listRef = useRef<HTMLOListElement>(null);
  const colours = partColours(view);
  const lines = useLines(client, repo, snapshot, [...view.stops, ...view.branches.flatMap((b) => b.stops)]);
  useEffect(() => {
    const el = listRef.current?.children[active] as HTMLElement | undefined;
    el?.scrollIntoView?.({ block: 'nearest' });
  }, [active]);

  const open = (stop: JourneyStop) => {
    if (stop.file && stop.line) onOpen({ file: stop.file, line: stop.line, name: stop.code?.name ?? undefined });
  };
  const card = (stop: JourneyStop, here: boolean, pick: () => void) => {
    const slot = stop.part ? colours.get(stop.part.id) : undefined;
    const code = stop.file && stop.line ? lines.get(`${stop.file}:${stop.line}`) : undefined;
    return (
      <>
        {stop.across && <div className="dt-j-across">{acrossWords(stop)}</div>}
        <div className={`dt-j-stop${here ? ' is-here' : ''}`}>
          <span className={`dt-j-pill${slot === undefined ? ' is-datum' : ` dt-j-c${slot}`}`} title={stop.part?.name ?? stop.code?.name ?? undefined}>
            {pillWords(stop)}
          </span>
          <span className="dt-j-verb">{stop.verb}</span>
          <button type="button" className="dt-j-card" onClick={pick} title={stop.code?.name ?? undefined}>
            <span className="dt-j-at">
              {stop.file ? `${stop.file}${stop.line ? `:${stop.line}` : ''}` : (stop.code?.kind ?? '')}
              {stop.code?.name && stop.part ? <span className="dt-j-name"> · {stop.code.name}</span> : null}
            </span>
            {code !== undefined && <code className="dt-j-code">{code}</code>}
            {stop.fills?.length ? (
              <span className="dt-j-fills" title={stop.fills.map((f) => (f.file ? `${f.name} at ${f.file}:${f.line}` : f.name)).join('\n')}>
                into {stop.fills.map((f) => f.name).join(', ')}
              </span>
            ) : null}
          </button>
        </div>
      </>
    );
  };

  const branches = view.branches.length;
  return (
    <div
      className="dt-journey"
      tabIndex={0}
      aria-label={`Where ${view.subject.name ?? 'it'} goes, stop by stop`}
      onKeyDown={(e) => {
        const next = stepTo(active, e.key, view.stops.length);
        if (next === active && e.key !== 'Enter') return;
        e.preventDefault();
        if (e.key === 'Enter') open(view.stops[active]);
        else setActive(next);
      }}
    >
      <ol className="dt-j-line" ref={listRef}>
        {view.stops.map((stop, i) => (
          <li key={stop.number}>
            {card(stop, i === active, () => {
              setActive(i);
              open(stop);
            })}
          </li>
        ))}
      </ol>
      <p className="dt-muted dt-small dt-j-foot">
        ← → steps through the stops
        {view.complete ? '' : ' · the walk stopped early'}
        {view.left_out ? ` · ${view.left_out} more place${view.left_out === 1 ? '' : 's'} not drawn` : ''}
      </p>
      {branches > 0 && (
        <details className="dt-j-branches">
          <summary>
            {branches} side branch{branches === 1 ? '' : 'es'}
          </summary>
          {view.branches.map((b, i) => (
            <section key={i} className="dt-j-branch">
              <p className="dt-muted dt-small">
                {b.before ? 'into' : 'off'} stop {b.at}
              </p>
              <ol className="dt-j-line">
                {b.stops.map((stop) => (
                  <li key={stop.number}>{card(stop, false, () => open(stop))}</li>
                ))}
              </ol>
            </section>
          ))}
        </details>
      )}
    </div>
  );
}

export interface JourneyOfProps extends Omit<JourneyProps, 'view'> {
  /** The field, column or contract to follow. */
  subject: string;
}

/** The journey of one subject, asked for and drawn. */
export function JourneyOf({ client, repo, snapshot, subject, onOpen }: JourneyOfProps) {
  const [state, setState] = useState<{ view: JourneyView | null; error: string | null }>({ view: null, error: null });
  useEffect(() => {
    let live = true;
    setState({ view: null, error: null });
    client
      .journey(repo, snapshot, subject)
      .then((view) => live && setState({ view, error: null }))
      .catch((e: Error) => live && setState({ view: null, error: e.message }));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, subject]);
  if (state.error) return <p className="dt-error dt-small">{state.error}</p>;
  if (!state.view) return <p className="dt-muted dt-small">Following it through the system…</p>;
  return <Journey key={subject} client={client} repo={repo} snapshot={snapshot} view={state.view} onOpen={onOpen} />;
}

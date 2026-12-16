import { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { GraphClient } from './client';
import type { ChangeMark, ChangesView, LineChange, LiveStatus, PlanConformance, PlanView } from './view';

/**
 * The live picture (`deepthought-graph view --live`): the viewer follows each
 * save of a watched workspace, marks what changed since the base it is
 * compared with (the last commit, a branch, a commit), and says when it is
 * behind. Nothing here knows the host: the state comes from `/api/live`, so
 * the standalone page, an editor's webview and an embedding page all show
 * the same thing.
 */

/** How often the live state is asked for while the viewer is open. */
export const POLL_MS = 1500;

/** What the pictures below need: the snapshot in view and the change marks. */
export interface LiveMarks {
  /** The live snapshot, when the viewer follows a workspace. */
  snapshot: string | null;
  /** Each changed box by id, when a base is set. */
  marks: Record<string, ChangeMark> | null;
  /** Links between parts that differ from the base, when a base is set. */
  lines?: LineChange[] | null;
}

export const LiveContext = createContext<LiveMarks>({ snapshot: null, marks: null, lines: null });

type DrawableBox = { id: string; members?: string[]; runs_as?: { id: string }[] };
type DrawableLine = { id: string; from: string; to: string; kind: string; reads_as: string; label?: string; members?: string[] };

/** The drawn box a part is in: the box itself, a deploy unit drawn as it, or an area holding it. */
function boxOf(boxes: DrawableBox[], part: string): string | null {
  for (const b of boxes) if (b.id === part) return b.id;
  for (const b of boxes) if (b.runs_as?.some((u) => u.id === part)) return b.id;
  for (const b of boxes) if (b.members?.includes(part)) return b.id;
  return null;
}

/**
 * The picture's lines with the links that changed since the base: a drawn
 * line that holds an added or changed link says so; a link the base had and
 * the code no longer has is drawn as a line of its own between the boxes it
 * joined, or said on the line still drawn between them. Links inside one
 * drawn box are not drawn.
 */
export function withChanges<L extends DrawableLine>(
  boxes: DrawableBox[],
  lines: L[],
  changes: LineChange[] | null | undefined,
): { lines: L[]; kinds: Map<string, 'added' | 'removed' | 'changed'> } {
  const kinds = new Map<string, 'added' | 'removed' | 'changed'>();
  if (!changes?.length) return { lines, kinds };
  const out = lines.map((l) => ({ ...l }));
  const said = new Map<string, string[]>();
  const say = (l: L, words: string, kind: 'added' | 'removed' | 'changed') => {
    said.set(l.id, [...(said.get(l.id) ?? []), words]);
    const was = kinds.get(l.id);
    kinds.set(l.id, was && was !== kind ? 'changed' : kind);
  };
  for (const c of changes) {
    if (c.change === 'removed') {
      const from = boxOf(boxes, c.from);
      const to = boxOf(boxes, c.to);
      if (!from || !to || from === to) continue;
      const same = out.find((l) => l.from === from && l.to === to);
      if (same) {
        say(same, c.words, 'changed');
        continue;
      }
      const id = `gone:${from}>${to}:${c.kind}`;
      if (out.some((l) => l.id === id)) continue;
      const ghost = { id, from, to, kind: c.kind, reads_as: c.reads_as, label: c.words, links: 0, evidence_type: 'resolved', evidence_counts: {}, rules: [], contracts: [] } as unknown as L;
      out.push(ghost);
      kinds.set(id, 'removed');
      continue;
    }
    const held = out.find((l) => l.id === c.id || l.members?.includes(c.id));
    // A new link is said once on its line: the line's own words already
    // name what flows along it.
    if (held) say(held, c.change === 'added' ? 'new' : c.words, c.change === 'added' ? 'added' : 'changed');
  }
  for (const l of out) {
    const words = [...new Set(said.get(l.id) ?? [])];
    // The change comes first, so it stays when the line's words are cut.
    if (words.length) l.label = `${words.join(' · ')} · ${l.label ?? l.reads_as ?? ''}`.replace(/ · $/, '');
  }
  return { lines: out, kinds };
}

/** ``withChanges`` with the live links of the picture's context. */
export function useChangedLines<L extends DrawableLine>(boxes: DrawableBox[], lines: L[]) {
  const { lines: changes } = useContext(LiveContext);
  return useMemo(() => withChanges(boxes, lines, changes), [boxes, lines, changes]);
}

/** The mark for a box: by its id, the declaration or path it opens, or an area's members. */
export function markFor(
  marks: Record<string, ChangeMark> | null,
  box: { id: string; open?: { component?: string | null; path?: string; symbol?: string | null } | null; members?: string[] },
): ChangeMark | null {
  if (!marks) return null;
  const own = marks[box.id] ?? (box.open?.symbol ? marks[box.open.symbol] : undefined) ?? (box.open?.path ? marks[box.open.path] : undefined);
  if (own) return own;
  if (box.members?.length) {
    const inside = box.members.map((m) => marks[m]).filter((m): m is ChangeMark => !!m);
    if (inside.length) {
      const files = inside.reduce((n, m) => Math.max(n, m.files), 0);
      return { change: 'inside', words: inside[0].words, files, declarations: inside.reduce((n, m) => n + m.declarations, 0) };
    }
  }
  return null;
}

export interface Live {
  status: LiveStatus | null;
  /** The snapshot to draw: the live one when there is one. */
  snapshot: string | null;
  changes: ChangesView | null;
  compareWith(ref: string): void;
  problem: string | null;
}

/** Follow the watched workspace of ``repo``, if the viewer watches one. */
export function useLive(client: GraphClient, repo: string | null): Live {
  const [status, setStatus] = useState<LiveStatus | null>(null);
  const [changes, setChanges] = useState<ChangesView | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const off = useRef(false);
  useEffect(() => {
    if (!client.live) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ask = () => {
      client.live!()
        .then((s) => {
          if (stop) return;
          if (s === null) {
            // Not watching: never ask again.
            off.current = true;
            setStatus(null);
            return;
          }
          setStatus((now) => (same(now, s) ? now : s));
          timer = setTimeout(ask, POLL_MS);
        })
        .catch(() => {
          if (!stop) timer = setTimeout(ask, POLL_MS * 4);
        });
    };
    ask();
    return () => {
      stop = true;
      if (timer) clearTimeout(timer);
    };
  }, [client]);
  const ours = status && status.repo_url === repo ? status : null;
  const snapshot = ours?.snapshot_id ?? null;
  const base = ours?.base.state === 'ready' ? ours.base.snapshot_id : null;
  // Saves read alone since the snapshot are marked before it is re-indexed.
  const reads = ours?.read_since?.version ?? 0;
  useEffect(() => {
    if (!client.changes || !repo || !snapshot || !base) {
      setChanges(null);
      return;
    }
    let stop = false;
    client
      .changes(repo, snapshot, base)
      .then((c) => !stop && setChanges(c))
      .catch((e: Error) => !stop && setProblem(e.message));
    return () => {
      stop = true;
    };
  }, [client, repo, snapshot, base, reads]);
  return {
    status: ours,
    snapshot,
    changes: changes && changes.snapshot_id === snapshot ? changes : null,
    problem,
    compareWith: (ref) => {
      setProblem(null);
      client.compareWith?.(ref).then((s) => s && setStatus(s)).catch((e: Error) => setProblem(e.message));
    },
  };
}

function same(a: LiveStatus | null, b: LiveStatus): boolean {
  return !!a && JSON.stringify(a) === JSON.stringify(b);
}

/** "3 s ago", "2 min ago", from an ISO time. */
export function ago(iso: string | null, now = Date.now()): string {
  if (!iso) return '';
  const s = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  return `${Math.round(s / 3600)} h ago`;
}

function fileName(path: string): string {
  return path.slice(path.lastIndexOf('/') + 1);
}

/** The bar's words for a live state, in plain language. */
export function liveWords(s: LiveStatus, now = Date.now()): { tone: string; text: string } {
  const saved = s.saved.length === 1 ? fileName(s.saved[0]) : `${s.saved.length} files`;
  if (s.state === 'starting') return { tone: 'busy', text: 'Indexing your working copy…' };
  const read = s.read_since;
  if (s.state === 'indexing' && read?.count) {
    const took = read.seconds != null ? ` in ${read.seconds} s` : '';
    return { tone: 'busy', text: `${saved} saved → code changes marked${took} → links and contracts re-indexing…` };
  }
  if (s.state === 'indexing') return { tone: 'busy', text: `${saved} saved → re-indexing… (the picture is behind)` };
  if (s.state === 'failed') return { tone: 'bad', text: `Re-index failed: ${s.error ?? 'unknown error'} (the picture is behind)` };
  const when = ago(s.indexed_at, now);
  if (s.version <= 1) return { tone: 'ok', text: `Your working copy, indexed ${when}` };
  return { tone: 'ok', text: `${saved} saved ${when} → re-indexed in ${s.seconds ?? '?'} s → picture updated` };
}

/** The base in words: "HEAD (a1b2c3d)", "main (a1b2c3d)". */
export function baseWords(s: LiveStatus): string {
  const b = s.base;
  if (b.state === 'none') return 'nothing (not a Git checkout)';
  const at = b.commit ? ` (${b.commit.slice(0, 7)})` : '';
  const name = b.ref === 'HEAD' ? 'last commit' : b.ref;
  if (b.state === 'indexing') return `${name}${at}, indexing…`;
  if (b.state === 'failed') return `${name}${at}: ${b.error ?? 'failed'}`;
  return `${name}${at}`;
}

/**
 * One line above the picture: what the picture shows (the working copy),
 * when it last followed a save, what it is compared with and how much
 * changed, and a field to compare with a branch or commit instead.
 */
export function LiveBar({ live }: { live: Live }) {
  const s = live.status;
  const [, tick] = useState(0);
  const [asking, setAsking] = useState(false);
  const [ref, setRef] = useState('');
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 5000);
    return () => clearInterval(t);
  }, []);
  if (!s) return null;
  const words = liveWords(s);
  const changed = live.changes?.summary;
  return (
    <div className={`dt-live is-${words.tone}`} role="status">
      <span className="dt-live-dot" aria-hidden="true">●</span>
      <b>Live</b>
      <span className="dt-live-words">{words.text}</span>
      <span className="dt-live-base">
        compared with{' '}
        {asking ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (ref.trim()) live.compareWith(ref.trim());
              setAsking(false);
            }}
          >
            <input
              autoFocus
              aria-label="Branch, tag or commit to compare with"
              placeholder="main, a tag or a commit"
              value={ref}
              onChange={(e) => setRef(e.target.value)}
              onBlur={() => setAsking(false)}
            />
          </form>
        ) : (
          <button type="button" className="dt-link" title="Compare with a branch, tag or commit" onClick={() => setAsking(true)}>
            {baseWords(s)}
          </button>
        )}
        {s.base.ref !== 'HEAD' && !asking && (
          <button type="button" className="dt-link" onClick={() => live.compareWith('HEAD')}>
            back to last commit
          </button>
        )}
      </span>
      {changed && (
        <span className="dt-live-count">
          {countWords(changed)}
        </span>
      )}
      {live.problem && <span className="dt-error">{live.problem}</span>}
    </div>
  );
}

/** The bar's count: files, declarations and links between parts changed. */
export function countWords(c: { files: number; declarations: number; lines?: number }): string {
  const plural = (n: number, one: string) => `${n} ${one}${n === 1 ? '' : 's'}`;
  const parts = [];
  if (c.files) parts.push(plural(c.files, 'file'), plural(c.declarations, 'declaration'));
  if (c.lines) parts.push(plural(c.lines, 'link'));
  return parts.length ? `${parts.join(' · ')} changed` : 'no changes';
}

/** The width a mark's chip takes: about 6.5 px a character at 11 px. */
const CHAR = 6.5;

/**
 * A changed box: an amber ring and a chip on its top edge with what changed
 * ("getItem", "new file"). Drawn inside the box's own group, so it never
 * moves the picture.
 */
export function ChangeRing({ box, width, height, rx = 6 }: { box: Parameters<typeof markFor>[1]; width: number; height: number; rx?: number }) {
  const { marks } = useContext(LiveContext);
  const mark = markFor(marks, box);
  if (!mark) return null;
  const text = `● ${mark.change === 'added' ? 'new' : mark.words || 'changed'}`;
  const w = Math.min(width - 8, text.length * CHAR + 14);
  const shown = w < text.length * CHAR + 14 ? `${text.slice(0, Math.max(3, Math.floor((w - 14) / CHAR) - 1))}…` : text;
  return (
    <g className={`dt-change is-${mark.change}`}>
      <title>{`Changed since the base: ${mark.words || mark.change}`}</title>
      <rect className="dt-change-ring" x={-2} y={-2} width={width + 4} height={height + 4} rx={rx + 2} />
      <g transform={`translate(${width - w - 4} -10)`}>
        <rect className="dt-change-chip" width={w} height={18} rx={9} />
        <text x={w / 2} y={13} textAnchor="middle">
          {shown}
        </text>
      </g>
    </g>
  );
}

/** The snapshot a picture's data was loaded for, so a re-index refreshes it in place. */
export function useLiveSnapshot(): string | null {
  return useContext(LiveContext).snapshot;
}

/** Plain words for a planned edit's state in a review. */
const STATES: Record<string, { sign: string; words: string; tone: string }> = {
  done: { sign: '✓', words: 'done', tone: 'ok' },
  not_done: { sign: '!', words: 'missing', tone: 'bad' },
};

/**
 * The code checked against the plan (mockup "Code vs plan"): each planned
 * edit done or missing, then what the code changes that no edit names. On
 * the live picture this is checked again on every save, against the edits
 * since the base.
 */
export function PlanCheck({ view }: { view: PlanView }) {
  const review = view.review;
  if (!review) return null;
  const notes = new Map(view.report.edits.map((e) => [e.id, e.note ?? e.resolved?.name ?? null]));
  const against = view.reviewed_against;
  const unplanned = review.done_not_planned.count;
  const unchanged = review.users_left_unchanged.count;
  return (
    <section className="dt-plan-check" aria-label="Code vs plan">
      <h4>
        Code vs plan
        <span className="dt-muted">
          {against
            ? ` · your edits since ${against.ref === 'HEAD' ? 'the last commit' : against.ref} (${against.commit.slice(0, 7)}), checked on every save`
            : ' · the change beside the plan'}
        </span>
      </h4>
      <ul>
        {review.edits.map((e) => {
          const state = STATES[e.status] ?? { sign: '?', words: e.status.replace(/_/g, ' '), tone: 'warn' };
          return (
            <li key={e.id} className={`is-${state.tone}`}>
              <b>
                {state.sign} {state.words}
              </b>{' '}
              {notes.get(e.id) ?? e.target} <span className="dt-muted">{e.target}</span>
            </li>
          );
        })}
        <li className={unplanned ? 'is-warn' : 'is-quiet'}>
          <b>? unplanned</b> {unplanned ? `${unplanned} change${unplanned === 1 ? '' : 's'} no edit names` : 'none'}
        </li>
        {unchanged > 0 && (
          <li className="is-bad">
            <b>! left as it was</b> {unchanged} user{unchanged === 1 ? '' : 's'} of changed code
          </li>
        )}
      </ul>
    </section>
  );
}

/** A step's words without its id: "e1: + add check (in a.py)" -> "+ add check (in a.py)". */
export function stepWords(change: string): string {
  return change.replace(/^[^:]+:\s*/, '');
}

/** How many entries a by-file list ("a.py: f, g") names. */
export function namedCount(rows: string[]): number {
  return rows.reduce((n, r) => n + (r.split(': ')[1]?.split(', ').length ?? 1), 0);
}

/**
 * A graph plan checked against the working copy on every save: each step
 * done or missing, the code no step proposes, and the places the plan
 * decided on that the code went against.
 */
export function GraphPlanCheck({ check }: { check: PlanConformance }) {
  const extra = namedCount(check.unplanned_added) + namedCount(check.unplanned_removed) + namedCount(check.decisions.unplanned_changed);
  const against = [...check.decisions.missed.map((p) => ({ ...p, why: 'must change, left as it was' })), ...check.decisions.contradicted.map((p) => ({ ...p, why: 'decided not affected, changed' }))];
  return (
    <section className="dt-plan-check" aria-label="Code vs plan">
      <h4>
        Code vs plan
        <span className="dt-muted"> · your working copy against the code the plan was made on, checked on every save</span>
      </h4>
      <ul>
        {check.changes.map((c) => {
          const state = STATES[c.status === 'missing' ? 'not_done' : c.status] ?? { sign: '?', words: c.status, tone: 'warn' };
          return (
            <li key={c.step} className={`is-${state.tone}`}>
              <b>
                {state.sign} {state.words}
              </b>{' '}
              {stepWords(c.change)} {c.detail && <span className="dt-muted">{c.detail}</span>}
            </li>
          );
        })}
        {against.map((p) => (
          <li key={`${p.place}:${p.why}`} className="is-bad">
            <b>! {p.why}</b> {p.name ?? p.place} <span className="dt-muted">{p.place}</span>
          </li>
        ))}
        <li className={extra ? 'is-warn' : 'is-quiet'}>
          <b>? unplanned</b> {extra ? `${extra} declaration${extra === 1 ? '' : 's'} no step proposes` : 'none'}
        </li>
      </ul>
    </section>
  );
}

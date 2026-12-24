import type { ELK } from 'elkjs/lib/elk-api';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { HostBridge } from '../bridge';
import type { GraphClient } from '../client';
import { Flows } from '../Flows';
import {
  carriers,
  clip,
  current,
  curve,
  latest,
  layOut,
  pillText,
  subLine,
  toneOf,
  travelled,
  PILL_HEIGHT,
  type PaneNode,
  type PanePicture,
  type PaneSession,
  type PaneStep,
  type PaneTrail,
  type Placed,
} from './map';
import './pane.css';

export interface LivePaneProps {
  client: GraphClient;
  bridge: HostBridge;
  elk: ELK;
  /** Where the MCP server's pane answers; '' for the page's own address. */
  base?: string;
}

const RETRY = 2000;

async function ask<T>(url: string): Promise<T> {
  const response = await fetch(url);
  const body = await response.json();
  if (!response.ok) throw new Error(body?.error ?? `request failed (${response.status})`);
  return body as T;
}

/** The session and the picture, followed as they change. */
function useSession(base: string) {
  const [session, setSession] = useState<PaneSession | null>(null);
  const [picture, setPicture] = useState<PanePicture | null>(null);
  const [lost, setLost] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    let drawing = false;
    let again = false;
    const draw = async () => {
      // One picture at a time; news that comes meanwhile asks for one more.
      if (drawing) {
        again = true;
        return;
      }
      drawing = true;
      do {
        again = false;
        try {
          const next = await ask<PanePicture>(`${base}/api/pane/picture`);
          if (!live) return;
          setPicture(next);
          setError(null);
        } catch (e) {
          if (live) setError(String((e as Error).message ?? e));
        }
      } while (again && live);
      drawing = false;
    };
    (async () => {
      let since = 0;
      while (live) {
        try {
          const next = await ask<PaneSession>(`${base}/api/pane/session?since=${since}`);
          if (!live) return;
          setLost(false);
          if (next.version !== since) {
            since = next.version;
            setSession(next);
            void draw();
          }
        } catch {
          if (!live) return;
          setLost(true);
          since = 0;
          await new Promise((r) => setTimeout(r, RETRY));
        }
      }
    })();
    return () => {
      live = false;
    };
  }, [base]);
  return { session, picture, lost, error };
}

function useSize() {
  const ref = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 700, height: 700 });
  useEffect(() => {
    if (!ref.current) return;
    const watch = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width > 0 && height > 0) setSize({ width, height });
    });
    watch.observe(ref.current);
    return () => watch.disconnect();
  }, []);
  return { ref, size };
}

/**
 * The pane beside the chat: the whole system on one map, and the agent's plan
 * growing on it. Blue is what the plan or an edit changes, red what is still open, green
 * what is new or written, orange what was decided and where the agent is
 * looking now. Tapping a part shows what the plan says there.
 */
export function LivePane({ client, bridge, elk, base = '' }: LivePaneProps) {
  const { session, picture, lost, error } = useSession(base);
  const { ref, size } = useSize();
  const [placed, setPlaced] = useState<Placed | null>(null);
  const [chosen, setChosen] = useState<string | null>(null);
  const [hover, setHover] = useState<string | null>(null);
  const nodes = useMemo(() => picture?.nodes ?? [], [picture]);
  const lines = useMemo(() => picture?.lines ?? [], [picture]);
  const decisions = useMemo(() => picture?.decisions ?? [], [picture]);
  const plan = picture?.plan ?? null;
  const steps = useMemo(() => current(session), [session]);
  const said = latest(session, 3);
  const trail = session?.trail ?? NO_TRAIL;
  const title = plan?.title ?? session?.asked ?? picture?.repo ?? 'DeepThought';

  // The layout only follows what is drawn and the shape of the pane, so a
  // change of colour or words never moves anything.
  const wide = size.width > size.height * 1.15;
  const shape = JSON.stringify([nodes.map((n) => n.id), lines.map((l) => l.id), decisions.map((d) => [d.id, d.text, d.about]), wide]);
  useEffect(() => {
    if (!nodes.length) return;
    let live = true;
    layOut(elk, nodes, lines, decisions, size)
      .then((p) => live && setPlaced(p))
      .catch(() => undefined);
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [elk, shape]);

  const node = nodes.find((n) => n.id === chosen) ?? null;
  const open = plan?.open ?? 0;
  return (
    <div className="dt-lp">
      <header className="dt-lp-head">
        <strong className="dt-lp-title" title={title}>
          {title}
        </strong>
        {plan && plan.written > 0 && (
          <span className="dt-lp-count is-written">
            {plan.written}/{plan.steps} written
          </span>
        )}
        {plan && plan.steps > 0 && (
          <span className={`dt-lp-count ${open ? 'is-open' : 'is-clear'}`}>{open ? `${open} open` : 'nothing open'}</span>
        )}
      </header>
      <div className="dt-lp-map" ref={ref}>
        {placed && nodes.length > 0 ? (
          <SystemMap
            placed={placed}
            nodes={nodes}
            lines={lines}
            decisions={decisions}
            planned={!!plan && plan.changes > 0}
            steps={steps}
            trail={trail}
            chosen={chosen}
            hover={hover}
            onHover={setHover}
            onChoose={(id) => setChosen((now) => (now === id ? null : id))}
          />
        ) : (
          <p className="dt-lp-empty">{emptyWords(picture, error)}</p>
        )}
        {!!picture?.hidden && <span className="dt-lp-hidden">+{picture.hidden} not touched</span>}
      </div>
      {node && picture?.repo && picture.snapshot && (
        <section className="dt-lp-card" aria-label={node.name}>
          <button type="button" className="dt-lp-close" aria-label="Close" onClick={() => setChosen(null)}>
            ×
          </button>
          <h2>{node.name}</h2>
          <Said node={node} bridge={bridge} />
          <Trail trail={trail[node.id]} bridge={bridge} />
          {node.group === 'part' && !node.new && (
            <Flows
              client={client}
              repo={picture.repo}
              snapshot={picture.snapshot}
              component={node.id}
              plan={plan ? `graph:${plan.id}` : undefined}
              stepsOnly
              goTo={(path, line) => bridge.openFile(path, line)}
            />
          )}
        </section>
      )}
      <footer className={`dt-lp-now${!lost && session?.steps.length && !session.waiting ? ' is-running' : ''}`} aria-live="polite">
        <i />
        {lost ? (
          <span>No chat is open here</span>
        ) : !said.length ? (
          <span>{session?.asked && !session.waiting ? 'Thinking' : 'Waiting for the first step'}</span>
        ) : (
          said.map((s) => <span key={s.n}>{s.title}</span>)
        )}
        {!lost && session?.waiting && <em>Your turn</em>}
      </footer>
    </div>
  );
}

function emptyWords(picture: PanePicture | null, error: string | null): string {
  if (error) return error;
  if (!picture) return 'Reading the system…';
  if (!picture.indexed) return 'This folder is not in DeepThought yet. Ask the agent to index it.';
  return picture.nodes?.length ? 'Drawing…' : 'Nothing to draw yet';
}

const NO_TRAIL: Record<string, PaneTrail> = {};

/** The files the agent wrote and read here. */
function Trail({ trail, bridge }: { trail?: PaneTrail; bridge: HostBridge }) {
  const files = [...(trail?.edited ?? []).map((f) => [f, true] as const), ...(trail?.read ?? []).filter((f) => !trail?.edited.includes(f)).map((f) => [f, false] as const)];
  if (!files.length) return null;
  return (
    <ul className="dt-lp-files">
      {files.map(([file, edited]) => (
        <li key={file} className={edited ? 'is-edited' : ''} title={file} onClick={bridge.canOpenFiles ? () => bridge.openFile(file, 1) : undefined}>
          {file.split('/').pop()}
        </li>
      ))}
    </ul>
  );
}

function Said({ node, bridge }: { node: PaneNode; bridge: HostBridge }) {
  const place = (file: string | null, line: number | null) =>
    file && line && bridge.canOpenFiles ? () => bridge.openFile(file, line) : undefined;
  if (!node.changes.length && !node.open.length) return null;
  return (
    <ul className="dt-lp-said">
      {node.open.map((p, i) => (
        <li key={`open-${i}`} className="is-open" title={[p.why, p.file && `${p.file}:${p.line ?? ''}`].filter(Boolean).join('\n')} onClick={place(p.file, p.line)}>
          <b>{p.name ?? p.file}</b>
        </li>
      ))}
      {node.changes.map((c, i) => (
        <li key={i} className={c.done ? 'is-done' : `is-${c.role}`} title={c.file ? `${c.file}:${c.line ?? ''}` : undefined} onClick={place(c.file, c.line)}>
          <b>{c.name}</b>
          {c.note && <span>{c.note}</span>}
        </li>
      ))}
    </ul>
  );
}

/** The least the map shows, so a system of a few parts is not drawn huge. */
const LEAST = { width: 640, height: 560 };

interface MapProps {
  placed: Placed;
  nodes: PaneNode[];
  lines: NonNullable<PanePicture['lines']>;
  decisions: NonNullable<PanePicture['decisions']>;
  planned: boolean;
  steps: PaneStep[];
  trail: Record<string, PaneTrail>;
  chosen: string | null;
  hover: string | null;
  onHover(id: string | null): void;
  onChoose(id: string): void;
}

function SystemMap({ placed, nodes, lines, decisions, planned, steps, trail, chosen, hover, onHover, onChoose }: MapProps) {
  const [view, setView] = useState({ x: 0, y: 0, zoom: 1 });
  const drag = useRef<{ x: number; y: number; moved: boolean } | null>(null);
  const svg = useRef<SVGSVGElement>(null);
  useEffect(() => setView({ x: 0, y: 0, zoom: 1 }), [placed]);
  const w = Math.max(placed.width, LEAST.width) / view.zoom;
  const h = Math.max(placed.height, LEAST.height) / view.zoom;
  const unit = useCallback(() => {
    const box = svg.current?.getBoundingClientRect();
    return box ? Math.max(w / box.width, h / box.height) : 1;
  }, [w, h]);
  useEffect(() => {
    // React listens to the wheel passively; the page must not scroll here.
    const el = svg.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      setView((v) => ({ ...v, zoom: Math.min(6, Math.max(1, v.zoom * Math.exp(-e.deltaY / 400))) }));
    };
    el.addEventListener('wheel', wheel, { passive: false });
    return () => el.removeEventListener('wheel', wheel);
  }, []);

  const touched = new Set(nodes.filter((n) => n.changes.length || n.open.length).map((n) => n.id));
  const between = carriers(nodes, lines);
  const here = new Map(steps.flatMap((s) => s.at.map((id) => [id, s.words[id] ?? ''] as const)));
  const found = new Set(steps.flatMap((s) => s.reached));
  return (
    <svg
      ref={svg}
      className="dt-lp-svg"
      role="img"
      aria-label="The system and the plan on it"
      viewBox={`${(placed.width - w) / 2 + view.x} ${(placed.height - h) / 2 + view.y} ${w} ${h}`}
      onDoubleClick={() => setView({ x: 0, y: 0, zoom: 1 })}
      onPointerDown={(e) => {
        drag.current = { x: e.clientX, y: e.clientY, moved: false };
      }}
      onPointerMove={(e) => {
        const from = drag.current;
        if (!from) return;
        const dx = e.clientX - from.x;
        const dy = e.clientY - from.y;
        if (!from.moved && Math.hypot(dx, dy) < 4) return;
        const u = unit();
        drag.current = { x: e.clientX, y: e.clientY, moved: true };
        setView((v) => ({ ...v, x: v.x - dx * u, y: v.y - dy * u }));
      }}
      onPointerUp={() => {
        // The click that ends a drag is not a tap on a part.
        setTimeout(() => (drag.current = null));
      }}
      onPointerLeave={() => (drag.current = null)}
    >
      <defs>
        <marker id="dt-lp-tip" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0,0.8 L7,4 L0,7.2" />
        </marker>
      </defs>
      {lines.map((l) => {
        const d = curve(placed.routes.get(l.id) ?? []);
        const part = (id: string) => touched.has(id) || between.has(id);
        const lit = hover ? l.from === hover || l.to === hover : planned && part(l.from) && part(l.to);
        return (
          <path key={l.id} d={d} className={`dt-lp-line${lit ? ' is-lit' : ''}${planned && !lit ? ' is-quiet' : ''}`} markerEnd="url(#dt-lp-tip)">
            {l.labels.length > 0 && <title>{l.labels.join('\n')}</title>}
          </path>
        );
      })}
      {decisions.flatMap((d) =>
        d.about.map((id) => {
          const route = placed.routes.get(`${d.id}>${id}`);
          return route && <path key={`${d.id}>${id}`} d={curve(route)} className={`dt-lp-about${hover && hover !== d.id && hover !== id ? ' is-quiet' : ''}`} />;
        }),
      )}
      {steps.flatMap((step) =>
        travelled(step, lines).map((m) => {
          const d = curve(placed.routes.get(m.id) ?? []);
          return (
            d && (
              <circle key={`${step.n}-${m.id}`} r="4" className="dt-lp-dot">
                <animateMotion path={d} dur="1.1s" repeatCount={step.state === 'running' ? 'indefinite' : 3} keyPoints={m.back ? '1;0' : '0;1'} keyTimes="0;1" calcMode="linear" fill="freeze" />
              </circle>
            )
          );
        }),
      )}
      {nodes.map((n) => {
        const at = placed.nodes.get(n.id);
        if (!at) return null;
        const tone = toneOf(n, planned && !between.has(n.id), !!trail[n.id]?.edited.length);
        // A drum's words sit under its lid.
        const mid = at.height / 2 + (n.group === 'data' ? 4 : 0);
        const room = Math.floor((at.width - 14) / 5.9);
        // Where the agent is now, the file it is at; else what the plan says.
        const sub = clip(here.get(n.id) || '', room) || subLine(n, room);
        const now = here.has(n.id) ? ' is-here' : found.has(n.id) ? ' is-found' : trail[n.id] ? ' is-seen' : '';
        return (
          <g
            key={n.id}
            className={`dt-lp-node is-${tone} is-${n.group}${now}${chosen === n.id ? ' is-chosen' : ''}`}
            style={{ transform: `translate(${at.x}px, ${at.y}px)` }}
            tabIndex={0}
            role="button"
            aria-label={`${n.name}${sub ? `: ${sub}` : ''}`}
            onClick={() => !drag.current?.moved && onChoose(n.id)}
            onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && onChoose(n.id)}
            onPointerEnter={() => onHover(n.id)}
            onPointerLeave={() => onHover(null)}
          >
            <Shape group={n.group} width={at.width} height={at.height} />
            <text x={at.width / 2} y={sub ? mid - 3 : mid + 5} className="dt-lp-name">
              {clip(n.name, 22)}
            </text>
            {sub && (
              <text x={at.width / 2} y={mid + 13} className="dt-lp-sub">
                {sub}
              </text>
            )}
            {tone === 'done' && (
              <g className="dt-lp-check" transform={`translate(${at.width - 4}, 4)`}>
                <circle r="8" />
                <path d="M-3.4,0.2 L-1,2.8 L3.6,-2.6" />
              </g>
            )}
          </g>
        );
      })}
      {decisions.map((d) => {
        const at = placed.nodes.get(d.id);
        return (
          at && (
            <g key={d.id} className="dt-lp-pill" style={{ transform: `translate(${at.x}px, ${at.y}px)` }} onPointerEnter={() => onHover(d.id)} onPointerLeave={() => onHover(null)}>
              <title>{d.text}</title>
              <rect width={at.width} height={at.height} rx={PILL_HEIGHT / 2} />
              <text x={at.width / 2} y={at.height / 2 + 4.3}>
                {pillText(d)}
              </text>
            </g>
          )
        );
      })}
    </svg>
  );
}

/** A part is a box; data at rest or on its way is a drum. */
function Shape({ group, width: w, height: h }: { group: PaneNode['group']; width: number; height: number }) {
  if (group === 'part') return <rect className="dt-lp-shape" width={w} height={h} rx="7" />;
  const r = 5;
  return (
    <>
      <path className="dt-lp-shape" d={`M0,${r} A${w / 2},${r} 0 0 1 ${w},${r} V${h - r} A${w / 2},${r} 0 0 1 0,${h - r} Z`} />
      <path className="dt-lp-lid" d={`M0,${r} A${w / 2},${r} 0 0 0 ${w},${r}`} />
    </>
  );
}

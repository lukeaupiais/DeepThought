import type { ReactElement } from 'react';
import { textWidth, wrap } from './text';
import { OverlayPicture, overlayWords } from './Overlay';
import { DECISIONS, PLANNED, type DecisionRole, type OverlayEntry, type PlanPlace, type PlanView } from './view';

/** A step of a plan kept in the graph, as the planner wrote it. */
interface PlanStep {
  step_id?: string;
  op?: string;
  target?: string;
  note?: string | null;
  replacement?: string | null;
}

const OP_WORDS: Record<string, string> = {
  change_signature: 'Change the signature of',
  change_behavior: 'Change what it does:',
  change_behaviour: 'Change what it does:',
  rename: 'Rename',
  remove: 'Remove',
  move: 'Move',
  replace: 'Replace',
  add: 'Add',
};

/** Why the plan reaches a place, in words. */
export function reachedWords(place: Pick<PlanPlace, 'kind' | 'edits'>): string {
  const steps = place.edits.length ? `step ${place.edits.join(', ')}` : 'a step';
  switch (place.kind) {
    case 'step':
      return `what ${steps} changes`;
    case 'forced':
      return `must change with ${steps}`;
    case 'member':
      return `part of what ${steps} takes away`;
    case 'retest':
      return `uses what ${steps} changes: check it still works`;
    case 'covered':
      return `handled by ${steps}`;
    default:
      return `reached by ${steps}`;
  }
}

/** The part of the system a place sits in, as the server names it. */
function partOf(p: PlanPlace): string {
  const named = (p as PlanPlace & { component_name?: string | null }).component_name;
  if (named) return named.split('/').pop() || named;
  return p.file ? `${p.file.split('/').slice(0, -1).join('/') || p.file}/` : 'outside any part';
}

/**
 * The plan drawn as what it is in the graph: the plan node, its step nodes,
 * and the parts of the system its steps reach, each saying in words what was
 * decided there. A line runs from a step to each part it reaches.
 */
export function PlanGraph({ view, steps, width, onPart }: { view: PlanView; steps: PlanStep[]; width: number; onPart?(part: string): void }) {
  const W = Math.max(320, Math.min(width, 900));
  const parts = new Map<string, Record<string, number>>();
  const reach = new Map<string, Set<string>>();
  for (const p of view.places) {
    const part = partOf(p);
    const c = parts.get(part) ?? {};
    c[p.role] = (c[p.role] ?? 0) + 1;
    parts.set(part, c);
    for (const e of p.edits) {
      if (!reach.has(e)) reach.set(e, new Set());
      reach.get(e)!.add(part);
    }
  }
  const stepIds = steps.map((s, i) => s.step_id ?? `s-${i + 1}`);
  // Each part hangs under the first step that reaches it, like a tree: no
  // line crosses another, and a part a later step also reaches says so.
  const firstStep = (part: string) => {
    const i = stepIds.findIndex((id) => reach.get(id)?.has(part));
    return i < 0 ? 0 : i;
  };
  const urgent = (c: Record<string, number>) => -((c.open ?? 0) * 1000 + (c.change ?? 0));
  const order = [...parts.entries()].sort((a, b) => firstStep(a[0]) - firstStep(b[0]) || urgent(a[1]) - urgent(b[1]) || a[0].localeCompare(b[0]));
  const gap = 12;
  const columns = Math.max(1, stepIds.length);
  const sw = Math.min(260, (W - gap * (columns - 1)) / columns);
  const title = view.report.title ?? view.name;
  const tone = (c: Record<string, number>) => DECISIONS.find((d) => c[d.role])?.tone ?? 'quiet';
  const proposedOf = new Map(((view.report as unknown as { overlay?: OverlayEntry[] }).overlay ?? []).map((e) => [e.step, overlayWords(e)]));
  const stepWords = (st: PlanStep, id: string) => proposedOf.get(id) ?? st.target ?? '';
  const partWords = (c: Record<string, number>) => DECISIONS.filter((d) => c[d.role]).map((d) => `${c[d.role]} ${d.words}`).join(' · ');
  if (sw < 150) {
    // Too many steps for columns side by side: the same tree as an outline,
    // each step on its own row with the parts it reaches indented under it.
    const planH = 48;
    const rows: ReactElement[] = [];
    const lines: ReactElement[] = [];
    let y = planH + 16;
    const stepXs = 22;
    const partXs = 46;
    let lastStepMid = planH;
    stepIds.forEach((id, col) => {
      const st = steps[col];
      const sh = 44;
      rows.push(
        <g key={`s${id}`} className="dt-pg-step" transform={`translate(${stepXs} ${y})`}>
          <rect width={W - stepXs} height={sh} rx={8} />
          <text x={10} y={17} className="dt-pg-kind">STEP {id} · {(st.op ?? '').replace(/_/g, ' ')}</text>
          <text x={10} y={34} className="dt-pg-name dt-pg-small">{wrap(stepWords(st, id), W - stepXs - 20, 12.5, 600, 1)[0]}</text>
        </g>,
      );
      lines.push(<line key={`a${id}`} className="dt-pg-line" x1={8} y1={y + sh / 2} x2={stepXs} y2={y + sh / 2} markerEnd="url(#dt-pg-head)" />);
      lastStepMid = y + sh / 2;
      const top = y + sh;
      y += sh + 8;
      const mine = order.filter(([part]) => firstStep(part) === col);
      let lastMid = 0;
      for (const [part, c] of mine) {
        const ph2 = 46;
        const also = stepIds.filter((other, i) => i !== col && reach.get(other)?.has(part));
        rows.push(
          <g key={`p${part}`} className={`dt-pg-part is-${tone(c)}`} transform={`translate(${partXs} ${y})`} role="button" tabIndex={0} onClick={() => onPart?.(part)}>
            <rect width={W - partXs} height={ph2} rx={8} />
            <text x={10} y={19} className="dt-pg-name">{wrap(part, W - partXs - 20, 14, 600, 1)[0]}</text>
            <text x={10} y={36} className="dt-pg-words">{wrap(`${partWords(c)}${also.length ? ` · also by ${also.join(', ')}` : ''}`, W - partXs - 20, 12, 600, 1)[0]}</text>
          </g>,
        );
        lastMid = y + ph2 / 2;
        lines.push(<line key={`b${part}`} className="dt-pg-line" x1={stepXs + 12} y1={lastMid} x2={partXs} y2={lastMid} markerEnd="url(#dt-pg-head)" />);
        y += ph2 + 8;
      }
      if (mine.length) lines.push(<line key={`v${id}`} className="dt-pg-line" x1={stepXs + 12} y1={top} x2={stepXs + 12} y2={lastMid} />);
      y += 6;
    });
    lines.push(<line key="spine" className="dt-pg-line" x1={8} y1={planH} x2={8} y2={lastStepMid} />);
    return (
      <svg className="dt-plan-graph" viewBox={`0 0 ${W} ${y}`} role="img" aria-label="The plan, its steps and the parts they reach">
        <defs>
          <marker id="dt-pg-head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M0 0L10 5L0 10z" />
          </marker>
        </defs>
        {lines}
        <g className="dt-pg-plan">
          <rect width={W} height={planH} rx={8} />
          <text x={W / 2} y={19} textAnchor="middle" className="dt-pg-kind">PLAN</text>
          <text x={W / 2} y={37} textAnchor="middle" className="dt-pg-name">{wrap(title, W - 20, 14, 600, 1)[0]}</text>
        </g>
        {rows}
      </svg>
    );
  }
  const stepX = (i: number) => (W - (columns * sw + (columns - 1) * gap)) / 2 + i * (sw + gap);
  const planH = 48;
  const stepY = planH + 40;
  const stepH = 58;
  const indent = 18;
  const pw = sw - indent;
  const ph = 66;
  const placed = new Map<string, { x: number; y: number; col: number }>();
  const depth = new Array(columns).fill(0);
  for (const [part] of order) {
    const col = firstStep(part);
    placed.set(part, { x: stepX(col) + indent, y: stepY + stepH + 24 + depth[col] * (ph + 14), col });
    depth[col] += 1;
  }
  const H = stepY + stepH + 24 + Math.max(1, ...depth) * (ph + 14);
  const spineX = (col: number) => stepX(col) + 8;
  return (
    <svg className="dt-plan-graph" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`The plan, its steps and the parts they reach`}>
      <defs>
        <marker id="dt-pg-head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M0 0L10 5L0 10z" />
        </marker>
      </defs>
      {stepIds.map((_, i) => (
        <line key={`pl${i}`} className="dt-pg-line" x1={W / 2} y1={planH} x2={stepX(i) + sw / 2} y2={stepY} markerEnd="url(#dt-pg-head)" />
      ))}
      {stepIds.map((id, col) => {
        const mine = order.filter(([part]) => placed.get(part)!.col === col);
        if (!mine.length) return null;
        const last = placed.get(mine[mine.length - 1][0])!;
        return (
          <g key={`sp${id}`}>
            <line className="dt-pg-line" x1={spineX(col)} y1={stepY + stepH} x2={spineX(col)} y2={last.y + ph / 2} />
            {mine.map(([part]) => {
              const at = placed.get(part)!;
              return <line key={part} className="dt-pg-line" x1={spineX(col)} y1={at.y + ph / 2} x2={at.x} y2={at.y + ph / 2} markerEnd="url(#dt-pg-head)" />;
            })}
          </g>
        );
      })}
      <g className="dt-pg-plan" transform={`translate(${(W - Math.min(W, 520)) / 2} 0)`}>
        <rect width={Math.min(W, 520)} height={planH} rx={8} />
        <text x={Math.min(W, 520) / 2} y={19} textAnchor="middle" className="dt-pg-kind">PLAN</text>
        <text x={Math.min(W, 520) / 2} y={37} textAnchor="middle" className="dt-pg-name">
          {wrap(title, Math.min(W, 520) - 20, 14, 600, 1)[0]}
        </text>
      </g>
      {steps.map((s, i) => {
        const lines = wrap(stepWords(s, stepIds[i]), sw - 16, 12.5, 600, 2);
        return (
          <g key={stepIds[i]} className="dt-pg-step" transform={`translate(${stepX(i)} ${stepY})`}>
            <rect width={sw} height={stepH} rx={8} />
            <text x={sw / 2} y={16} textAnchor="middle" className="dt-pg-kind">STEP {stepIds[i]} · {(s.op ?? '').replace(/_/g, ' ')}</text>
            {lines.map((l, k) => (
              <text key={k} x={sw / 2} y={33 + k * 15} textAnchor="middle" className="dt-pg-name dt-pg-small">
                {l}
              </text>
            ))}
          </g>
        );
      })}
      {order.map(([part, c]) => {
        const at = placed.get(part)!;
        const also = stepIds.filter((id, i) => i !== at.col && reach.get(id)?.has(part));
        const words = DECISIONS.filter((d) => c[d.role]).map((d) => `${c[d.role]} ${d.words}`);
        const lines: string[] = [];
        for (const w of words) {
          const last = lines[lines.length - 1];
          if (last && textWidth(`${last} · ${w}`, 12, 600) < pw - 16) lines[lines.length - 1] = `${last} · ${w}`;
          else lines.push(w);
        }
        return (
          <g key={part} className={`dt-pg-part is-${tone(c)}`} transform={`translate(${at.x} ${at.y})`} role="button" tabIndex={0} onClick={() => onPart?.(part)}>
            <rect width={pw} height={ph} rx={8} />
            <text x={pw / 2} y={20} textAnchor="middle" className="dt-pg-name">
              {wrap(part, pw - 12, 14, 600, 1)[0]}
            </text>
            {[...lines.slice(0, also.length ? 1 : 2), ...(also.length ? [`also reached by ${also.join(', ')}`] : [])].map((l, k) => (
              <text key={k} x={pw / 2} y={39 + k * 15} textAnchor="middle" className={k < lines.length && !(also.length && k === 1) ? 'dt-pg-words' : 'dt-pg-words dt-pg-also'}>
                {l}
              </text>
            ))}
          </g>
        );
      })}
    </svg>
  );
}

const HEADINGS: Record<DecisionRole, { title: string; none: string }> = {
  open: { title: 'Needs a decision', none: '' },
  change: { title: 'Will change', none: '' },
  covered: { title: 'Already handled by a step', none: '' },
  not_affected: { title: 'Checked: not affected', none: '' },
};

function fileLine(p: PlanPlace): string {
  const short = (p.file ?? '').split('/').slice(-2).join('/');
  return p.line ? `${short}:${p.line}` : short;
}

/**
 * A plan read first, before any picture: what it means to change, its steps,
 * and every place it reaches grouped by the decision on it, open first, each
 * with why it is reached and the reason for its decision. A place opens its code.
 */
export function PlanPage({
  view,
  onPlace,
  onMap,
  width,
}: {
  view: PlanView;
  onPlace(place: PlanPlace): void;
  onMap(): void;
  width?: number;
}) {
  const report = view.report as unknown as {
    title?: string;
    branch?: string;
    steps?: PlanStep[];
    summary?: { other_snapshot?: boolean; planned?: Record<string, number> };
    overlay?: OverlayEntry[];
  };
  const overlay = report.overlay ?? [];
  const planned = report.summary?.planned ?? {};
  const proposes = PLANNED.filter((p) => planned[p.role]).map((p) => `${planned[p.role]} ${p.role === 'added' ? 'new' : p.words}`);
  const steps = report.steps ?? [];
  const groups = DECISIONS.map((d) => ({ ...d, places: view.places.filter((p) => p.role === d.role) })).filter((g) => g.places.length);
  const open = view.places.filter((p) => p.role === 'open').length;
  return (
    <div className="dt-plan">
      <p className="dt-plan-kicker">Plan · {report.branch === 'main' ? 'accepted' : 'draft, not yet accepted'}</p>
      <h2 className="dt-panel-title">{report.title ?? view.name}</h2>
      <p className="dt-plan-lede">
        {steps.length} step{steps.length === 1 ? '' : 's'} reach{steps.length === 1 ? 'es' : ''} {view.places.length} place
        {view.places.length === 1 ? '' : 's'} in the code.{' '}
        {open ? (
          <b className="dt-plan-open">
            {open} still need{open === 1 ? 's' : ''} a decision.
          </b>
        ) : (
          'Every place has a decision.'
        )}
      </p>
      {proposes.length > 0 && (
        <p className="dt-plan-lede">
          It proposes code: <b>{proposes.join(', ')}</b>.
        </p>
      )}
      {report.summary?.other_snapshot && <p className="dt-muted dt-small">Made on an older snapshot of the code.</p>}
      <PlanGraph
        view={view}
        steps={steps}
        width={width ?? 360}
      />
      {overlay.length > 0 && (
        <section className="dt-code-section">
          <h3>Proposed code · {overlay.length}</h3>
          <p className="dt-ov-key">
            <span className="dt-ov-node is-add">new</span>
            <span className="dt-ov-node is-gone"><b>removed</b></span>
            <span className="dt-ov-node is-change">changed</span>
            <span>Nothing here is in the code yet: it is what the plan says the code should become.</span>
          </p>
          <div className="dt-ov-list">
            {overlay.map((e, i) => {
              const file = e.node?.file ?? e.anchor ?? null;
              const line = e.node?.line ?? null;
              return (
                <button
                  key={`${e.step}-${i}`}
                  type="button"
                  className="dt-ov-row"
                  aria-label={overlayWords(e)}
                  disabled={!file || !line}
                  onClick={() => file && line && onPlace({ file, line, name: e.node?.name ?? null, role: 'change', kind: 'step', edits: [e.step], reason: '', evidence_type: null } as PlanPlace)}
                >
                  <div className="dt-ov-step">
                    Step {e.step} · {overlayWords(e)}
                    {e.component_name ? ` · in ${e.component_name.split('/').pop()}` : ''}
                  </div>
                  <OverlayPicture entry={e} />
                  {e.name_taken_in && <div className="dt-muted dt-small">The name is already used in {e.name_taken_in}.</div>}
                </button>
              );
            })}
          </div>
        </section>
      )}
      <section className="dt-code-section">
        <h3>Steps</h3>
        <ol className="dt-plan-steps">
          {steps.map((s, i) => (
            <li key={s.step_id ?? i}>
              <span className="dt-muted">{s.step_id ?? `s-${i + 1}`}</span> {OP_WORDS[s.op ?? ''] ?? s.op} <b>{s.target}</b>
              {s.note ? <div className="dt-muted dt-small">{s.note}</div> : null}
            </li>
          ))}
        </ol>
      </section>
      {groups.map((g) => (
        <section key={g.role} className="dt-code-section">
          <h3>
            <span className={`dt-plan-dot is-${g.tone}`} aria-hidden="true" />
            {HEADINGS[g.role].title} · {g.places.length}
          </h3>
          {g.places.map((p, i) => (
            <button key={i} type="button" className={`dt-rowbtn dt-plan-row is-${g.tone}`} disabled={!p.file || !p.line} onClick={() => onPlace(p)}>
              <span className="dt-rowbtn-t">
                <b>{p.name ?? fileLine(p)}</b>
                <small>{fileLine(p)} · {reachedWords(p)}</small>
                {p.reason ? <small className="dt-plan-reason">“{p.reason}”</small> : null}
              </span>
              <span className="dt-rowbtn-c" aria-hidden="true">›</span>
            </button>
          ))}
        </section>
      ))}
      <button type="button" className="dt-openbar" onClick={onMap}>
        See where this sits in the system ↓
      </button>
    </div>
  );
}

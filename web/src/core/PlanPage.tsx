import { useState } from 'react';
import type { OverlayEntry, PlanPlace, PlanView } from './view';

/**
 * A plan read one idea at a time (docs/viewer-levels.md, "Plans"):
 *
 * 1. the plan in a sentence and four large numbers, with one next action;
 * 2. its steps, one line each with what is left to decide; a step opens to
 *    the parts of the system it reaches, a part to its places;
 * 3. a place opens its code, where the decision and the proposed change sit.
 *
 * Two colours carry meaning: red for what still needs a decision, the accent
 * for what the plan changes. Nothing else is coloured.
 */

/** A step of a plan kept in the graph, as the planner wrote it. */
export interface PlanStep {
  step_id?: string;
  op?: string;
  target?: string;
  note?: string | null;
  replacement?: string | null;
}

/** The part of the system a place sits in. */
export function partOf(p: PlanPlace): string {
  const named = (p as PlanPlace & { component_name?: string | null }).component_name;
  if (named) return named.split('/').pop() || named;
  return p.file ? `${p.file.split('/').slice(0, -1).join('/') || p.file}/` : 'outside any part';
}

/** The last part of a name: "pkg.Service/Convert" -> "Convert". */
function short(name: string | null | undefined): string {
  if (!name) return '?';
  const parts = name.split(/[/.:]/).filter(Boolean);
  return parts[parts.length - 1] ?? name;
}

const OP_MARK: Record<string, string> = {
  add: '+', remove: '−', modify: '~', replace: '−', link: '→', unlink: '↛',
  change_signature: '~', change_behavior: '~', change_behaviour: '~', rename: '~', move: '~',
};

/** A step in a mark and a name or two, nothing more: "~ Convert", "→ convert → roundToCents". */
function stepWords(step: PlanStep, overlay: OverlayEntry[]): string {
  const e = overlay.find((x) => x.step === step.step_id);
  if (e) {
    const x = short(e.node?.name ?? e.target ?? e.name);
    switch (e.op) {
      case 'add':
        return `+ ${short(e.name ?? x)}`;
      case 'replace':
        return `− ${x}  + ${short(e.to)}`;
      case 'link':
      case 'unlink':
        return `${OP_MARK[e.op]} ${x} → ${e.links.map((l) => short(l.to)).join(', ')}`;
      case 'modify':
        return `~ ${x}${e.to ? ` → ${short(e.to)}` : ''}`;
      default:
        return `${OP_MARK[e.op] ?? ''} ${x}`.trim();
    }
  }
  return `${OP_MARK[step.op ?? ''] ?? '~'} ${short(step.target)}`;
}

function OpenCount({ places }: { places: PlanPlace[] }) {
  const n = places.filter((p) => p.role === 'open').length;
  return n ? <span className="dt-plan-count">{n}</span> : null;
}

export function PlanPage({
  view,
  onPlace,
  onMap,
}: {
  view: PlanView;
  onPlace(place: PlanPlace): void;
  onMap(): void;
  width?: number;
}) {
  const report = view.report as unknown as { title?: string; steps?: PlanStep[]; overlay?: OverlayEntry[] };
  const [onlyOpen, setOnlyOpen] = useState(false);
  const [step, setStep] = useState<string | null>(null);
  const [part, setPart] = useState<string | null>(null);
  const steps = report.steps ?? [];
  const overlay = report.overlay ?? [];
  const places = view.places;
  const open = places.filter((p) => p.role === 'open');
  const change = places.filter((p) => p.role === 'change');

  const placeRow = (p: PlanPlace, i: number) => (
    <button key={`${p.file}:${p.line}:${i}`} type="button" className={`dt-plan-place is-${p.role}`} disabled={!p.file || !p.line} onClick={() => onPlace(p)}>
      {short(p.name ?? p.file)}
    </button>
  );

  return (
    <div className="dt-plan">
      <div className="dt-plan-head">
        <h2 className="dt-plan-title">{report.title ?? view.name}</h2>
        <button type="button" className="dt-linkbtn" onClick={onMap}>Map</button>
      </div>
      <div className="dt-plan-tiles">
        <button type="button" className={`dt-plan-tile is-${open.length ? 'open' : 'none'}${onlyOpen ? ' is-on' : ''}`} aria-pressed={onlyOpen} onClick={() => setOnlyOpen(!onlyOpen)}>
          <b>{open.length}</b>
          <span>open</span>
        </button>
        <button type="button" className={`dt-plan-tile is-${change.length ? 'plan' : 'none'}`} onClick={() => setOnlyOpen(false)}>
          <b>{change.length}</b>
          <span>change</span>
        </button>
      </div>
      {onlyOpen ? (
        <div className="dt-plan-places">{open.map((p, i) => placeRow(p, i))}</div>
      ) : (
        <ol className="dt-plan-stepl">
          {steps.map((s, i) => {
            const id = s.step_id ?? `s-${i + 1}`;
            const mine = places.filter((p) => p.edits.includes(id));
            const expanded = step === id;
            const myParts = [...new Set(mine.map(partOf))];
            return (
              <li key={id} className={expanded ? 'is-expanded' : ''}>
                <button type="button" className="dt-plan-steprow" aria-expanded={expanded} onClick={() => { setStep(expanded ? null : id); setPart(null); }}>
                  <span className="dt-plan-steptext">{stepWords(s, overlay)}</span>
                  <OpenCount places={mine} />
                </button>
                {expanded && (
                  <div className="dt-plan-stepbody">
                    {myParts.map((name) => {
                      const here = mine.filter((p) => partOf(p) === name);
                      const shown = part === `${id}|${name}`;
                      return (
                        <div key={name} className="dt-plan-part">
                          <button type="button" className="dt-plan-partrow" aria-expanded={shown} onClick={() => setPart(shown ? null : `${id}|${name}`)}>
                            <span>{name}</span>
                            <OpenCount places={here} />
                          </button>
                          {shown && <div className="dt-plan-places">{here.map((p, k) => placeRow(p, k))}</div>}
                        </div>
                      );
                    })}
                  </div>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}

import { useState } from 'react';
import { overlayWords } from './Overlay';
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

const OP_WORDS: Record<string, string> = {
  change_signature: '~ modify signature of',
  change_behavior: '~ modify behaviour of',
  change_behaviour: '~ modify behaviour of',
  rename: '~ modify name of',
  remove: '− remove',
  move: '~ modify place of',
  replace: '− remove',
  add: '+ add',
  link: '→ link',
  unlink: '↛ unlink',
};

/** Why a place is in the plan (docs/plan-vocabulary.md): planned, must change or re-test. */
export function reachedWords(place: Pick<PlanPlace, 'kind' | 'edits'>, order: string[] = []): string {
  // Steps read by their number in the list when the order is known.
  const num = (id: string) => (order.includes(id) ? String(order.indexOf(id) + 1) : id);
  const steps = place.edits.length ? `step ${place.edits.map(num).join(', ')}` : 'a step';
  switch (place.kind) {
    case 'step':
      return `planned · ${steps}`;
    case 'forced':
    case 'member':
      return `must change · ${steps}`;
    case 'retest':
      return `re-test · ${steps}`;
    default:
      return steps;
  }
}

/** The part of the system a place sits in. */
export function partOf(p: PlanPlace): string {
  const named = (p as PlanPlace & { component_name?: string | null }).component_name;
  if (named) return named.split('/').pop() || named;
  return p.file ? `${p.file.split('/').slice(0, -1).join('/') || p.file}/` : 'outside any part';
}

const DECIDED: Record<string, string> = {
  open: 'open',
  change: 'change',
  covered: 'covered',
  not_affected: 'not affected',
};

function stepWords(step: PlanStep, overlay: OverlayEntry[]): string {
  const proposed = overlay.find((e) => e.step === step.step_id);
  if (proposed) return overlayWords(proposed);
  return `${OP_WORDS[step.op ?? ''] ?? step.op ?? ''} ${step.target ?? ''}`.trim();
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** What is left on a set of places, in the fewest words: "2 open", else "done". */
function leftWords(places: PlanPlace[]): { text: string; open: boolean } {
  const open = places.filter((p) => p.role === 'open').length;
  if (open) return { text: `${open} open`, open: true };
  return { text: places.length ? 'all decided' : 'nothing reached', open: false };
}

type Stage = { kind: 'summary' } | { kind: 'steps' } | { kind: 'open' };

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
  const report = view.report as unknown as {
    title?: string;
    branch?: string;
    steps?: PlanStep[];
    summary?: { other_snapshot?: boolean; planned?: Record<string, number> };
    overlay?: OverlayEntry[];
  };
  const [stage, setStage] = useState<Stage>({ kind: 'summary' });
  const [step, setStep] = useState<string | null>(null);
  const [part, setPart] = useState<string | null>(null);
  const steps = report.steps ?? [];
  const order = steps.map((s, i) => s.step_id ?? `s-${i + 1}`);
  const overlay = report.overlay ?? [];
  const planned = report.summary?.planned ?? {};
  const places = view.places;
  const open = places.filter((p) => p.role === 'open');
  const change = places.filter((p) => p.role === 'change');
  const parts = new Set(places.map(partOf));
  const title = report.title ?? view.name;
  const draft = report.branch !== 'main';

  const header = (
    <>
      <p className="dt-plan-kicker">{draft ? 'Plan · draft' : 'Plan · accepted'}</p>
      <h2 className="dt-plan-title">{title}</h2>
    </>
  );

  if (stage.kind === 'summary') {
    const tiles = [
      { n: open.length, words: 'open', tone: 'open', go: () => setStage({ kind: 'open' }) },
      { n: change.length, words: 'change', tone: 'plan', go: () => setStage({ kind: 'steps' }) },
      { n: planned.added ?? 0, words: 'add', tone: 'plan', go: () => setStage({ kind: 'steps' }) },
      { n: planned.removed ?? 0, words: 'remove', tone: 'plan', go: () => setStage({ kind: 'steps' }) },
    ].filter((_, i) => i < 2 || overlay.length > 0);
    return (
      <div className="dt-plan">
        {header}
        <p className="dt-plan-sentence">
          {plural(steps.length, 'step')} reach {plural(places.length, 'place')} in {plural(parts.size, 'part')} of the system.
        </p>
        <div className="dt-plan-tiles">
          {tiles.map((t) => (
            <button key={t.words} type="button" className={`dt-plan-tile is-${t.n ? t.tone : 'none'}`} onClick={t.go}>
              <b>{t.n}</b>
              <span>{t.words}</span>
            </button>
          ))}
        </div>
        {open.length > 0 ? (
          <button type="button" className="dt-plan-next" onClick={() => setStage({ kind: 'open' })}>
            Decide the {plural(open.length, 'open place')}
          </button>
        ) : (
          <button type="button" className="dt-plan-next" onClick={() => setStage({ kind: 'steps' })}>
            Go through the steps
          </button>
        )}
        <p className="dt-plan-more">
          <button type="button" className="dt-linkbtn" onClick={() => setStage({ kind: 'steps' })}>
            See the {plural(steps.length, 'step')}
          </button>
          <button type="button" className="dt-linkbtn" onClick={onMap}>
            Show it on the map
          </button>
        </p>
        {report.summary?.other_snapshot && <p className="dt-muted dt-small">Made on an older snapshot of the code.</p>}
      </div>
    );
  }

  const back = (
    <button type="button" className="dt-plan-back" onClick={() => setStage({ kind: 'summary' })}>
      ‹ {title.length > 40 ? 'The plan' : title}
    </button>
  );

  const placeRow = (p: PlanPlace, i: number, why = false) => (
    <button key={`${p.file}:${p.line}:${i}`} type="button" className={`dt-plan-place${p.role === 'open' ? ' is-open' : ''}`} disabled={!p.file || !p.line} onClick={() => onPlace(p)}>
      <span className="dt-plan-place-t">
        <b>{p.name ?? p.file}</b>
        <small>{why ? reachedWords(p, order) : DECIDED[p.role] ?? p.role}</small>
      </span>
      <span aria-hidden="true">›</span>
    </button>
  );

  if (stage.kind === 'open') {
    const byPart = new Map<string, PlanPlace[]>();
    for (const p of open) byPart.set(partOf(p), [...(byPart.get(partOf(p)) ?? []), p]);
    return (
      <div className="dt-plan">
        {back}
        <h2 className="dt-plan-title">{plural(open.length, 'open place')}</h2>
        <p className="dt-plan-sentence">Each needs a decision. Tap one to see its code.</p>
        {[...byPart.entries()].map(([name, ps]) => (
          <section key={name} className="dt-plan-group">
            <h3>{name}</h3>
            {ps.map((p, i) => placeRow(p, i, true))}
          </section>
        ))}
        {open.length === 0 && <p className="dt-plan-sentence">Every place has a decision.</p>}
      </div>
    );
  }

  return (
    <div className="dt-plan">
      {back}
      <h2 className="dt-plan-title">{plural(steps.length, 'step')}</h2>
      <ol className="dt-plan-stepl">
        {steps.map((s, i) => {
          const id = s.step_id ?? `s-${i + 1}`;
          const mine = places.filter((p) => p.edits.includes(id));
          const left = leftWords(mine);
          const expanded = step === id;
          const myParts = [...new Set(mine.map(partOf))];
          return (
            <li key={id} className={expanded ? 'is-expanded' : ''}>
              <button type="button" className="dt-plan-steprow" aria-expanded={expanded} onClick={() => { setStep(expanded ? null : id); setPart(null); }}>
                <span className="dt-plan-num">{i + 1}</span>
                <span className="dt-plan-steptext">{stepWords(s, overlay)}</span>
                <span className={`dt-plan-left${left.open ? ' is-open' : ''}`}>{left.text}</span>
              </button>
              {expanded && (
                <div className="dt-plan-stepbody">
                  {s.note && <p className="dt-plan-note">{s.note}</p>}
                  {myParts.length === 0 && <p className="dt-muted dt-small">It reaches no other code.</p>}
                  {myParts.map((name) => {
                    const here = mine.filter((p) => partOf(p) === name);
                    const l = leftWords(here);
                    const shown = part === `${id}|${name}`;
                    return (
                      <div key={name} className="dt-plan-part">
                        <button type="button" className="dt-plan-partrow" aria-expanded={shown} onClick={() => setPart(shown ? null : `${id}|${name}`)}>
                          <span>{name}</span>
                          <span className={`dt-plan-left${l.open ? ' is-open' : ''}`}>
                            {plural(here.length, 'place')}
                            {l.open ? ` · ${l.text}` : ''}
                          </span>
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
    </div>
  );
}

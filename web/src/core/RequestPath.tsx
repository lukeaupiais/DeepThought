import type { PathBox, PathLeg, RequestPathView } from './view';
import { contractKindWords } from './view';
import { shortName } from './names';
import { wrap } from './text';

/** One box of the path and the legs that leave it, beside it. */
export interface PathStop {
  box: PathBox;
  legs: PathLeg[];
  /** The leg whose request brought the walk here. */
  via: PathLeg | null;
  /** The walk is back in a box it already showed, after following a branch. */
  again: boolean;
}

/**
 * The path as a column of stops: a leg the walk followed into its handler
 * moves down to a new box; a leg it did not follow (a store written, a
 * request whose handler sends nothing on) stays beside its sender and names
 * where it goes. After a branch, the sender is drawn again.
 */
export function pathStops(view: Pick<RequestPathView, 'start' | 'legs'>): PathStop[] {
  let current: PathStop = { box: view.start, legs: [], via: null, again: false };
  const stops = [current];
  for (const leg of view.legs) {
    if (leg.from.id !== current.box.id) {
      current = { box: leg.from, legs: [], via: null, again: true };
      stops.push(current);
    }
    current.legs.push(leg);
    if (leg.followed) {
      current = { box: leg.to, legs: [], via: leg, again: false };
      stops.push(current);
    }
  }
  return stops;
}

/** A leg in a few words: the method of a method contract, the written name of others. */
export function legWords(leg: PathLeg): string {
  const kind = leg.contract.kind ?? '';
  let name = leg.contract.name;
  if (/^(Grpc|JsonRpc)Method$/.test(kind) && name.includes('/')) name = name.slice(name.lastIndexOf('/') + 1);
  const kindShort = /^HttpRoute$/.test(kind) ? '' : contractKindWords(kind).replace(/ method$/, '');
  if (leg.relation === 'PUBLISHES') return `publish ${name}`;
  if (leg.relation === 'WRITES' || leg.relation === 'WRITES_COLUMN') return `write ${name}`;
  return kindShort ? `${name} · ${kindShort}` : name;
}

export interface RequestPathProps {
  view: RequestPathView;
  /** Open the code that handles a leg. */
  goTo(path: string, line: number, name?: string): void;
}

/** The parts a request passes through, in the order it first reaches them. */
export function pathParts(view: Pick<RequestPathView, 'start' | 'legs'>): PathBox[] {
  const seen = new Map<string, PathBox>([[view.start.id, view.start]]);
  for (const leg of view.legs) {
    if (!seen.has(leg.from.id)) seen.set(leg.from.id, leg.from);
    if (!seen.has(leg.to.id)) seen.set(leg.to.id, leg.to);
  }
  return [...seen.values()];
}

const ROW = 92;

/**
 * "Follow this request" as a sequence diagram, the way people draw one call
 * crossing services: one column per part, the code at the cursor first,
 * each call a numbered arrow down the page to the part that answers it, a
 * bar while that part works and a dashed line back.
 */
export function RequestPath({ view, goTo }: RequestPathProps) {
  const parts = pathParts(view);
  const n = parts.length;
  const W = Math.max(440, n * 96);
  const col = W / n;
  const x = new Map(parts.map((p, i) => [p.id, Math.round(col * i + col / 2)]));
  // Each part's name in full, on up to three lines; the heads as tall as the tallest.
  const names = new Map(parts.map((p) => [p.id, wrap(shortName(p.name), col - 18, 13, 600, 3)]));
  const HEAD = Math.max(46, 18 + Math.max(...[...names.values()].map((w) => w.length)) * 15);
  const H = HEAD + 24 + view.legs.length * ROW;
  const open = (leg: PathLeg) => {
    if (leg.handler?.file && leg.handler.line) goTo(leg.handler.file, leg.handler.line, leg.handler.name ?? undefined);
  };
  return (
    <div className="dt-seq">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="The calls this request makes, in order" style={{ minWidth: n > 5 ? W * 0.8 : undefined }}>
        <defs>
          <marker id="dt-seq-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M0 0L10 5L0 10z" className="dt-f-head" />
          </marker>
        </defs>
        {parts.map((p) => (
          <line key={`life:${p.id}`} className="dt-seq-life" x1={x.get(p.id)} x2={x.get(p.id)} y1={HEAD + 2} y2={H} />
        ))}
        {parts.map((p, i) => {
          const w = col - 8;
          const words = names.get(p.id)!;
          return (
            <g key={p.id} className={`dt-f-box${i === 0 ? ' is-here' : ''}${p.contract ? ' is-outside' : ''}`} transform={`translate(${x.get(p.id)! - w / 2} 2)`}>
              <title>{p.name}</title>
              <rect width={w} height={HEAD - 4} rx={6} />
              {words.map((line, j) => (
                <text key={j} className="dt-f-name" x={w / 2} y={(HEAD - 4) / 2 + 5 + (j - (words.length - 1) / 2) * 15} textAnchor="middle" style={{ fontSize: 13 }}>
                  {line}
                </text>
              ))}
            </g>
          );
        })}
        {view.legs.map((leg, i) => {
          const fx = x.get(leg.from.id)!;
          const tx = x.get(leg.to.id)!;
          const y = HEAD + 24 + i * ROW + 34;
          const left = Math.min(fx, tx);
          const [name, how] = legWords(leg).split(' · ');
          const toward = tx > fx ? -7 : 7;
          return (
            <g key={leg.number} className="dt-seq-leg" role="button" tabIndex={0} onClick={() => open(leg)} onKeyDown={(e) => e.key === 'Enter' && open(leg)}>
              <title>{`${legWords(leg)} → ${leg.to.name}`}</title>
              <circle cx={left + 12} cy={y - 22} r={10} className="dt-seq-n" />
              <text x={left + 12} y={y - 18} textAnchor="middle" className="dt-seq-nt">
                {leg.number}
              </text>
              <text x={left + 28} y={y - 18} className="dt-seq-words">
                <tspan className="dt-seq-name">{name}</tspan>
                {how && <tspan className="dt-seq-how"> · {how}</tspan>}
              </text>
              {fx !== tx ? (
                <>
                  <line className="dt-seq-call" x1={fx} x2={tx + toward} y1={y} y2={y} markerEnd="url(#dt-seq-arrow)" />
                  <rect className="dt-seq-act" x={tx - 7} y={y - 9} width={14} height={44} />
                  <line className="dt-seq-reply" x1={tx + toward} x2={fx} y1={y + 32} y2={y + 32} />
                </>
              ) : (
                <path className="dt-seq-call" d={`M${fx} ${y} h28 v24 h-24`} markerEnd="url(#dt-seq-arrow)" fill="none" />
              )}
            </g>
          );
        })}
      </svg>
      {view.left_out > 0 && <p className="dt-muted dt-small">+{view.left_out} more calls not drawn</p>}
    </div>
  );
}

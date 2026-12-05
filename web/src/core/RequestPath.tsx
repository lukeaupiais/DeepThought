import type { PathBox, PathLeg, RequestPathView } from './view';
import { contractKindWords } from './view';
import { shortName } from './names';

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
  goTo(path: string, line: number): void;
}

/** "Follow this request": the numbered legs from the code at the cursor. */
export function RequestPath({ view, goTo }: RequestPathProps) {
  const stops = pathStops(view);
  const open = (leg: PathLeg | null) => {
    if (leg?.handler?.file && leg.handler.line) goTo(leg.handler.file, leg.handler.line);
  };
  return (
    <div className="dt-path">
      {stops.map((stop, i) => (
        <div key={`${stop.box.id}:${i}`} className="dt-path-stop">
          {i > 0 && (
            <div className={stop.again ? 'dt-path-arrow dt-path-back' : 'dt-path-arrow'} aria-hidden="true">
              {stop.again ? 'back in' : ''}
            </div>
          )}
          <div className="dt-path-row">
            <button
              type="button"
              className={stop.box.contract ? 'dt-path-box dt-path-store' : 'dt-path-box'}
              disabled={!stop.via?.handler}
              onClick={() => open(stop.via)}
              title={stop.via?.handler?.name ?? undefined}
            >
              {shortName(stop.box.name)}
            </button>
            <ol className="dt-path-legs">
              {stop.legs.map((leg) => (
                <li key={leg.number}>
                  <button type="button" className="dt-path-leg" disabled={!leg.handler} onClick={() => open(leg)}>
                    <span className="dt-path-n">{leg.number}</span>
                    <span>
                      {legWords(leg)}
                      {!leg.followed && (
                        <span className="dt-muted">
                          {' → '}
                          {shortName(leg.to.name)}
                          {leg.to.contract && leg.relation === 'REQUESTS' ? ' (nothing here handles it)' : ''}
                        </span>
                      )}
                    </span>
                  </button>
                </li>
              ))}
            </ol>
          </div>
        </div>
      ))}
      {view.left_out > 0 && <p className="dt-muted dt-small">+{view.left_out} more legs not listed</p>}
    </div>
  );
}

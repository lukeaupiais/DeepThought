import { useEffect, useRef, type ReactNode } from 'react';

/**
 * The panel's levels as stacked bands, one per level of the place in view
 * (docs/viewer-levels.md, "Strata"). Every band is one row: the level's
 * word and the names at that level, the one on the path marked. The band of
 * the level shown opens under its row with the picture. A name goes into
 * that place; a row goes to its level.
 */

export interface StratumItem {
  key: string;
  name: string;
  /** On the path to the place in view. */
  on: boolean;
  go?: () => void;
}

export interface Stratum {
  key: string;
  word: string;
  /** The names at this level; null while they are read. */
  items: StratumItem[] | null;
  open: boolean;
  go(): void;
}

export function Strata({ bands, picture, tools }: { bands: Stratum[]; picture: ReactNode; tools?: ReactNode }) {
  return (
    <div className="dt-strata">
      {bands.map((b, i) => (
        <section key={b.key} className={`dt-stratum${b.open ? ' is-open' : ''}`} aria-current={b.open ? 'location' : undefined}>
          <div className="dt-stratum-row">
            <button type="button" className="dt-stratum-word" onClick={b.go}>
              {b.word}
            </button>
            <Names items={b.items} />
            {i === 0 && tools}
          </div>
          {b.open && <div className="dt-stratum-body">{picture}</div>}
        </section>
      ))}
    </div>
  );
}

function Names({ items }: { items: StratumItem[] | null }) {
  const row = useRef<HTMLDivElement>(null);
  const onKey = items?.find((x) => x.on)?.key ?? '';
  // The name on the path stays in sight when the row is longer than the band.
  useEffect(() => {
    const el = row.current?.querySelector<HTMLElement>('.is-on');
    if (el && row.current) row.current.scrollLeft = Math.max(0, el.offsetLeft - row.current.clientWidth / 3);
  }, [onKey]);
  return (
    <div className="dt-stratum-names" ref={row}>
      {items === null ? (
        <span className="dt-stratum-name is-reading" aria-hidden="true" />
      ) : (
        items.map((x) =>
          x.go ? (
            <button key={x.key} type="button" className={`dt-stratum-name${x.on ? ' is-on' : ''}`} onClick={x.go} title={x.name}>
              {x.name}
            </button>
          ) : (
            <span key={x.key} className={`dt-stratum-name is-still${x.on ? ' is-on' : ''}`} title={x.name}>
              {x.name}
            </span>
          ),
        )
      )}
    </div>
  );
}

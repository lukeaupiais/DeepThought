/**
 * What a person changed on a picture, kept between visits: boxes renamed,
 * boxes hidden, and the box pinned as the picture's centre when no cursor
 * picks one. Saved per picture (repository, level and scope) in the
 * browser's storage, so a picture looks the same each time it is opened.
 */
export interface Pins {
  names: Record<string, string>;
  hidden: string[];
  centre: string | null;
}

export const NO_PINS: Pins = { names: {}, hidden: [], centre: null };

const PREFIX = 'deepthought.pins:';

function store(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}

export function loadPins(key: string): Pins {
  const raw = store()?.getItem(PREFIX + key);
  if (!raw) return NO_PINS;
  try {
    const p = JSON.parse(raw) as Partial<Pins>;
    return {
      names: p.names && typeof p.names === 'object' ? p.names : {},
      hidden: Array.isArray(p.hidden) ? p.hidden.filter((h) => typeof h === 'string') : [],
      centre: typeof p.centre === 'string' ? p.centre : null,
    };
  } catch {
    return NO_PINS;
  }
}

export function savePins(key: string, pins: Pins): void {
  const s = store();
  if (!s) return;
  const empty = !Object.keys(pins.names).length && !pins.hidden.length && !pins.centre;
  if (empty) s.removeItem(PREFIX + key);
  else s.setItem(PREFIX + key, JSON.stringify(pins));
}

/** The picture's boxes with the saved names and without the hidden ones. */
export function applyPins<B extends { id: string; name: string }>(boxes: B[], pins: Pins): B[] {
  const hidden = new Set(pins.hidden);
  return boxes.filter((b) => !hidden.has(b.id)).map((b) => (pins.names[b.id] ? { ...b, name: pins.names[b.id] } : b));
}

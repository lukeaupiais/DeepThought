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
  /** Boxes kept in the picture, in this order: first in their row, never moved to "more". */
  kept: string[];
}

export const NO_PINS: Pins = { names: {}, hidden: [], centre: null, kept: [] };

/** Told when saved layouts were loaded from a file, so open pictures read them again. */
export const PINS_LOADED = 'deepthought-pins-loaded';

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
      kept: Array.isArray(p.kept) ? p.kept.filter((k) => typeof k === 'string') : [],
    };
  } catch {
    return NO_PINS;
  }
}

export function savePins(key: string, pins: Pins): void {
  const s = store();
  if (!s) return;
  const empty = !Object.keys(pins.names).length && !pins.hidden.length && !pins.centre && !pins.kept.length;
  if (empty) s.removeItem(PREFIX + key);
  else s.setItem(PREFIX + key, JSON.stringify(pins));
}

/** The picture's boxes with the saved names and without the hidden ones. */
export function applyPins<B extends { id: string; name: string }>(boxes: B[], pins: Pins): B[] {
  const hidden = new Set(pins.hidden);
  return boxes.filter((b) => !hidden.has(b.id)).map((b) => (pins.names[b.id] ? { ...b, name: pins.names[b.id] } : b));
}

/** A box kept in the picture moves one place left or right among the kept ones; a box not kept is kept last. */
export function keep(pins: Pins, id: string, step: -1 | 0 | 1): Pins {
  const kept = pins.kept.includes(id) ? [...pins.kept] : [...pins.kept, id];
  const i = kept.indexOf(id);
  const j = Math.max(0, Math.min(kept.length - 1, i + step));
  [kept[i], kept[j]] = [kept[j], kept[i]];
  return { ...pins, kept };
}

export function unkeep(pins: Pins, id: string): Pins {
  return { ...pins, kept: pins.kept.filter((k) => k !== id) };
}

/** Every saved picture as one file a team can share or keep beside the code. */
export interface LayoutFile {
  format: 'deepthought-layouts/1';
  pictures: Record<string, Pins>;
}

export function exportLayouts(): LayoutFile {
  const s = store();
  const pictures: Record<string, Pins> = {};
  if (s) {
    for (let i = 0; i < s.length; i++) {
      const key = s.key(i);
      if (key?.startsWith(PREFIX)) pictures[key.slice(PREFIX.length)] = loadPins(key.slice(PREFIX.length));
    }
  }
  return { format: 'deepthought-layouts/1', pictures };
}

/** Load a layouts file: each picture in it replaces the saved one. Returns how many pictures it held. */
export function importLayouts(text: string): number {
  const file = JSON.parse(text) as Partial<LayoutFile>;
  if (file.format !== 'deepthought-layouts/1' || !file.pictures || typeof file.pictures !== 'object') {
    throw new Error('not a DeepThought layouts file');
  }
  const s = store();
  let n = 0;
  for (const [key, pins] of Object.entries(file.pictures)) {
    if (!s) break;
    s.setItem(PREFIX + key, JSON.stringify(pins));
    savePins(key, loadPins(key));
    n++;
  }
  if (typeof window !== 'undefined') window.dispatchEvent(new Event(PINS_LOADED));
  return n;
}

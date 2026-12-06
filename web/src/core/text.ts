/**
 * Measuring and wrapping the words drawn inside a box, so a name is shown
 * in full on as many lines as it needs instead of being cut with "…".
 * In a browser the words are measured in the page's own font; elsewhere
 * (tests) by an average letter width.
 */

let context: CanvasRenderingContext2D | null | undefined;
let family = 'system-ui, sans-serif';

function measurer(): CanvasRenderingContext2D | null {
  if (context !== undefined) return context;
  context = null;
  try {
    if (typeof document !== 'undefined' && typeof navigator !== 'undefined' && !/jsdom/i.test(navigator.userAgent)) {
      context = document.createElement('canvas').getContext('2d');
      const body = document.body ? getComputedStyle(document.body).fontFamily : '';
      if (body) family = body;
    }
  } catch {
    context = null;
  }
  return context;
}

/** How wide ``text`` is drawn at ``size`` (in the units the font size is in). */
export function textWidth(text: string, size: number, weight = 400): number {
  const ctx = measurer();
  if (!ctx) return text.length * size * (weight >= 600 ? 0.58 : 0.54);
  ctx.font = `${weight} ${size}px ${family}`;
  return ctx.measureText(text).width;
}

/** Pieces a long word may break into: after a slash, dash, dot or underscore, or before a capital inside a word. */
function pieces(word: string): string[] {
  return word.split(/(?<=[/\-._])|(?<=[a-z0-9])(?=[A-Z])/).filter(Boolean);
}

/**
 * ``text`` on lines no wider than ``room``: broken between words, a word
 * too long for a line broken after a slash, dash or dot or before a
 * capital letter inside it, and only then
 * between letters. More than ``max`` lines: the last ends in "…" (a name
 * so long it needs more than ``max`` lines in the room a box has).
 */
export function wrap(text: string, room: number, size: number, weight = 400, max = 3): string[] {
  if (!text) return [];
  const fits = (s: string) => textWidth(s, size, weight) <= room;
  // Only what can be shown is wrapped: more letters than ``max`` lines can
  // hold at the narrowest letter would end in "…" anyway, and a very long
  // text (a generated name, a whole query) would otherwise cost a
  // measurement per letter per line.
  const most = Math.max(8, Math.ceil(((Math.max(room, 0) / (size * 0.25)) + 1) * (max + 1)));
  if (text.length > most) text = text.slice(0, most);
  const lines: string[] = [];
  let line = '';
  const push = (piece: string, joiner: string) => {
    const next = line ? `${line}${joiner}${piece}` : piece;
    if (fits(next) || !line) {
      line = next;
    } else {
      lines.push(line);
      line = piece;
    }
    // A single piece wider than the room: break it between letters.
    while (!fits(line) && line.length > 1) {
      // The longest start that fits, found by halving.
      let lo = 1;
      let hi = line.length - 1;
      while (lo < hi) {
        const mid = Math.ceil((lo + hi) / 2);
        if (fits(line.slice(0, mid))) lo = mid;
        else hi = mid - 1;
      }
      const cut = lo;
      lines.push(line.slice(0, cut));
      line = line.slice(cut);
    }
  };
  for (const word of text.split(/ +/).filter(Boolean)) {
    if (fits(line ? `${line} ${word}` : word) || !pieces(word).length) push(word, ' ');
    else pieces(word).forEach((p, i) => push(p, i === 0 ? ' ' : ''));
  }
  if (line) lines.push(line);
  if (lines.length <= max) return lines;
  const kept = lines.slice(0, max);
  let last = kept[max - 1];
  while (last.length > 1 && !fits(`${last}…`)) last = last.slice(0, -1);
  kept[max - 1] = `${last}…`;
  return kept;
}

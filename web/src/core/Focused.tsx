import { useEffect, useMemo, useState, type ReactElement } from 'react';
import { FOCUS_WIDTH, framePath, layoutFocus, type FocusBox } from './focus';
import { NO_PINS, PINS_LOADED, applyPins, exportLayouts, importLayouts, keep, loadPins, savePins, unkeep, type Pins } from './pins';
import { drawnMeta } from './drawn';
import { ChangeRing, useChangedLines } from './Live';
import { markOf, type Mark } from './marks';
import { textWidth, wrap } from './text';
import { DECISIONS, PLANNED, type Line, type Marks, type PlannedLine } from './view';

type Shown = FocusBox & { role?: string; role_known?: boolean; area_name?: string; files?: number };

export interface FocusedProps {
  boxes: Shown[];
  lines: (Line & { label?: string })[];
  /** Where you are: drawn filled and marked "you are here". */
  here?: string | null;
  /** The box at the other end of the cursor's line: its line is drawn hot. */
  toward?: string | null;
  /** Words under the focus instead of its usual second line. */
  hereWords?: string;
  /** Open a box one level down. */
  onOpen?(box: Shown): void;
  /** Told which box is in the middle, so a move can open it. */
  onCentre?(box: Shown): void;
  /** Boxes to start on when nothing is picked: the busiest of these (say, those that open). */
  prefer?(box: Shown): boolean;
  /** Keep renames, hidden boxes and a pinned centre for this picture under this key. */
  saveKey?: string;
  /** Draw a dashed frame named this around the boxes not outside. */
  frame?: string;
  /** Every tap opens, instead of first moving the box to the middle. */
  tapOpens?: boolean;
  /** Words in the row under the picture, such as what was left out of it. */
  note?: string;
  /** The picture's width: a wide screen spreads it out at the same text size. */
  width?: number;
  label: string;
  /** A plan's places counted on each box by decision: drawn as counts on its edge. */
  marks?: Marks;
  /** Links a plan proposes to add or take away between the boxes drawn. */
  planned?: PlannedLine[];
  /** The plan's intent, drawn as a note above the picture. */
  planTitle?: string | null;
  /** What the plan decided or proposes on each box, drawn as notes beside it. */
  notes?: Record<string, PlanNote[]>;
  /** How many things the plan says on each box in all, when more than the notes listed. */
  noteTotals?: Record<string, number>;
  /** Parts the plan adds that are not in the code yet: dashed boxes. */
  newBoxes?: { id: string; name: string }[];
  /** Tap a note: open the code it is about. */
  onNote?(note: PlanNote): void;
  /** A plan's decisions: a short title, joined to the boxes they are about. */
  decisions?: { id: string; title: string; status?: string | null; text?: string | null; about: string[] }[];
}

/** A view's plan notes split into what the picture draws: the notes and their totals. */
export function splitNotes(raw: Record<string, { total: number; notes: PlanNote[] }> | undefined): { notes?: Record<string, PlanNote[]>; noteTotals?: Record<string, number> } {
  if (!raw) return {};
  const notes: Record<string, PlanNote[]> = {};
  const noteTotals: Record<string, number> = {};
  for (const [id, v] of Object.entries(raw)) {
    notes[id] = v.notes;
    noteTotals[id] = v.total;
  }
  return { notes, noteTotals };
}

/** One thing a plan says about a box: a decision or a proposed change. */
export interface PlanNote {
  role: string;
  name?: string | null;
  reason?: string | null;
  file?: string | null;
  line?: number | null;
}

const NOTE_SIZE = 13.5;
const NOTE_LINE = 17;
/**
 * A plan on a picture reads like a diff: code it adds, removes or changes,
 * in the colours an editor's gutter uses. Decisions still to make are not
 * drawn; the plan's note counts them.
 */
export interface DiffStat {
  added: number;
  removed: number;
  changed: number;
  /** Of `changed`, the pieces the plan already has proposed code for. */
  written: number;
  /** Places that must change with the plan and that no edit of it names. */
  missed: number;
}

export function diffStat(counts: Record<string, number | undefined> | undefined): DiffStat {
  const c = counts ?? {};
  // A checked plan file names its own edits ("edit"); a review, the planned
  // edits a diff carried out ("done"). Both are changes. Places that must
  // change and no edit names ("gap", or "missing" from a diff) are missed.
  const changed = (c.changed ?? 0) + (c.change ?? 0) + (c.edit ?? 0) + (c.done ?? 0);
  return { added: c.added ?? 0, removed: c.removed ?? 0, changed, written: c.changed ?? 0, missed: (c.gap ?? 0) + (c.missing ?? 0) };
}

export function diffTotal(d: DiffStat): number {
  return d.added + d.removed + d.changed + d.missed;
}

/** The kind of change a box shows: added, removed, changed, or none. */
export function diffKind(d: DiffStat): 'added' | 'removed' | 'changed' | 'missed' | null {
  if (!diffTotal(d)) return null;
  // A box with places the plan misses shows that first: it is what to fix.
  if (d.missed) return 'missed';
  if (d.removed && !d.added && !d.changed) return 'removed';
  if (d.added && !d.removed && !d.changed) return 'added';
  return 'changed';
}

const DIFF_ROLES = ['gap', 'missing', 'removed', 'added', 'changed', 'change', 'edit', 'done'];

/** The note beside a box: its diff stat, and the code it is most about. */
export function noteWords(notes: PlanNote[], room: number, counts?: Record<string, number | undefined>): { stat: { sign: string; n: number | string; kind: string }[]; lines: string[]; note: PlanNote } | null {
  const edits = notes.filter((n) => DIFF_ROLES.includes(n.role)).sort((a, b) => DIFF_ROLES.indexOf(a.role) - DIFF_ROLES.indexOf(b.role));
  const d = counts ? diffStat(counts) : diffStat(Object.fromEntries(DIFF_ROLES.map((r) => [r, edits.filter((n) => n.role === r).length])));
  if (!edits.length || !diffTotal(d)) return null;
  // Counts of pieces of code (functions, classes, files), not lines, in the
  // gutter colours: "8 new · 27 deleted · 191 to change (40 written)". A
  // change the plan has code for is written; one only decided is to change.
  const changeWord =
    d.written === d.changed ? 'changed' : d.written ? `to change (${d.written} written)` : 'to change';
  const stat = [
    { sign: '', n: d.added, kind: 'added', word: 'new' },
    { sign: '', n: d.removed, kind: 'removed', word: 'deleted' },
    { sign: '', n: d.changed, kind: 'changed', word: changeWord },
    { sign: '', n: d.missed, kind: 'missed', word: 'missed by the plan' },
  ]
    .filter((x) => x.n > 0)
    .map(({ n, kind, word }) => ({ sign: '', n: `${n} ${word}`, kind }));
  const top = edits[0];
  const why = (top.reason ?? '').replace(/^\s*(?:step\s*)?\d+[.):]\s*/i, '').trim();
  const lines = top.name ? wrap(top.name, room, NOTE_SIZE, 400, 1) : why ? wrap(why, room, NOTE_SIZE, 400, 2) : [];
  return { stat, lines, note: top };
}

// Sizes in picture units: a phone shows the picture at about 0.85 of them.
const NAME = 15.5;
const FOCUS_NAME = 16.5;
const META = 12.5;
const NAME_LINE = 19;
const META_LINE = 15;

function clip(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}

function busiest(boxes: Shown[], lines: Line[]): string | null {
  const count = new Map<string, number>();
  for (const l of lines) {
    count.set(l.from, (count.get(l.from) ?? 0) + 1);
    count.set(l.to, (count.get(l.to) ?? 0) + 1);
  }
  // Start on running code, not on the stores everything touches.
  const code = boxes.filter((b) => b.layer !== 'data' && b.layer !== 'clients');
  const from = code.length ? code : boxes;
  return [...from].sort((a, b) => (count.get(b.id) ?? 0) - (count.get(a.id) ?? 0) || a.name.localeCompare(b.name))[0]?.id ?? null;
}

/** A store or a ready-made image outside the code: drawn as a drum. */
function isStore(b: Shown): boolean {
  return (b.layer === 'data' && !b.files) || markOf(b)?.icon === '⛁' || markOf(b)?.icon === '≡';
}

function Drum({ w, h }: { w: number; h: number }) {
  const r = 7;
  return (
    <>
      <path d={`M0 ${r} V${h - r} A${w / 2} ${r} 0 0 0 ${w} ${h - r} V${r}`} />
      <ellipse cx={w / 2} cy={r} rx={w / 2} ry={r} />
    </>
  );
}

/** The words a box shows: its mark, its name on as many lines as it needs, its second line. */
export interface BoxWords {
  mark: Mark | null;
  name: string[];
  meta: string[];
  height: number;
  size: number;
}

function markRoom(mark: Mark | null): number {
  return mark ? 18 + (mark.tag ? textWidth(mark.tag, 11, 600) + 14 : 0) : 0;
}

export function boxWords(b: Shown, width: number, focus: boolean, meta: string, plain = false): BoxWords {
  // A plan picture says only names: colour carries what the plan does.
  let mark = plain ? null : markOf(b);
  const size = focus ? FOCUS_NAME : NAME;
  const room = width - 18;
  const text = `${b.name}${b.outside ? '\u00a0↗' : ''}`;
  let name = wrap(text, room - markRoom(mark), size, 600, 4);
  // A language tag that would push the name onto more lines, or split a word, is left off.
  if (mark?.tag) {
    const bare = { ...mark, tag: undefined };
    const without = wrap(text, room - markRoom(bare), size, 600, 4);
    const split = name.some((l, i) => i < name.length - 1 && !/[\s/\-._]$/.test(l) && !/^\s/.test(name[i + 1]) && !text.includes(`${l} `) && !text.endsWith(l));
    if (without.length < name.length || split) {
      mark = bare;
      name = without;
    }
  }
  const second = meta ? wrap(meta, room, META, 400, 2) : [];
  const height = 14 + name.length * NAME_LINE + second.length * META_LINE + 8 + (isStore(b) ? 8 : 0);
  return { mark, name, meta: second, height: Math.max(52, height), size };
}

/** The width a box would like: its name on one line, after its mark. */
function wantWidth(b: Shown): number {
  return textWidth(`${b.name}${b.outside ? ' ↗' : ''}`, NAME, 600) + markRoom(markOf(b)) + 26;
}

/** Text cut to the room it has, at the frame's font size. */
function fit(text: string, room: number): string {
  const chars = Math.floor(room / 6.2);
  return text.length <= chars ? text : chars > 3 ? `${text.slice(0, chars - 1)}…` : '';
}

/** One box's words, centred in it: the mark and language before the first line of the name. */
function BoxText({ words, width, height, store }: { words: BoxWords; width: number; height: number; store: boolean }) {
  const lines = words.name.length * NAME_LINE + words.meta.length * META_LINE;
  let y = (height - lines) / 2 + (store ? 5 : 0) + NAME_LINE - 4;
  const first = words.name[0] ?? '';
  const lead = markRoom(words.mark);
  const firstWidth = textWidth(first, words.size, 600) + lead;
  const x0 = width / 2 - firstWidth / 2;
  const out: ReactElement[] = [];
  words.name.forEach((line, i) => {
    if (i === 0 && words.mark) {
      out.push(
        <text key="mark" className="dt-f-mark" x={x0} y={y} style={{ fontSize: words.size - 2 }}>
          {words.mark.icon}
        </text>,
      );
      out.push(
        <text key="n0" className="dt-f-name" x={x0 + 18} y={y} style={{ fontSize: words.size }}>
          {line}
        </text>,
      );
      if (words.mark.tag) {
        const tx = x0 + 18 + textWidth(line, words.size, 600) + 6;
        const tw = textWidth(words.mark.tag, 11, 600) + 8;
        out.push(
          <g key="tag" className="dt-f-tag">
            <rect x={tx} y={y - 12} width={tw} height={16} rx={6} />
            <text x={tx + tw / 2} y={y} textAnchor="middle">
              {words.mark.tag}
            </text>
          </g>,
        );
      }
    } else {
      out.push(
        <text key={`n${i}`} className="dt-f-name" x={width / 2} y={y} textAnchor="middle" style={{ fontSize: words.size }}>
          {line}
        </text>,
      );
    }
    y += NAME_LINE;
  });
  y -= 2;
  words.meta.forEach((line, i) => {
    out.push(
      <text key={`m${i}`} className="dt-f-meta" x={width / 2} y={y} textAnchor="middle">
        {line}
      </text>,
    );
    y += META_LINE;
  });
  return <>{out}</>;
}

/**
 * One focused picture: the focus, what leads into it above, what it leads to
 * below and one step further, every line labelled. Tap a box to put it in the
 * middle; tap the middle box to open it. Names are shown in full, on more
 * lines when they need them.
 */
const CHIP = 11.5;

/** A plan's decisions on one box as counts, most urgent first. */
export function planChips(counts: Partial<Record<string, number>> | undefined): { text: string; tone: string; role: string }[] {
  if (!counts) return [];
  return DECISIONS.filter((d) => counts[d.role]).map((d) => ({ text: String(counts[d.role]), tone: d.tone, role: d.role }));
}

/**
 * A plan on one box in two words (docs/plan-vocabulary.md): "3 open" in red
 * while places there need a decision, else "in the plan" in the accent.
 */
export function planWords(counts: Partial<Record<string, number>> | undefined, _room?: number): { text: string; tone: string } | null {
  if (!counts) return null;
  if (counts.open) return { text: `${counts.open} open`, tone: 'bad' };
  return Object.values(counts).some((n) => n) ? { text: 'in the plan', tone: 'edit' } : null;
}

/** The plan's decisions on a box, in words, on its bottom edge: they never move the picture. */
function PlanChips({ counts, width, height }: { counts: Partial<Record<string, number>> | undefined; width: number; height: number }) {
  const words = planWords(counts, width - 12);
  if (!words) return null;
  const w = Math.min(width - 8, textWidth(words.text, CHIP, 600) + 16);
  return (
    <g className={`dt-f-plan dt-chip is-${words.tone}`} transform={`translate(${(width - w) / 2} ${height - 10})`}>
      <rect width={w} height={20} rx={10} />
      <text x={w / 2} y={14} textAnchor="middle" style={{ fontSize: CHIP }}>
        {words.text}
      </text>
    </g>
  );
}

/** A plan's proposed code on one box in words: "plan: +1 add · −1 remove · ~2 modify". */
export function plannedWords(counts: Partial<Record<string, number>> | undefined, room = Infinity): string | null {
  if (!counts) return null;
  const shown = PLANNED.filter((p) => counts[p.role]);
  if (!shown.length) return null;
  const full = `plan: ${shown.map((p) => `${p.sign}${counts[p.role]} ${p.words}`).join(' · ')}`;
  if (textWidth(full, CHIP, 600) + 16 <= room) return full;
  // Narrow boxes keep every count, by its sign alone.
  return `plan: ${shown.map((p) => `${p.sign}${counts[p.role]}`).join(' ')}`;
}

/** How a proposed link reads beside its line. */
export function plannedLineWords(l: Pick<PlannedLine, 'type' | 'removes'>): string {
  const what = (l.type ?? 'link').toLowerCase().replace(/_/g, ' ');
  return l.removes ? `unlink: ${what}` : `link: ${what}`;
}

/**
 * The picture's lines with a plan's proposed links: a link the code already
 * draws between the same two boxes carries the plan's words, any other is a
 * line of its own. Only links between boxes in the picture are drawn.
 */
export function withPlanned(
  boxes: { id: string }[],
  lines: (Line & { label?: string })[],
  planned: PlannedLine[] | undefined,
): { lines: (Line & { label?: string })[]; kinds: Map<string, 'adds' | 'removes' | 'extends' | 'trims'> } {
  const kinds = new Map<string, 'adds' | 'removes' | 'extends' | 'trims'>();
  if (!planned?.length) return { lines, kinds };
  const ids = new Set(boxes.map((b) => b.id));
  const out = lines.map((l) => ({ ...l }));
  for (const p of planned) {
    if (!ids.has(p.from) || !ids.has(p.to)) continue;
    const words = plannedLineWords(p);
    const same = out.find((l) => l.from === p.from && l.to === p.to);
    if (same) {
      // The link is drawn already: it carries the plan's words, and stays
      // as it is unless the plan takes it away.
      // A drawn line can hold other links, so a link the plan takes away
      // is said on it rather than striking the whole line.
      // The plan's words come first, so they stay when the line's are cut.
      same.label = `${words} · ${same.label ?? same.reads_as ?? ''}`.replace(/ · $/, '');
      kinds.set(same.id, p.removes ? 'trims' : 'extends');
      continue;
    }
    const id = `plan:${p.from}>${p.to}:${p.type ?? ''}:${p.removes ? 'x' : '+'}`;
    out.push({ id, from: p.from, to: p.to, kind: 'PLANNED', reads_as: words, label: words, links: 1, evidence_type: 'resolved', evidence_counts: {}, rules: [], contracts: [] } as Line & { label: string });
    kinds.set(id, p.removes ? 'removes' : 'adds');
  }
  return { lines: out, kinds };
}

/**
 * A plan's headline: its intent up to the first colon or sentence end, when
 * that leaves a few words; the whole intent stays in the note's tooltip.
 */
/** What the plan's colours mean, once under the picture. */
/** The key names only what this picture shows. */
function PlanKey({ shown, grey, decisions }: { shown: Set<string>; grey: boolean; decisions: boolean }) {
  return (
    <div className="dt-plankey" role="note">
      {shown.has('added') && <span><i className="is-added" />New</span>}
      {shown.has('changed') && <span><i className="is-changed" />Changes</span>}
      {shown.has('removed') && <span><i className="is-removed" />Removed</span>}
      {shown.has('missed') && <span><i className="is-missed" />Must change, not in the plan</span>}
      {grey && <span className="dt-muted">Grey: not touched</span>}
      {decisions && <span><i className="is-decision" />Decision, tap to read</span>}
    </div>
  );
}

/** Short markdown (headings, bullets, paragraphs) as plain blocks; anything else stays text. */
export function proseBlocks(text: string): { kind: 'head' | 'item' | 'para'; text: string }[] {
  const out: { kind: 'head' | 'item' | 'para'; text: string }[] = [];
  for (const raw of text.split('\n')) {
    const line = raw.trim();
    if (!line) continue;
    const head = /^#{1,6}\s+(.*)$/.exec(line);
    const item = /^(?:[-*+]|\d+[.)])\s+(.*)$/.exec(line);
    const plain = (t: string) => t.replace(/\*\*(.+?)\*\*|__(.+?)__|`([^`]+)`/g, (_, a, b, c) => a ?? b ?? c);
    if (head) out.push({ kind: 'head', text: plain(head[1]) });
    else if (item) out.push({ kind: 'item', text: plain(item[1]) });
    else if (out.length && out[out.length - 1].kind === 'para' && raw === raw.trimStart()) out[out.length - 1].text += ` ${plain(line)}`;
    else out.push({ kind: 'para', text: plain(line) });
  }
  return out;
}

function Prose({ text }: { text: string }) {
  const blocks = proseBlocks(text);
  const out: ReactElement[] = [];
  for (let i = 0; i < blocks.length; i++) {
    const b = blocks[i];
    if (b.kind === 'item') {
      const items: string[] = [];
      while (i < blocks.length && blocks[i].kind === 'item') items.push(blocks[i++].text);
      i--;
      out.push(<ul key={i}>{items.map((t, j) => <li key={j}>{t}</li>)}</ul>);
    } else if (b.kind === 'head') out.push(<h4 key={i}>{b.text}</h4>);
    else out.push(<p key={i}>{b.text}</p>);
  }
  return <div className="dt-prose">{out}</div>;
}

export function headline(intent: string): string {
  const text = intent.trim().replace(/\s+/g, ' ');
  const m = /^(.{12,}?)(?::\s|[.;!?](?:\s|$)|\s[-–—]\s)/.exec(text);
  return m ? m[1].trim() : text;
}

/** Does the segment (x1,y1)-(x2,y2) pass through the rectangle? */
function crosses(x1: number, y1: number, x2: number, y2: number, rx: number, ry: number, rw: number, rh: number): boolean {
  let t0 = 0;
  let t1 = 1;
  const dx = x2 - x1;
  const dy = y2 - y1;
  for (const [p, q] of [[-dx, x1 - rx], [dx, rx + rw - x1], [-dy, y1 - ry], [dy, ry + rh - y1]]) {
    if (p === 0) {
      if (q < 0) return false;
      continue;
    }
    const r = q / p;
    if (p < 0) t0 = Math.max(t0, r);
    else t1 = Math.min(t1, r);
    if (t0 > t1) return false;
  }
  return true;
}

export function Focused({ boxes: given, lines: drawnLines, here, toward, hereWords, onOpen, onCentre, tapOpens, frame, label, saveKey, prefer, note, width, marks, planned, planTitle, notes, newBoxes, onNote, decisions }: FocusedProps) {
  const [picked, setPicked] = useState<string | null>(null);
  const [pins, setPins] = useState<Pins>(() => (saveKey ? loadPins(saveKey) : NO_PINS));
  const [editing, setEditing] = useState<string | null>(null);
  // The decision whose full text is open under the picture.
  const [reading, setReading] = useState<string | null>(null);
  const [listing, setListing] = useState(false);
  const [draft, setDraft] = useState('');
  useEffect(() => setPins(saveKey ? loadPins(saveKey) : NO_PINS), [saveKey]);
  useEffect(() => {
    const reload = () => setPins(saveKey ? loadPins(saveKey) : NO_PINS);
    window.addEventListener(PINS_LOADED, reload);
    return () => window.removeEventListener(PINS_LOADED, reload);
  }, [saveKey]);
  const [fileNote, setFileNote] = useState<string | null>(null);
  const change = (next: Pins) => {
    setPins(next);
    if (saveKey) savePins(saveKey, next);
  };
  const withNew = useMemo(
    () => (newBoxes?.length ? [...given, ...newBoxes.map((b) => ({ ...b, kind: 'planned', group: 'inside' }) as unknown as Shown)] : given),
    [given, newBoxes],
  );
  const pinnedBoxes = useMemo(() => applyPins(withNew, pins), [withNew, pins]);
  const { lines: planLines, kinds } = useMemo(() => withPlanned(pinnedBoxes, drawnLines, planned), [pinnedBoxes, drawnLines, planned]);
  // Links that changed since the live picture's base.
  const { lines, kinds: changed } = useChangedLines(pinnedBoxes, planLines);
  // Both ends of a link the plan adds or takes away are part of the plan.
  const planEnds = new Set(lines.filter((l) => kinds.has(l.id)).flatMap((l) => [l.from, l.to]));
  const kindOf = (b: Shown) => (b.kind === 'planned' ? 'added' : diffKind(diffStat(marks?.[b.id])));
  const decided = new Set((decisions ?? []).flatMap((d) => d.about));
  const touched = (b: Shown) => planEnds.has(b.id) || !!kindOf(b) || decided.has(b.id);
  const W = width ?? FOCUS_WIDTH;
  // On a narrow screen a plan keeps only what it touches; a wide one keeps the rest faded around it.
  const boxes = notes && W < 700 ? pinnedBoxes.filter(touched) : pinnedBoxes;
  useEffect(() => setPicked(null), [given, here]);
  const pinned = pins.centre && boxes.some((b) => b.id === pins.centre) ? pins.centre : null;
  // With a plan, the picture starts on what it changes.
  const planStart = notes ? busiest(boxes.filter(touched), lines) : null;
  const hereOk = here && boxes.some((b) => b.id === here) && (!planStart || touched(boxes.find((b) => b.id === here)!));
  const centre = picked ?? (hereOk ? here : pinned ?? planStart ?? ((prefer && busiest(boxes.filter(prefer), lines)) || busiest(boxes, lines)));
  // Notes take a column on the right; the boxes keep the rest.
  // The plan is drawn on the boxes themselves: no column of notes beside them.
  const side = decisions?.length ? (W >= 700 ? 250 : 150) : 0;
  // With a plan on the picture the boxes say only their names: colour tells
  // what the plan does to each, so kind words would only add noise.
  const metaOf = (b: Shown) => (b.kind === 'planned' ? 'new' : marks ? '' : b.id === centre && b.id === here ? hereWords ?? 'you are here' : drawnMeta(b));
  const placed = useMemo(
    () =>
      centre
        ? layoutFocus(boxes, lines, centre, {
            width: W - side,
            heightOf: (b, w, isFocus) => boxWords(b as Shown, w, isFocus, metaOf(b as Shown), !!marks).height,
            widthOf: (b) => wantWidth(b as Shown),
            first: notes
              ? (id) => {
                  const b = boxes.find((x) => x.id === id)!;
                  return b.kind === 'planned' ? 3 : planEnds.has(id) ? 2 : touched(b) ? 1 : 0;
                }
              : undefined,
            perRow: notes && W < 700 ? 2 : undefined,
            kept: pins.kept,
          })
        : null,
    [boxes, lines, centre, width, here, hereWords, side, pins.kept], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const centreBox = boxes.find((b) => b.id === centre);
  useEffect(() => {
    if (centreBox) onCentre?.(centreBox);
  }, [centreBox?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!placed || !centre) return <p className="dt-muted dt-small">Nothing to draw here.</p>;
  const byId = new Map(boxes.map((b) => [b.id, b]));
  const left = placed.left.map((id) => byId.get(id)!).filter(Boolean);
  // The area's frame: around its own boxes, when no outside box falls inside it.
  const box = frame
    ? framePath(
        placed,
        new Set(boxes.filter((b) => !b.outside).map((b) => b.id)),
        new Set(boxes.filter((b) => b.outside).map((b) => b.id)),
      )
    : null;
  const tap = (b: Shown) => {
    if (saveKey && editing !== null) {
      setEditing(b.id);
      setDraft(b.name);
      return;
    }
    return tapOpens || b.id === centre ? onOpen?.(b) : setPicked(b.id);
  };
  const chosen = editing ? boxes.find((b) => b.id === editing) : null;
  // Only a box with a line to the middle can be kept in its rows.
  const touchesCentre = (id: string) => lines.some((l) => (l.from === centre && l.to === id) || (l.to === centre && l.from === id));
  const hasRow = left.length > 0 || !!note || !!saveKey;
  // The plan's note on top, the picture under it, a box's note beside it.
  const titleLines = planTitle ? wrap(headline(planTitle), W - 16, 19, 650, 2) : [];
  const top = titleLines.length ? titleLines.length * 24 + 20 : 0;
  const noteAt: { id: string; x: number; y: number; h: number; words: NonNullable<ReturnType<typeof noteWords>>; path: string }[] = [];
  if (notes && side < 0) {
    let floor = top;
    const order = boxes
      .map((b) => ({ b, at: placed.boxes.get(b.id) }))
      .filter((x) => x.at && notes[x.b.id]?.length)
      .sort((a, b) => a.at!.y - b.at!.y || a.at!.x - b.at!.x);
    for (const { b, at } of order) {
      const words = noteWords(notes[b.id], side - 24, marks?.[b.id]);
      if (!words) continue;
      const h = 30 + words.lines.length * NOTE_LINE;
      const y = Math.max(floor, top + at!.y);
      const rightmost = ![...placed.boxes.values()].some((o) => o !== at && o.x > at!.x && o.y < at!.y + at!.height && o.y + o.height > at!.y);
      const path = rightmost
        ? `M${at!.x + at!.width} ${top + at!.y + 14} H${W - side + 2} V${y + 14} H${W - side + 8}`
        : `M${at!.x + at!.width - 12} ${top + at!.y + at!.height} V${top + at!.y + at!.height + 10} H${W - side + 2} V${y + 14} H${W - side + 8}`;
      noteAt.push({ id: b.id, x: W - side + 8, y, h, words, path });
      floor = y + h + 8;
    }
  }
  // A decision is a node of its own: a pill beside the picture, joined by a
  // dotted line to each box holding the code it is about. Its full text
  // shows on tap.
  const decisionAt: { id: string; x: number; y: number; w: number; h: number; lines: string[]; ends: { x: number; y: number; d: string }[] }[] = [];
  if (decisions?.length && side > 0) {
    let floor = top;
    const items = decisions
      .map((d) => ({ d, ats: d.about.map((id) => placed.boxes.get(id)).filter(Boolean) as { x: number; y: number; width: number; height: number }[] }))
      .filter((x) => x.ats.length)
      .sort((a, b) => Math.min(...a.ats.map((t) => t.y)) - Math.min(...b.ats.map((t) => t.y)));
    for (const { d, ats } of items) {
      const w = side - 16;
      const lines = wrap(d.title, w - 46, NOTE_SIZE, 600, 3);
      const h = 20 + lines.length * NOTE_LINE;
      const y = Math.max(floor, top + Math.min(...ats.map((t) => t.y + t.height / 2)) - h / 2);
      const x = W - side + 10;
      const mid = y + h / 2;
      // Straight from the box's right side when nothing is in the way;
      // otherwise up just above its row, across, and down to the pill, so a
      // decision's line never runs through a box it is not about.
      const others = [...placed.boxes.values()].filter((o) => !ats.includes(o));
      const ends = ats.map((at) => {
        const sx = at.x + at.width;
        const sy = top + at.y + at.height / 2;
        const blocked = others.some((o) => crosses(sx, sy, x, mid, o.x, top + o.y, o.width, o.height));
        if (!blocked) return { x: sx, y: sy, d: `M${sx} ${sy} L${x} ${mid}` };
        const bx = at.x + at.width * 0.75;
        const by = top + at.y;
        const above = by - 12;
        return { x: bx, y: by, d: `M${bx} ${by} L${bx} ${above} L${x - 8} ${above} L${x - 8} ${mid} L${x} ${mid}` };
      });
      decisionAt.push({ id: d.id, x, y, w, h, lines, ends });
      floor = y + h + 12;
    }
  }
  const svgHeight = Math.max(top + placed.height, ...noteAt.map((n) => n.y + n.h + 8), ...decisionAt.map((n) => n.y + n.h + 8));
  return (
    <div className={`dt-focused${marks ? ' is-plan' : ''}`}>
      <svg viewBox={`0 0 ${placed.width + side} ${svgHeight}`} role="img" aria-label={label} style={width ? { maxWidth: placed.width + side } : undefined}>
        <defs>
          <marker id="dt-f-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M0 0L10 5L0 10z" className="dt-f-head" />
          </marker>
          <marker id="dt-f-arrow-hot" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M0 0L10 5L0 10z" className="dt-f-head-hot" />
          </marker>
        </defs>
        {titleLines.length > 0 && (
          <g className="dt-f-plannote">
            <title>{planTitle}</title>
            {titleLines.map((t, i) => (
              <text key={i} x={8} y={24 + i * 24}>
                {t}
              </text>
            ))}
          </g>
        )}
        {decisionAt.map((n) => (
          <g
            key={`decision:${n.id}`}
            className={`dt-f-decision${reading === n.id ? ' is-open' : ''}`}
            role="button"
            tabIndex={0}
            onClick={() => setReading(reading === n.id ? null : n.id)}
            onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && setReading(reading === n.id ? null : n.id)}
          >
            {n.ends.map((e, i) => (
              <g key={i}>
                <path className="dt-f-decisionlink" d={e.d} />
                <circle className="dt-f-decisionend" cx={e.x} cy={e.y} r={4} />
              </g>
            ))}
            <rect x={n.x} y={n.y} width={n.w} height={n.h} rx={n.h / 2} />
            <path className="dt-f-diamond" d={`M${n.x + 22} ${n.y + n.h / 2 - 7} l7 7 l-7 7 l-7 -7 z`} />
            {n.lines.map((t, i) => (
              <text key={i} x={n.x + 38} y={n.y + n.h / 2 + 5 - ((n.lines.length - 1) * NOTE_LINE) / 2 + i * NOTE_LINE} className="dt-f-decisiontext">
                {t}
              </text>
            ))}
          </g>
        ))}
        {noteAt.map((n) => (
          <g key={`note:${n.id}`} className="dt-f-note" role="button" onClick={() => (onNote && n.words.note.file && n.words.note.line ? onNote(n.words.note) : tap(boxes.find((b) => b.id === n.id)!))}>
            <path className="dt-f-notelink" d={n.path} />
            <rect x={n.x} y={n.y} width={side - 14} height={n.h} rx={6} />
            <text x={n.x + 10} y={n.y + 20} className="dt-f-stat">
              {n.words.stat.map((x, i) => (
                <tspan key={x.kind} className={`is-${x.kind}`}>
                  {i ? ' · ' : ''}
                  {x.n}
                </tspan>
              ))}
            </text>
            {n.words.lines.map((t, i) => (
              <text key={i} x={n.x + 10} y={n.y + 20 + (i + 1) * NOTE_LINE} className="dt-f-notetext">
                {t}
              </text>
            ))}
          </g>
        ))}
        <g transform={`translate(0 ${top})`}>
        {box && !marks && (
          <g className="dt-f-frame">
            <path d={box.d} />
            <text x={box.label.x} y={box.label.y}>{fit(frame ?? '', box.label.room)}</text>
          </g>
        )}
        {placed.lines.map((l) => {
          const hot = !!toward && (l.from === toward || l.to === toward);
          return (
            <g key={l.id} className={`dt-f-line${hot ? ' is-hot' : ''}${changed.has(l.id) ? ` is-live-${changed.get(l.id)}` : ''}${kinds.has(l.id) ? ` is-plan-${kinds.get(l.id)}` : marks && !(marks[l.from] && marks[l.to]) ? ' is-faded' : ''}`}>
              <polyline points={l.points.map((p) => `${p.x},${p.y}`).join(' ')} markerEnd={`url(#${hot ? 'dt-f-arrow-hot' : 'dt-f-arrow'})`} />
              {l.words && !marks && (
                <text x={l.at.x} y={l.at.y} className="dt-f-words">
                  <title>{l.words}</title>
                  {clip(l.words, Math.max(4, Math.floor(l.room / 7.2)))}
                </text>
              )}
            </g>
          );
        })}
        {boxes.map((b) => {
          const at = placed.boxes.get(b.id);
          if (!at) return null;
          const isHere = b.id === centre;
          const words = boxWords(b, at.width, isHere, metaOf(b), !!marks);
          const store = isStore(b);
          return (
            <g
              key={b.id}
              className={`dt-f-box${isHere ? ' is-here' : ''}${b.outside ? ' is-outside' : ''}${store ? ' is-store' : ''}${kindOf(b) ? ` is-${kindOf(b)}` : ''}${marks && !touched(b) ? ' is-faded' : ''}`}
              transform={`translate(${at.x} ${at.y})`}
              role="button"
              tabIndex={0}
              onClick={() => tap(b)}
              onKeyDown={(e) => e.key === 'Enter' && tap(b)}
            >
              <title>{[b.name, b.role].filter(Boolean).join('\n')}</title>
              {store ? <Drum w={at.width} h={at.height} /> : <rect width={at.width} height={at.height} rx={6} />}
              <ChangeRing box={b} width={at.width} height={at.height} />
              <BoxText words={words} width={at.width} height={at.height} store={store} />
              {marks && !notes && <PlanChips counts={marks[b.id]} width={at.width} height={at.height} />}
            </g>
          );
        })}
        </g>
      </svg>
      {reading && (() => {
        const d = decisions?.find((x) => x.id === reading);
        return d ? (
          <div className="dt-decision-read" role="note">
            <b>{d.title}</b>
            {d.status && <span className="dt-muted"> · {d.status}</span>}
            {d.text && <Prose text={d.text} />}
          </div>
        ) : null;
      })()}
      {marks && (
        <PlanKey
          shown={new Set(boxes.map((b) => kindOf(b)).filter((k): k is NonNullable<typeof k> => !!k))}
          grey={boxes.some((b) => !touched(b))}
          decisions={!!decisionAt.length}
        />
      )}
      {hasRow && editing === null && (
        <div className="dt-f-row">
          {left.length > 0 && (
            <button type="button" className="dt-linkbtn" aria-expanded={listing} onClick={() => setListing((x) => !x)}>
              {left.length} more {left.length === 1 ? 'part' : 'parts'} not drawn
            </button>
          )}
          {note && !marks && <span>{note}</span>}
          {saveKey && !marks && (
            <button type="button" className="dt-linkbtn dt-f-edit" onClick={() => setEditing('')}>
              Edit
            </button>
          )}
        </div>
      )}
      {saveKey && editing !== null && left.some((b) => touchesCentre(b.id)) && (
        <ul className="dt-f-left">
          {left.filter((b) => touchesCentre(b.id)).map((b) => (
            <li key={b.id}>
              <button type="button" onClick={() => change(keep(pins, b.id, 0))}>
                Keep {b.name} in the picture
              </button>
            </li>
          ))}
        </ul>
      )}
      {listing && left.length > 0 && editing === null && (
        <ul className="dt-f-left">
          {left.map((b) => (
            <li key={b.id}>
              <button type="button" onClick={() => { setPicked(b.id); setListing(false); }}>
                {b.name}
              </button>
            </li>
          ))}
        </ul>
      )}
      {saveKey && editing !== null && (
        <div className="dt-pins">
          {!chosen && <span className="dt-muted dt-small">Tap a box to rename, hide or pin it.</span>}
          {chosen && (
            <form
              className="dt-pins-edit"
              onSubmit={(e) => {
                e.preventDefault();
                const original = given.find((b) => b.id === chosen.id)?.name;
                const names = { ...pins.names };
                if (draft.trim() && draft.trim() !== original) names[chosen.id] = draft.trim();
                else delete names[chosen.id];
                change({ ...pins, names });
              }}
            >
              <input aria-label="Name" value={draft} onChange={(e) => setDraft(e.target.value)} />
              <button type="submit">Rename</button>
              <button type="button" onClick={() => {
                  change({ ...pins, hidden: [...pins.hidden, chosen.id] });
                  setEditing('');
                }}>
                Hide
              </button>
              <button type="button" onClick={() => change({ ...pins, centre: pins.centre === chosen.id ? null : chosen.id })}>
                {pins.centre === chosen.id ? 'Unpin centre' : 'Pin as centre'}
              </button>
              {chosen.id !== centre &&
                (pins.kept.includes(chosen.id) ? (
                  <>
                    <button type="button" aria-label="Move left" onClick={() => change(keep(pins, chosen.id, -1))}>←</button>
                    <button type="button" aria-label="Move right" onClick={() => change(keep(pins, chosen.id, 1))}>→</button>
                    <button type="button" onClick={() => change(unkeep(pins, chosen.id))}>Let go</button>
                  </>
                ) : (
                  <button type="button" onClick={() => change(keep(pins, chosen.id, 0))}>Keep here</button>
                ))}
            </form>
          )}
          {fileNote && <span className="dt-small dt-muted">{fileNote}</span>}
          <span className="dt-small">
            {pins.hidden.length > 0 && (
              <button type="button" className="dt-linkbtn" onClick={() => change({ ...pins, hidden: [] })}>
                Show {pins.hidden.length} hidden
              </button>
            )}{' '}
            <button type="button" className="dt-linkbtn" onClick={() => change(NO_PINS)}>
              Reset
            </button>{' '}
            <button type="button" className="dt-linkbtn" onClick={() => saveLayoutsFile()}>
              Save layouts to a file
            </button>{' '}
            <label className="dt-linkbtn dt-f-load">
              Load layouts
              <input
                type="file"
                accept="application/json,.json"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (!f) return;
                  f.text()
                    .then((t) => setFileNote(`Loaded ${importLayouts(t)} saved pictures.`))
                    .catch((err: Error) => setFileNote(err.message));
                }}
              />
            </label>{' '}
            <button type="button" className="dt-linkbtn" onClick={() => setEditing(null)}>
              Done
            </button>
          </span>
        </div>
      )}
    </div>
  );
}

/** Every saved picture of this browser, as a file to share or keep beside the code. */
function saveLayoutsFile() {
  const blob = new Blob([JSON.stringify(exportLayouts(), null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'deepthought-layouts.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/**
 * The next picture's outline while it loads: the box being opened in the
 * middle at once, grey places for its neighbours, so the page never goes
 * blank between pictures.
 */
export function Skeleton({ name, width }: { name: string; width?: number }) {
  const W = width ?? FOCUS_WIDTH;
  const G = 12;
  const row = (n: number, y: number, h: number) =>
    Array.from({ length: n }, (_, i) => {
      const slot = (W - G * (n + 1)) / n;
      const w = Math.min(slot, n === 2 ? 170 : slot);
      return { x: G + i * (slot + G) + (slot - w) / 2, y, w, h };
    });
  const above = row(2, 20, 46);
  const below = row(3, 196, 52);
  const focus = { x: G, y: 108, w: W - 2 * G, h: 50 };
  return (
    <div className="dt-focused dt-skeleton" aria-busy="true">
      <svg viewBox={`0 0 ${W} 256`} role="img" aria-label={`Opening ${name}`} style={width ? { maxWidth: W } : undefined}>
        <defs>
          <linearGradient id="dt-sk" x1="0" x2="1">
            <stop offset="0" stopColor="var(--dt-sk-a)" />
            <stop offset="0.5" stopColor="var(--dt-sk-b)" />
            <stop offset="1" stopColor="var(--dt-sk-a)" />
          </linearGradient>
        </defs>
        {above.map((b, i) => <line key={`a${i}`} className="dt-sk-line" x1={b.x + b.w / 2} x2={b.x + b.w / 2} y1={b.y + b.h} y2={focus.y} />)}
        {below.map((b, i) => <line key={`b${i}`} className="dt-sk-line" x1={b.x + b.w / 2} x2={b.x + b.w / 2} y1={focus.y + focus.h} y2={b.y} />)}
        {[...above, ...below].map((b, i) => <rect key={i} x={b.x} y={b.y} width={b.w} height={b.h} rx={6} fill="url(#dt-sk)" />)}
        <g className="dt-f-box is-here" transform={`translate(${focus.x} ${focus.y})`}>
          <rect width={focus.w} height={focus.h} rx={6} />
          <text className="dt-f-name" x={focus.w / 2} y={22} textAnchor="middle" style={{ fontSize: FOCUS_NAME }}>
            {clip(name, 48)}
          </text>
          <text className="dt-f-meta" x={focus.w / 2} y={38} textAnchor="middle">
            opening…
          </text>
        </g>
      </svg>
    </div>
  );
}

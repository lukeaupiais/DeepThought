import { describe, expect, it } from 'vitest';
import { impactRows } from './CodeLevel';
import { diffKind, diffStat, headline, noteWords } from './Focused';
import { plainName } from './names';
import { HttpGraphClient } from './client';
import { layoutFocus, type FocusBox } from './focus';
import { contractMark, markOf } from './marks';
import { centreDetails, componentWords } from './Panel';
import { plannedWords, withPlanned } from './Focused';
import { overlayWords, overlayAt } from './Overlay';
import { pathParts } from './RequestPath';
import { wrap } from './text';
import type { LensImpact, Line, PathLeg } from './view';

const box = (id: string, extra: Partial<FocusBox> = {}): FocusBox => ({ id, name: id, kind: 'go_module', group: 'drawn', root: null, manifest: null, files: 1, shared_name: false, ...extra });
const line = (from: string, to: string, label = ''): Line & { label: string } => ({ id: `${from}>${to}`, from, to, kind: 'DRAWN', reads_as: '', label, links: 1, evidence_type: 'resolved', evidence_counts: {}, rules: [], contracts: [] });

describe('names in full', () => {
  it('wraps between words, never dropping a letter', () => {
    const lines = wrap('checkout, email, payment', 70, 13, 600);
    expect(lines.length).toBeGreaterThan(1);
    expect(lines.join(' ')).toBe('checkout, email, payment');
  });

  it('breaks a long path after a slash before breaking letters', () => {
    const lines = wrap('services/billing/handlers', 90, 13, 600);
    expect(lines.join('')).toBe('services/billing/handlers');
    expect(lines[0].endsWith('/')).toBe(true);
  });
  it('wraps a very long text quickly, cut to what the lines can show', () => {
    const start = Date.now();
    const lines = wrap('x'.repeat(200000), 40, 13, 600, 3);
    expect(lines.length).toBe(3);
    expect(lines[2].endsWith('…')).toBe(true);
    expect(wrap('y'.repeat(5000), -10, 13).length).toBeLessThanOrEqual(3);
    expect(Date.now() - start).toBeLessThan(500);
  });

  it('makes a row as tall as the box whose name needs most lines', () => {
    const boxes = [box('f'), box('a'), box('b')];
    const placed = layoutFocus(boxes, [line('f', 'a'), line('f', 'b')], 'f', { heightOf: (b) => (b.id === 'a' ? 80 : 46) });
    expect(placed.boxes.get('a')!.height).toBe(80);
    expect(placed.boxes.get('b')!.height).toBe(80);
    expect(placed.lines.every((l) => l.points[l.points.length - 1].y === placed.boxes.get('a')!.y)).toBe(true);
  });
});

describe('marks', () => {
  it('marks only where data rests or travels, from contract kind or layer, never the name', () => {
    expect(markOf(box('api'))).toBeNull();
    expect(markOf(box('db', { layer: 'data', files: 0 }))?.icon).toBe('⛁');
    expect(markOf(box('orders', { group: 'contract', kind: 'MessageTopic' }))?.icon).toBe('≡');
    expect(markOf(box('x.go', { group: 'inside', kind: 'file' }))).toBeNull();
    expect(markOf(box('Handle', { group: 'inside', kind: 'Method' }))).toBeNull();
    expect(contractMark('HttpRoute')?.icon).toBe('⇄');
    expect(markOf(box('area', { members: ['a'] } as never))).toBeNull();
  });
});

describe('details beside a wide picture', () => {
  it('splits the lines of the middle box into what it serves, calls and uses', () => {
    const boxes = [box('web'), { ...box('api'), layer: 'services' as const }, box('pay'), { ...box('db'), layer: 'data' as const }];
    const d = centreDetails(boxes[1], boxes, [line('web', 'api', 'Order · gRPC'), line('api', 'pay', 'Charge · gRPC'), line('api', 'db', 'HTTP :5432')]);
    expect(d.serves).toEqual([{ words: 'Order · gRPC', other: 'web' }]);
    expect(d.calls).toEqual([{ words: 'Charge · gRPC', other: 'pay' }]);
    expect(d.data).toEqual([{ words: 'HTTP :5432', other: 'db' }]);
  });
});

describe('impact rows', () => {
  it('lists each entry point reached with where it is, and counts tests', () => {
    const impact = {
      dependents: 4,
      files: 2,
      entry_points: { api: 1, main: 1, test: 2 },
      by_component: [],
      groups: [
        { id: 'a', role: 'api', count: 1, file: 'web/handlers.go', examples: [{ entry: 'Server.home (web/handlers.go:59)', serves: 'GET /' }] },
        { id: 'm', role: 'main', count: 1, examples: [{ entry: 'main (web/main.go:9)' }] },
        { id: 't', role: 'test', count: 2, examples: [] },
      ],
      groups_left_out: 0,
      crosses_contracts: [],
      walk: null,
      unlinked_calls: 0,
    } as LensImpact;
    const { total, rows, tests } = impactRows(impact);
    expect(total).toBe(2);
    expect(tests).toBe(2);
    expect(rows.map((r) => [r.icon, r.title, r.file, r.line])).toEqual([
      ['⇄', 'GET /', 'web/handlers.go', 59],
      ['▶', 'main', 'web/main.go', 9],
    ]);
  });
});

describe('request sequence', () => {
  it('puts each part in one column, in the order the request first reaches it', () => {
    const p = (id: string) => ({ id, name: id, kind: null });
    const leg = (n: number, from: string, to: string) => ({ number: n, from: p(from), to: p(to) }) as unknown as PathLeg;
    expect(pathParts({ start: p('web'), legs: [leg(1, 'web', 'cart'), leg(2, 'cart', 'db'), leg(3, 'web', 'ads')] }).map((x) => x.id)).toEqual(['web', 'cart', 'db', 'ads']);
  });
});

describe('client', () => {
  it('asks once for a view, so a picture fetched ahead opens at once', async () => {
    let asked = 0;
    const client = new HttpGraphClient('', async () => {
      asked += 1;
      return { ok: true, status: 200, body: { level: 'system' } };
    });
    await client.architecture('r', 's');
    await client.architecture('r', 's');
    expect(asked).toBe(1);
    await client.repositories().catch(() => undefined);
    await client.repositories().catch(() => undefined);
    expect(asked).toBe(3);
  });
});

describe('plans kept in the graph', () => {
  it('counts decisions on a box, most urgent first', async () => {
    const { planChips } = await import('./Focused');
    expect(planChips({ change: 3, open: 2, not_affected: 1 }).map((c) => [c.role, c.text])).toEqual([
      ['open', '2'],
      ['change', '3'],
      ['not_affected', '1'],
    ]);
    expect(planChips(undefined)).toEqual([]);
  });
  it('finds the decision on a declaration by line, else by name', async () => {
    const { decisionAt } = await import('./CodeLevel');
    const base = { kind: null, edits: [], evidence_type: null };
    const places = [
      { ...base, role: 'change' as const, name: 'a', file: 'x.go', line: 3 },
      { ...base, role: 'open' as const, name: 'b', file: 'x.go', line: null },
    ];
    expect(decisionAt(places, { file: 'x.go', line: 3 })?.role).toBe('change');
    expect(decisionAt(places, { file: 'x.go', line: 9, name: 'b' })?.role).toBe('open');
    expect(decisionAt(places, { file: 'y.go', line: 3 })).toBeNull();
  });
});

describe('a plan\'s proposed code', () => {
  it('counts what it adds, removes and changes on a box, by sign when the box is narrow', () => {
    expect(plannedWords({ added: 1, removed: 2, open: 3 })).toBe('plan: +1 add · −2 remove');
    expect(plannedWords({ added: 1, removed: 2 }, 40)).toBe('plan: +1 −2');
    expect(plannedWords({ open: 1 })).toBeNull();
  });
  it('draws a proposed link as its own line, or says it on a line already drawn', () => {
    const lines = [line('a', 'b', 'calls')];
    const out = withPlanned([{ id: 'a' }, { id: 'b' }, { id: 'c' }], lines, [
      { from: 'a', to: 'b', type: 'CALLS', removes: true, new_from: false, new_to: false, steps: ['e1'] },
      { from: 'c', to: 'b', type: 'REQUESTS', removes: false, new_from: false, new_to: false, steps: ['e2'] },
      { from: 'x', to: 'b', type: 'CALLS', removes: false, new_from: false, new_to: false, steps: ['e3'] },
    ]);
    expect(out.lines.map((l) => [l.from, l.to, l.label])).toEqual([
      ['a', 'b', 'unlink: calls · calls'],
      ['c', 'b', 'link: requests'],
    ]);
    expect([...out.kinds.values()]).toEqual(['trims', 'adds']);
  });
  it('reads every move in words and finds the changes about a declaration', () => {
    const node = { name: 'f', file: 'a/x.ts', line: 3 };
    const e = [
      { step: 'e1', op: 'replace' as const, node, to: 'g', to_is_new: true, links: [] },
      { step: 'e2', op: 'link' as const, node: { name: 'h', file: 'b/y.go', line: 1 }, links: [{ type: 'CALLS', to: 'f', resolved: node }] },
      { step: 'e3', op: 'modify' as const, aspect: 'name' as const, node: { name: 'k', file: 'c.py', line: 1 }, to: 'kk', links: [] },
    ];
    expect(overlayWords(e[0])).toBe('− remove f, + add g');
    expect(overlayWords(e[1])).toBe('→ link h to f (calls)');
    expect(overlayWords(e[2])).toBe('~ modify name of k → kk');
    expect(overlayAt(e, { file: 'a/x.ts', line: 3 }).map((x) => x.step)).toEqual(['e1', 'e2']);
  });
});

describe('crumb names before a picture names a box', () => {
  it('reads a component id as the folder its manifest sits in', () => {
    expect(componentWords('r::internal/trainings/go.mod::component')).toBe('trainings');
    expect(componentWords(null)).toBe('Service');
  });
});


describe('plan headline', () => {
  it('keeps the intent up to its first colon or sentence end', () => {
    expect(headline('Move pricing into its own service: split the tables, then the calls.')).toBe('Move pricing into its own service');
    expect(headline('Retire the old queue. Then drop its table.')).toBe('Retire the old queue');
    expect(headline('Short: x')).toBe('Short: x');
    expect(headline('Rename the user id field')).toBe('Rename the user id field');
  });
});

describe('a plan reads like a diff', () => {
  it('counts decisions to change as changed code and leaves the rest out', () => {
    expect(diffStat({ added: 1, removed: 2, changed: 3, change: 4, open: 9, covered: 5 })).toEqual({ added: 1, removed: 2, changed: 7, written: 3 });
  });
  it('strikes a box out only when everything there is removed', () => {
    expect(diffKind({ added: 0, removed: 2, changed: 0, written: 0 })).toBe('removed');
    expect(diffKind({ added: 0, removed: 40, changed: 600, written: 0 })).toBe('changed');
    expect(diffKind({ added: 3, removed: 0, changed: 0, written: 0 })).toBe('added');
    expect(diffKind({ added: 0, removed: 0, changed: 0, written: 0 })).toBeNull();
  });
  it('notes a box with its stat and the code it is most about', () => {
    const w = noteWords(
      [
        { role: 'open', name: 'undecided' },
        { role: 'changed', name: 'upsertToCore' },
        { role: 'removed', name: 'OldHook' },
      ],
      400,
      { open: 4, changed: 600, removed: 40 },
    )!;
    expect(w.stat.map((x) => x.n)).toEqual(['40 deleted', '600 changed']);
    expect(w.lines).toEqual(['OldHook']);
    expect(noteWords([{ role: 'open', name: 'x' }], 400, { open: 1 })).toBeNull();
    const one = noteWords([{ role: 'change', reason: '3. Use the open transaction' }], 400, { change: 1 })!;
    expect(one.stat.map((x) => x.n)).toEqual(['1 to change']);
    const both = noteWords([{ role: 'change', name: 'a' }], 400, { change: 151, changed: 40 })!;
    expect(both.stat.map((x) => x.n)).toEqual(['191 to change (40 written)']);
    expect(one.lines).toEqual(['Use the open transaction']);
  });
});

describe('plain part names', () => {
  it('drops the repository name and folder paths, nothing else', () => {
    expect(plainName('shop-api', 'shop')).toBe('api');
    expect(plainName('Shop_worker', 'shop')).toBe('worker');
    expect(plainName('packages/shop-apps/public/', 'shop')).toBe('public');
    expect(plainName('@shop/sdk', 'shop')).toBe('@shop/sdk');
    expect(plainName('shopper', 'shop')).toBe('shopper');
    expect(plainName('shop', 'shop')).toBe('shop');
  });
});

describe('decision text', () => {
  it('reads short markdown as headings, items and paragraphs', async () => {
    const { proseBlocks } = await import('./Focused');
    expect(proseBlocks('## Context\n\nShip **both** protocols.\nKeep ports.\n\n- one\n- `two`')).toEqual([
      { kind: 'head', text: 'Context' },
      { kind: 'para', text: 'Ship both protocols. Keep ports.' },
      { kind: 'item', text: 'one' },
      { kind: 'item', text: 'two' },
    ]);
  });
});

describe('line labels', () => {
  it('name what travels, not the verb or a count', async () => {
    const { lineLabel } = await import('./focus');
    expect(lineLabel('calls · 3 gRPC methods')).toBe('3 gRPC methods');
    expect(lineLabel('PlaceOrder · gRPC')).toBe('PlaceOrder · gRPC');
    expect(lineLabel('FLAGD_UI_HOST +1')).toBe('FLAGD_UI_HOST');
    expect(lineLabel('calls')).toBe('');
    expect(lineLabel('+6 more')).toBe('');
    expect(lineLabel('uses types of')).toBe('');
  });
});

describe('a file picture', () => {
  it('shows declarations inside and folders outside', async () => {
    const { oneKindPerSide } = await import('./oneKind');
    const b = (id: string, group: string, kind: string, path?: string) => ({ id, name: id, kind, group, root: null, manifest: null, files: 0, shared_name: false, open: path ? { component: 'c', path, symbol: null } : undefined }) as never;
    const l = (from: string, to: string) => ({ id: `${from}>${to}`, from, to, kind: 'CALLS', reads_as: 'calls', links: 1, evidence_type: 'resolved', evidence_counts: {}, rules: [], contracts: [] }) as never;
    const out = oneKindPerSide(
      [b('top', 'inside', 'module'), b('Svc', 'inside', 'Interface'), b('a/x/one.go', 'outside', 'file', 'a/x/one.go'), b('a/x/two.go', 'outside', 'file', 'a/x/two.go'), b('a/y', 'outside', 'folder', 'a/y'), b('a/y/z.go', 'outside', 'file', 'a/y/z.go')],
      [l('a/x/one.go', 'Svc'), l('a/x/two.go', 'Svc'), l('a/y/z.go', 'Svc'), l('a/y', 'top')],
      'a/x/svc.go',
    );
    expect(out.boxes.map((x) => `${x.kind}:${x.name}`).sort()).toEqual(['Interface:Svc', 'folder:a/y', 'folder:other files in x/']);
    expect(out.lines.map((x) => `${x.from}>${x.to}:${x.links}`).sort()).toEqual(['a/y>Svc:1', 'folder:a/x>Svc:2']);
  });
});

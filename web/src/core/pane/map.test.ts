import { describe, expect, it } from 'vitest';
import { carriers, current, curve, latest, subLine, toneOf, travelled, type PaneChange, type PaneLine, type PaneNode, type PaneStep } from './map';

const change = (note: string | null = 'one per parcel', done = false): PaneChange => ({ name: 'f', role: 'changed', step: 'e1', note, file: 'a.x', line: 1, done });
const node = (id: string, more: Partial<PaneNode> = {}): PaneNode => ({ id, name: id, group: 'part', changes: [], open: [], done: false, ...more });
const line = (from: string, to: string): PaneLine => ({ id: `${from}|${to}`, from, to, kinds: [], labels: [] });
const step = (at: string[], reached: string[]): PaneStep => ({ n: 1, tool: 't', kind: 'read', title: 't', state: 'done', started: 0, ended: 1, at, reached, words: {} });

describe('the tone of a node', () => {
  it('puts what needs you before what changes', () => {
    const open = [{ name: 'g', file: 'a.x', line: 2 }];
    expect(toneOf(node('a', { changes: [change()], open }), true)).toBe('open');
    expect(toneOf(node('a', { changes: [change()], done: true }), true)).toBe('done');
    expect(toneOf(node('a', { changes: [change()], new: true }), true)).toBe('new');
    expect(toneOf(node('a', { changes: [change()] }), true)).toBe('changed');
  });
  it('greys the rest only once there is a plan', () => {
    expect(toneOf(node('a'), true)).toBe('quiet');
    expect(toneOf(node('a'), false)).toBe('plain');
  });
});

describe('the words under a name', () => {
  it('fit, and count the other changes', () => {
    const said = subLine(node('a', { changes: [change('x'), change('a rather long note about it')] }), 16);
    expect(said).toMatch(/… \+1$/);
    expect(said.length).toBeLessThanOrEqual(16);
  });
});

describe('what a step travels', () => {
  it('follows lines between what it named and what it reached, either way', () => {
    const lines = [line('a', 't'), line('t', 'b'), line('b', 'c')];
    expect(travelled(step(['t'], ['a', 'b']), lines)).toEqual([
      { id: 'a|t', back: true },
      { id: 't|b', back: false },
    ]);
    expect(travelled(null, lines)).toEqual([]);
  });
});

describe('data the change passes through', () => {
  it('is written by one changed part and read by another', () => {
    const nodes = [node('a', { changes: [change()] }), node('b', { changes: [change()] }), node('t', { group: 'data' }), node('own', { group: 'data' })];
    const lines = [line('a', 't'), line('t', 'b'), line('a', 'own'), line('own', 'a')];
    expect([...carriers(nodes, lines)]).toEqual(['t']);
  });
});

it('draws splines and bent lines', () => {
  const at = (n: number) => ({ x: n, y: n });
  expect(curve([at(0), at(1), at(2), at(3)])).toContain('C');
  expect(curve([at(0), at(1), at(2)])).toBe('M0.0,0.0L1.0,1.0L2.0,2.0');
});

describe('the steps going on now', () => {
  const steps = [
    { ...step(['a'], []), n: 1, title: 'Reads a' },
    { ...step(['b'], []), n: 2, title: 'Reads b', state: 'running' as const },
    { ...step(['c'], []), n: 3, title: 'Reads b' },
  ];
  const session = { version: 1, asked: null, waiting: false, steps, trail: {} };
  it('are the ones not over, else the latest, and none once the agent stopped', () => {
    expect(current(session).map((s) => s.n)).toEqual([2]);
    expect(current({ ...session, steps: steps.slice(0, 1) }).map((s) => s.n)).toEqual([1]);
    expect(current({ ...session, waiting: true })).toEqual([]);
  });
  it('are said once each, the latest first', () => {
    expect(latest(session, 3).map((s) => s.title)).toEqual(['Reads b', 'Reads a']);
  });
});

it('shows a part written without a plan as changed', () => {
  expect(toneOf(node('a'), false, true)).toBe('changed');
});

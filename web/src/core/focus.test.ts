import { describe, expect, it } from 'vitest';
import { framePath, layoutFocus, type FocusBox } from './focus';
import { applyPins, NO_PINS } from './pins';
import type { Line } from './view';

const box = (id: string, outside = false): FocusBox => ({ id, name: id, kind: 'go_module', group: 'drawn', root: null, manifest: null, files: 1, shared_name: false, outside });
const line = (from: string, to: string): Line => ({ id: `${from}>${to}`, from, to, kind: 'DRAWN', reads_as: '', links: 1, evidence_type: 'resolved', evidence_counts: {}, rules: [], contracts: [] });

describe('layoutFocus', () => {
  it('puts callers above, the focus in the middle and what it calls below, three to a row', () => {
    const boxes = ['web', 'api', 'a', 'b', 'c', 'd'].map((id) => box(id));
    const lines = [line('web', 'api'), ...['a', 'b', 'c', 'd'].map((t) => line('api', t))];
    const placed = layoutFocus(boxes, lines, 'api');
    const y = (id: string) => placed.boxes.get(id)!.y;
    expect(y('web')).toBeLessThan(y('api'));
    expect(y('a')).toBeGreaterThan(y('api'));
    expect(placed.left).toEqual(['d']);
  });

  it('puts the part’s own boxes first in a row', () => {
    const boxes = [box('api'), box('x', true), box('own')];
    const lines = [line('api', 'x'), line('api', 'own')];
    const placed = layoutFocus(boxes, lines, 'api');
    expect(placed.boxes.get('own')!.x).toBeLessThan(placed.boxes.get('x')!.x);
  });

  it('frames the part’s own boxes in one plain rectangle', () => {
    const placed = layoutFocus([box('api'), box('own')], [line('api', 'own')], 'api');
    const frame = framePath(placed, new Set(['api', 'own']), new Set());
    expect(frame).not.toBeNull();
    // Every corner sits on one of two left and right edges.
    const xs = new Set([...frame!.d.matchAll(/(-?[\d.]+) -?[\d.]+/g)].map((m) => m[1]));
    expect(xs.size).toBe(2);
  });

  it('draws no frame when an outside box would fall inside it', () => {
    const boxes = [box('api'), box('x', true)];
    const placed = layoutFocus(boxes, [line('api', 'x')], 'api');
    // Pretend the outside box sits in the focus row.
    placed.boxes.set('x', { ...placed.boxes.get('api')! });
    expect(framePath(placed, new Set(['api']), new Set(['x']))).toBeNull();
  });

  it('draws no frame that a line between two of its own boxes would cross', () => {
    const boxes = [box('api'), box('own')];
    const placed = layoutFocus(boxes, [line('api', 'own')], 'api');
    expect(framePath(placed, new Set(['api', 'own']), new Set())).not.toBeNull();
    // A line that leaves the frame and comes back crosses its edge twice.
    const a = placed.boxes.get('api')!;
    placed.lines[0].points = [{ x: a.x, y: a.y }, { x: -50, y: a.y }, { x: -50, y: a.y + 200 }, { x: a.x, y: a.y + 200 }];
    expect(framePath(placed, new Set(['api', 'own']), new Set())).toBeNull();
  });
});

describe('straight lines', () => {
  it('drops every line straight into a focus with several boxes above and below', () => {
    const boxes = [box('f'), box('a'), box('b'), box('c'), box('d')];
    const lines = [line('a', 'f'), line('b', 'f'), line('f', 'c'), line('f', 'd')];
    const placed = layoutFocus(boxes, lines, 'f');
    for (const l of placed.lines) expect(l.points).toHaveLength(2);
  });

  it('draws a main map line straight when its boxes share width, else with one bend, never through another box', () => {
    const boxes = new Map([
      ['a', { x: 0, y: 0, width: 100, height: 40 }],
      ['b', { x: 50, y: 100, width: 100, height: 40 }],
      ['c', { x: 300, y: 100, width: 100, height: 40 }],
      ['d', { x: 40, y: 200, width: 60, height: 40 }],
    ]);
    const straight = straightLines({ boxes }, [
      { id: 'ab', from: 'a', to: 'b' },
      { id: 'ac', from: 'a', to: 'c' },
      { id: 'ad', from: 'a', to: 'd' },
    ], 'a');
    expect(straight.get('ab')!.points).toEqual([{ x: 90, y: 40 }, { x: 90, y: 100 }]);
    expect(straight.get('ac')!.points).toHaveLength(3);
    expect(straight.get('ad')?.points.length ?? 0).not.toBe(2);
  });
});

describe('applyPins', () => {
  it('renames and hides boxes', () => {
    const out = applyPins([box('a'), box('b')], { ...NO_PINS, names: { a: 'Orders' }, hidden: ['b'] });
    expect(out.map((b) => b.name)).toEqual(['Orders']);
  });
});

import { mapPicture, sharedBoxes, straightLines } from './MainMap';

describe('main map', () => {
  it('leaves out lines into a box most of the system uses', () => {
    const lines = ['a', 'b', 'c', 'd', 'e', 'f'].map((f) => ({ from: f, to: 'collector' }));
    expect(sharedBoxes(lines).get('collector')).toBe(6);
    expect(sharedBoxes(lines.slice(0, 5)).size).toBe(0);
  });

  it('draws the areas when their services do not fit one picture', () => {
    const area = (id: string, n: number) => ({ id, name: id, boxes: n });
    const system = { boxes: [], lines: [], areas: [area('x', 9), area('y', 9)] } as never;
    const many = (id: string) => ({ area: { id, name: id }, boxes: Array.from({ length: 9 }, (_, i) => ({ id: `${id}${i}`, outside: false })), lines: [] }) as never;
    expect(mapPicture(system, [many('x'), many('y')]).frames).toEqual([]);
    const few = (id: string) => ({ area: { id, name: id }, boxes: [{ id: `${id}1`, outside: false }, { id: 'z', outside: true }], lines: [{ id: 'l', from: `${id}1`, to: 'z' }] }) as never;
    const p = mapPicture(system, [few('x'), few('y')]);
    expect(p.frames.map((f) => f.members)).toEqual([['x1'], ['y1']]);
    expect(p.lines).toEqual([]);
  });
});

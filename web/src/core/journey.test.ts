import { describe, expect, it } from 'vitest';
import { partColours, pillWords, stepTo } from './Journey';
import type { JourneyStop } from './view';

function stop(number: number, verb: string, part: string | null, name = 'f'): JourneyStop {
  return {
    number,
    verb,
    part: part ? { id: part, name: part, kind: null } : null,
    code: { id: name, name, kind: null },
    file: 'a.go',
    line: number,
    how: null,
    evidence_type: null,
    across: null,
  };
}

describe('journey', () => {
  it('gives each part one colour, in the order the value meets it', () => {
    const colours = partColours({ stops: [stop(1, 'writes', 'worker'), stop(2, 'holds', null, 'items.price'), stop(3, 'reads', 'catalog'), stop(4, 'answers', 'catalog'), stop(5, 'receives', 'web')] });
    expect([...colours]).toEqual([
      ['worker', 0],
      ['catalog', 1],
      ['web', 2],
    ]);
  });

  it('names a stop by its part, else by the datum itself', () => {
    expect(pillWords(stop(1, 'reads', 'catalog'))).toBe('catalog');
    expect(pillWords(stop(2, 'holds', null, 'items.price'))).toBe('items.price');
  });

  it('steps with the arrow keys and stays on the line', () => {
    expect(stepTo(0, 'ArrowRight', 3)).toBe(1);
    expect(stepTo(2, 'ArrowRight', 3)).toBe(2);
    expect(stepTo(0, 'ArrowLeft', 3)).toBe(0);
    expect(stepTo(1, 'End', 3)).toBe(2);
    expect(stepTo(1, 'x', 3)).toBe(1);
  });
});

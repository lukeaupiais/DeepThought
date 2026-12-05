import { describe, expect, it } from 'vitest';
import { legWords, pathStops } from './RequestPath';
import type { PathLeg } from './view';

const box = (id: string) => ({ id, name: id, kind: 'go_module' });
const leg = (number: number, from: string, to: string, followed: boolean, name = `svc.S/M${number}`): PathLeg => ({
  number,
  relation: 'REQUESTS',
  contract: { id: `c${number}`, name, kind: 'GrpcMethod' },
  from: box(from),
  to: box(to),
  at: { file: null, line: null },
  handlers: 1,
  handler: { id: `h${number}`, name: 'h', file: 'f.go', line: number },
  followed,
});

describe('pathStops', () => {
  it('moves down on a followed leg and draws the sender again after a branch', () => {
    const stops = pathStops({
      start: box('web'),
      legs: [leg(1, 'web', 'api', true), leg(2, 'api', 'db', false), leg(3, 'web', 'auth', false)],
    });
    expect(stops.map((s) => [s.box.id, s.legs.map((l) => l.number), s.again])).toEqual([
      ['web', [1], false],
      ['api', [2], false],
      ['web', [3], true],
    ]);
    expect(stops[1].via?.number).toBe(1);
  });
});

describe('legWords', () => {
  it('names a method by its method and a route as written', () => {
    expect(legWords(leg(1, 'a', 'b', false, 'pkg.Cart/GetCart'))).toBe('GetCart · gRPC');
    const route = { ...leg(2, 'a', 'b', false, 'POST /orders'), contract: { id: 'r', name: 'POST /orders', kind: 'HttpRoute' } };
    expect(legWords(route)).toBe('POST /orders');
    expect(legWords({ ...route, relation: 'WRITES', contract: { id: 't', name: 'orders', kind: 'Table' } })).toBe('write orders');
  });
});

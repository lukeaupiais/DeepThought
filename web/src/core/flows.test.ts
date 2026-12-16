import { describe, expect, it } from 'vitest';
import { flowName, stepWords } from './Flows';
import type { Flow, FlowStep } from './view';

const step = (s: Partial<FlowStep>): FlowStep => ({ kind: 'reads', target: 'items', file: 'a.go', line: 1, within: 'f', ...s });

describe('flow steps', () => {
  it('say what they do in a few words', () => {
    expect(stepWords(step({ detail: 'id, price' }))).toEqual(['reads', 'items (id, price)']);
    expect(stepWords(step({ kind: 'checks', target: 'Load', detail: 'fails', stops: true }))).toEqual(['checks', 'Load fails · stops']);
    expect(stepWords(step({ kind: 'checks', target: 'Load', detail: 'answer' }))).toEqual(['checks', 'Load answer']);
    expect(stepWords(step({ kind: 'checks', target: 'Item.Price', detail: 'value', stops: true }))).toEqual(['checks', 'Item.Price value · stops']);
    expect(stepWords(step({ kind: 'checks', target: 'cfg', detail: 'missing' }))).toEqual(['checks', 'cfg missing']);
    expect(stepWords(step({ kind: 'planned', target: 'price is 0' }))).toEqual(['+', 'price is 0']);
    expect(stepWords(step({ kind: 'sends', target: 'kafka price-changed' }))).toEqual(['sends', 'kafka price-changed']);
  });

  it('name a flow by what triggers it, else by its entry', () => {
    const flow = { name: 'server.getItem', triggers: [] } as unknown as Flow;
    expect(flowName(flow)).toBe('server.getItem');
    expect(flowName({ ...flow, triggers: [{ relation: 'HANDLES', id: 'r', name: 'GET /items/{id}', line: 4 }] })).toBe('GET /items/{id}');
  });
});

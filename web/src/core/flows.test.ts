import { describe, expect, it } from 'vitest';
import { changeLines, flowName, stepsTone, stepWords } from './Flows';
import type { Flow, FlowStep } from './view';

const step = (s: Partial<FlowStep>): FlowStep => ({ kind: 'reads', target: 'items', file: 'a.go', line: 1, within: 'f', ...s });

describe('flow steps', () => {
  it('say what they do in a few words', () => {
    expect(stepWords(step({ detail: 'id, price' }))).toEqual(['reads', 'items (id, price)']);
    expect(stepWords(step({ kind: 'checks', target: 'Load', detail: 'fails', stops: true }))).toEqual(['checks', 'Load fails · stops']);
    expect(stepWords(step({ kind: 'sends', target: 'kafka price-changed', detail: 'id' }))).toEqual(['sends', 'kafka price-changed {id}']);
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

describe('stepsTone', () => {
  it('puts a step that needs you before one that changes', () => {
    const flow = (...plans: FlowStep['plan'][]) => ({ plan: 'red', steps: plans.map((plan) => step({ plan })) }) as unknown as Flow;
    expect(stepsTone(flow('indigo', 'red'))).toBe('red');
    expect(stepsTone(flow(undefined, 'indigo'))).toBe('indigo');
    expect(stepsTone(flow(undefined))).toBeUndefined();
  });
});

describe('changeLines', () => {
  it('lists what a plan removes and adds from a flow as diff lines', () => {
    expect(
      changeLines({ mark: 'proven', removed: ['sends kafka price-changed keys id'], added: ['checks items.price value'] }),
    ).toEqual([
      ['−', 'sends kafka price-changed keys id'],
      ['+', 'checks items.price value'],
    ]);
  });

  it('lists the whole signature of a flow only one side has', () => {
    expect(changeLines({ mark: 'added', signature: ['writes items'] })).toEqual([['+', 'writes items']]);
    expect(changeLines({ mark: 'look here', reads_changed_data: ['items.price'] })).toEqual([]);
  });
});

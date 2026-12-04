import { describe, expect, it } from 'vitest';
import { dependents } from './dependents';
import type { Line } from './view';

const line = (from: string, to: string, kind = 'USES_CONTRACT_OF'): Line => ({
  id: `${kind}:${from}->${to}`,
  from,
  to,
  kind,
  reads_as: 'uses',
  links: 1,
  evidence_type: 'resolved',
  evidence_counts: { resolved: 1 },
  rules: [],
  contracts: [],
});

describe('dependents', () => {
  it('walks up runtime lines, nearest first, and skips build and deploy lines', () => {
    const lines = [
      line('web', 'api'),
      line('gateway', 'web', 'SELECTS'),
      line('worker', 'api', 'CONNECTS_TO'),
      line('lib-user', 'api', 'REQUIRES'),
      line('ops', 'api', 'DEPLOYS'),
      line('api', 'db'),
      line('gateway', 'api'),
    ];
    const found = dependents(['api'], lines);
    const by = Object.fromEntries(found.map((d) => [d.id, d]));
    expect(Object.keys(by).sort()).toEqual(['gateway', 'web', 'worker']);
    expect(by.web.depth).toBe(1);
    expect(by.gateway.depth).toBe(1);
    expect(by.gateway.through).toBeNull();
    expect(by.worker.lines[0].kind).toBe('CONNECTS_TO');
  });

  it('names the box needed on the way and stops at cycles', () => {
    const found = dependents(['db'], [line('api', 'db'), line('web', 'api'), line('api', 'web')]);
    expect(found).toEqual([
      expect.objectContaining({ id: 'api', depth: 1, through: null }),
      expect.objectContaining({ id: 'web', depth: 2, through: 'api' }),
    ]);
  });

  it('starts from every box of a group', () => {
    const found = dependents(['a1', 'a2'], [line('x', 'a1'), line('y', 'a2'), line('a1', 'a2')]);
    expect(found.map((d) => d.id).sort()).toEqual(['x', 'y']);
  });
});

import { describe, expect, it } from 'vitest';
import { chipWords, chipsByLine } from './CodePane';
import type { SourceLink } from './view';

const link = (line: number, relation: string, name: string, extra: Partial<SourceLink> = {}): SourceLink => ({
  line,
  relation,
  id: `${relation}:${name}`,
  name,
  kind: null,
  contract: relation !== 'CALLS',
  ...extra,
});

describe('code pane chips', () => {
  it('says what the line does, inward for what it serves or hears', () => {
    expect(chipWords(link(3, 'READS', 'items'))).toBe('→ reads items');
    expect(chipWords(link(3, 'HANDLES', 'GET /items/{id}'))).toBe('← serves GET /items/{id}');
    expect(chipWords(link(3, 'CONSUMES', 'price-changed'))).toBe('← listens to price-changed');
    expect(chipWords(link(3, 'SOME_NEW_LINK', 'x'))).toBe('→ some new link x');
  });

  it('groups links by line and drops repeats of the same words', () => {
    const lines = chipsByLine([
      link(4, 'CALLS', 'Load', { id: 'a' }),
      link(4, 'CALLS', 'Load', { id: 'b' }),
      link(4, 'READS', 'items'),
      link(9, 'WRITES', 'items'),
    ]);
    expect([...lines.keys()]).toEqual([4, 9]);
    expect(lines.get(4)!.map(chipWords)).toEqual(['→ calls Load', '→ reads items']);
  });
});

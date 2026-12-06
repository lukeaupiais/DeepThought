import { describe, expect, it } from 'vitest';
import { choiceLabel, groupingLine, insideWords, offered } from './grouping';
import type { ArchitectureView } from './view';

const view = {
  grouping: {
    by: 'owner',
    words: 'owners declared in CODEOWNERS',
    choices: [
      { by: 'owner', words: 'owners declared in CODEOWNERS', declared: true, groups_parts: true, groups: 3, lines: 10, lines_inside: 6 },
      { by: 'namespace', words: 'Kubernetes namespaces', declared: true, groups_parts: false, groups: 9 },
      { by: 'folder', words: 'the folders the parts live in', declared: true, groups_parts: true, groups: 4, lines: 10, lines_inside: 8 },
      { by: 'links', words: 'the runtime links between the parts', declared: false, groups_parts: true },
    ],
  },
} as unknown as ArchitectureView;

describe('grouping words', () => {
  it('says where the areas come from and how many lines stay inside', () => {
    expect(groupingLine(view)).toBe('Areas by owners declared in CODEOWNERS; 60% of lines stay inside an area.');
  });
  it('offers only groupings that group the parts', () => {
    expect(offered(view).map((c) => c.by)).toEqual(['owner', 'folder', 'links']);
  });
  it('labels a choice by name and size, links as suggested', () => {
    expect(choiceLabel(view.grouping!.choices[0])).toBe('Owners · 3 groups');
    expect(choiceLabel(view.grouping!.choices[3])).toBe('Runtime links (suggested)');
    expect(insideWords({ lines: 0 })).toBe('');
  });
});

import { drawnMeta } from './drawn';

describe('declared area of one part', () => {
  it('names the part it holds', () => {
    const area = { id: 'a', name: '@ml-team', kind: 'area', group: 'area', members: ['r::ml'], part_names: ['ml'] } as never;
    expect(drawnMeta(area)).toBe('ml');
    const named = { id: 'b', name: 'ml', kind: 'area', group: 'area', members: ['r::ml'], part_names: ['ml'] } as never;
    expect(drawnMeta(named)).toBe('1 part');
  });
});

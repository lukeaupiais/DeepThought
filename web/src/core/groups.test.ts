import { describe, expect, it } from 'vitest';
import { GROUP_MAX, GROUP_OVER, folderKeys, groupId, groupView } from './groups';
import type { Box, Line } from './view';

const box = (root: string): Box => ({
  id: `repo::${root}`,
  name: root.split('/').pop()!,
  kind: 'go_module',
  group: 'package',
  root,
  manifest: `${root}/go.mod`,
  files: 2,
  shared_name: false,
});

const line = (from: string, to: string, links = 1): Line => ({
  id: `line:${from}-${to}`,
  from: `repo::${from}`,
  to: `repo::${to}`,
  kind: 'IMPORTS',
  reads_as: 'imports',
  links,
  evidence_type: 'resolved',
  evidence_counts: { resolved: links },
  rules: ['r1'],
  contracts: [],
});

/** n boxes under each top-level folder. */
const boxes = (folders: Record<string, number>) =>
  Object.entries(folders).flatMap(([f, n]) => Array.from({ length: n }, (_, i) => box(`${f}/p${i}`)));

describe('folder groups', () => {
  it('leaves a small map as it is', () => {
    const small = boxes({ a: 3, b: 3 });
    const out = groupView(small, [line('a/p0', 'b/p0')], new Set());
    expect(out.boxes).toBe(small);
    expect(out.groupOf.size).toBe(0);
  });

  it('groups a large map by top-level folder and adds up lines between groups', () => {
    const many = boxes({ a: 20, b: 15, c: 10, solo: 1 });
    expect(many.length).toBeGreaterThan(GROUP_OVER);
    const lines = [line('a/p0', 'b/p0', 2), line('a/p1', 'b/p3', 3), line('a/p0', 'a/p1', 4), line('b/p0', 'solo/p0')];
    const out = groupView(many, lines, new Set());
    const ids = out.boxes.map((b) => b.id).sort();
    // a has more than GROUP_MAX boxes but they differ only below a/, so it is split one level deeper
    expect(ids).toContain(groupId('b'));
    expect(ids).toContain(groupId('c'));
    expect(ids).toContain('repo::solo/p0');
    const ab = out.lines.find((l) => l.from.startsWith('folder:a') && l.to === groupId('b'));
    expect(ab).toBeUndefined(); // a was split into one-box folders, so its lines stay per box
    const toB = out.lines.filter((l) => l.to === groupId('b'));
    expect(toB.reduce((n, l) => n + l.links, 0)).toBe(5);
    expect(out.lines.find((l) => l.from === groupId('b') && l.to === 'repo::solo/p0')?.links).toBe(1);
  });

  it('sums lines between two closed groups and counts lines inside one', () => {
    const many = boxes({ a: 12, b: 12, c: 12, d: 12 });
    const lines = [line('a/p0', 'b/p0', 2), line('a/p1', 'b/p3', 3), line('a/p0', 'a/p1', 4)];
    const out = groupView(many, lines, new Set());
    const ab = out.lines.find((l) => l.from === groupId('a') && l.to === groupId('b'))!;
    expect(ab.links).toBe(5);
    expect(ab.evidence_counts).toEqual({ resolved: 5 });
    expect('members' in ab && ab.members).toHaveLength(2);
    expect(out.boxes.find((b) => b.id === groupId('a'))?.links_within).toBe(4);
  });

  it('draws an opened group as its boxes', () => {
    const many = boxes({ a: 12, b: 12, c: 12, d: 12 });
    const out = groupView(many, [line('a/p0', 'b/p0')], new Set(['a']));
    expect(out.boxes.filter((b) => b.id.startsWith('repo::a/'))).toHaveLength(12);
    expect(out.lines[0].from).toBe('repo::a/p0');
    expect(out.lines[0].to).toBe(groupId('b'));
  });

  it('splits a too-large folder by the next level', () => {
    const deep = [
      ...Array.from({ length: GROUP_MAX }, (_, i) => box(`svc/x/p${i}`)),
      ...Array.from({ length: GROUP_MAX }, (_, i) => box(`svc/y/p${i}`)),
    ];
    const keys = folderKeys(deep);
    expect(new Set(keys.values())).toEqual(new Set(['svc/x', 'svc/y']));
  });
});

describe('widely used boxes', () => {
  it('lists lines into a box many others use instead of drawing them', () => {
    const many = boxes({ a: 1, b: 1, c: 1, d: 1, e: 1, f: 1, g: 1, h: 1, i: 1, j: 1, lib: 1, z: 31 });
    const users = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i', 'j'];
    const lines = [...users.map((u) => line(`${u}/p0`, 'lib/p0')), line('a/p0', 'b/p0')];
    const out = groupView(many, lines, new Set());
    expect(out.lines.map((l) => l.id)).toEqual(['line:a/p0-b/p0']);
    expect(out.hidden).toHaveLength(10);
    expect(out.boxes.find((b) => b.id === 'repo::lib/p0')?.used_by).toBe(10);
    expect(many.find((b) => b.id === 'repo::lib/p0')?.used_by).toBeUndefined();
  });
});

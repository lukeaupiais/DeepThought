import { describe, expect, it } from 'vitest';
import { ago, baseWords, liveWords, markFor } from './Live';
import type { LiveStatus } from './view';

const status = (over: Partial<LiveStatus> = {}): LiveStatus => ({
  repo_url: 'shop',
  workspace: 'shop',
  state: 'ready',
  error: null,
  snapshot_id: 's2',
  version: 2,
  indexed_at: '2026-12-16T10:00:00Z',
  seconds: 8.2,
  saved: ['catalog/main.go'],
  base: { ref: 'HEAD', commit: 'a1b2c3d4e5f6', snapshot_id: 's1', state: 'ready', error: null },
  changed_files: ['catalog/main.go'],
  changed_count: 1,
  ...over,
});
const now = Date.parse('2026-12-16T10:00:03Z');

describe('live bar words', () => {
  it('says what was saved and how long the re-index took', () => {
    expect(liveWords(status(), now)).toEqual({ tone: 'ok', text: 'main.go saved 3 s ago → re-indexed in 8.2 s → picture updated' });
    expect(liveWords(status({ state: 'indexing', saved: ['a', 'b'] }), now).text).toBe('2 files saved → re-indexing… (the picture is behind)');
    expect(liveWords(status({ state: 'failed', error: 'scip-go failed' }), now).tone).toBe('bad');
    expect(liveWords(status({ version: 1 }), now).text).toBe('Your working copy, indexed 3 s ago');
  });

  it('names the base', () => {
    expect(baseWords(status())).toBe('last commit (a1b2c3d)');
    expect(baseWords(status({ base: { ref: 'main', commit: 'ffff0000aaaa', snapshot_id: null, state: 'indexing', error: null } }))).toBe('main (ffff000), indexing…');
    expect(ago('2026-12-16T09:58:00Z', now)).toBe('2 min ago');
  });
});

describe('change marks', () => {
  const marks = {
    comp: { change: 'inside', words: 'getItem', files: 1, declarations: 1 },
    'catalog/main.go': { change: 'changed', words: 'getItem', files: 1, declarations: 1 },
    'qn::getItem': { change: 'changed', words: 'changed', files: 0, declarations: 1 },
  };
  it('finds a box by id, the symbol or path it opens, or its members', () => {
    expect(markFor(marks, { id: 'comp' })?.change).toBe('inside');
    expect(markFor(marks, { id: 'x', open: { component: 'comp', path: 'catalog/main.go' } })?.change).toBe('changed');
    expect(markFor(marks, { id: 'x', open: { component: 'comp', path: 'catalog/main.go', symbol: 'qn::getItem' } })?.words).toBe('changed');
    expect(markFor(marks, { id: 'area', members: ['other', 'comp'] })?.words).toBe('getItem');
    expect(markFor(marks, { id: 'web' })).toBeNull();
    expect(markFor(null, { id: 'comp' })).toBeNull();
  });
});

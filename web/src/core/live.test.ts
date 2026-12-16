import { describe, expect, it } from 'vitest';
import { ago, baseWords, countWords, liveWords, markFor, namedCount, stepWords, withChanges } from './Live';
import type { LineChange, LiveStatus } from './view';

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
    expect(
      liveWords(
        status({ state: 'indexing', saved: ['src/a.py'], read_since: { version: 1, files: ['src/a.py'], count: 1, seconds: 0.3 } }),
        now,
      ).text,
    ).toBe('a.py saved → code changes marked in 0.3 s → links and contracts re-indexing…');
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

const link = (id: string, from: string, to: string, change: string, words: string): LineChange => ({ id, from, to, kind: 'USES_CONTRACT_OF', reads_as: 'uses', change, words });
const drawn = (id: string, from: string, to: string, members: string[] = []) => ({ id, from, to, kind: 'DRAWN', reads_as: 'calls', label: 'calls', members });

describe('changed links', () => {
  const boxes = [{ id: 'web' }, { id: 'api', runs_as: [{ id: 'api-deploy' }] }, { id: 'area:data', members: ['db'] }];

  it('marks the drawn line that holds an added or changed link', () => {
    const { lines, kinds } = withChanges(boxes, [drawn('d1', 'web', 'api', ['l1'])], [link('l1', 'web', 'api', 'added', 'new: uses · GET /items')]);
    expect(kinds.get('d1')).toBe('added');
    expect(lines[0].label).toBe('new · calls');
  });

  it('draws a link that is gone between the boxes it joined', () => {
    const { lines, kinds } = withChanges<ReturnType<typeof drawn>>(boxes, [], [link('l2', 'api-deploy', 'db', 'removed', 'gone: uses')]);
    expect(lines).toHaveLength(1);
    expect(lines[0]).toMatchObject({ from: 'api', to: 'area:data', label: 'gone: uses' });
    expect(kinds.get(lines[0].id)).toBe('removed');
  });

  it('says a gone link on a line still drawn, and skips links inside one box', () => {
    const { lines, kinds } = withChanges(
      boxes,
      [drawn('d1', 'web', 'api')],
      [link('l3', 'web', 'api', 'removed', 'gone: uses'), link('l4', 'web', 'web', 'removed', 'gone: uses')],
    );
    expect(lines).toHaveLength(1);
    expect(kinds.get('d1')).toBe('changed');
  });

  it('counts links in the bar', () => {
    expect(countWords({ files: 1, declarations: 2, lines: 1 })).toBe('1 file · 2 declarations · 1 link changed');
    expect(countWords({ files: 0, declarations: 0 })).toBe('no changes');
  });
});

describe('graph plan check', () => {
  it('reads steps and by-file lists', () => {
    expect(stepWords('e1: + add check (in a.py)')).toBe('+ add check (in a.py)');
    expect(namedCount(['a.py: f, g', 'b.py: h'])).toBe(3);
    expect(namedCount([])).toBe(0);
  });
});

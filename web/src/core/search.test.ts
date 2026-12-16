import { describe, expect, it } from 'vitest';
import { jumpFor, parsePlace, resultKind } from './Search';
import type { SearchResult } from './view';

const result = (group: SearchResult['group'], extra: Partial<SearchResult> = {}): SearchResult => ({
  group,
  id: 'id',
  name: 'name',
  kind: null,
  uses: null,
  ...extra,
});

describe('go to anything', () => {
  it('reads a pasted path:line, with or without a column', () => {
    expect(parsePlace('catalog/main.go:32')).toEqual({ path: 'catalog/main.go', line: 32 });
    expect(parsePlace(' ./web/src/page.ts:4:7 ')).toEqual({ path: 'web/src/page.ts', line: 4 });
    expect(parsePlace('items.price')).toBeNull();
    expect(parsePlace('GET /items/{id}')).toBeNull();
    expect(parsePlace('a.py:0')).toBeNull();
  });

  it('opens each kind of result at its level', () => {
    expect(jumpFor(result('service', { id: 'c1', name: 'catalog' }))).toEqual({ to: 'service', component: 'c1', name: 'catalog' });
    expect(jumpFor(result('contract', { id: 'k1', name: 'items', file: 'a.go', line: 24 }))).toEqual({ to: 'data', contract: 'k1', path: 'a.go', line: 24, name: 'items' });
    expect(jumpFor(result('contract', { id: 'k2', name: 'unused' }))).toBeNull();
    expect(jumpFor(result('code', { file: 'a.go', line: 9, name: 'Load' }))).toEqual({ to: 'code', path: 'a.go', line: 9, name: 'Load' });
    expect(jumpFor(result('file', { id: 'a.go', name: 'a.go' }))).toEqual({ to: 'code', path: 'a.go', line: 1, name: 'a.go' });
  });

  it('says kinds in words', () => {
    expect(resultKind(result('contract', { kind: 'DbColumn' }))).toBe('database column');
    expect(resultKind(result('service', { kind: 'compose_service' }))).toBe('compose service');
    expect(resultKind(result('code', { kind: 'Function' }))).toBe('function');
  });
});

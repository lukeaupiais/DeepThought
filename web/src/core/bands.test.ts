import { describe, expect, it } from 'vitest';
import { areaItems, codeItems, enter, folderItems, serviceItems } from './bands';
import type { Spot } from './Panel';
import type { ArchitectureView, Box, InsideView } from './view';

const box = (id: string, extra: Partial<Box> & Record<string, unknown> = {}): Box =>
  ({ id, name: id, kind: 'folder', group: 'inside', root: null, manifest: null, files: 1, shared_name: false, ...extra }) as Box;
const arch = (level: 'system' | 'area', boxes: Box[]) => ({ level, boxes }) as unknown as ArchitectureView;
const inside = (boxes: Box[]) => ({ level: 'inside', boxes }) as unknown as InsideView;

const spot: Spot = {
  level: 'code',
  area: 'area:b',
  drawn: 'svc:api',
  component: 'cmp:api',
  folder: 'api/handlers',
  file: 'api/handlers/items.go',
  lens: { path: 'api/handlers/items.go', line: 30 },
};

describe('the bands of the panel', () => {
  it('lists the areas of a system and marks the one on the path', () => {
    const items = areaItems(arch('system', [box('area:a'), box('area:b')]), spot);
    expect(items.map((x) => [x.key, x.on])).toEqual([['area:a', false], ['area:b', true]]);
    expect(areaItems(arch('area', [box('x')]), spot)).toEqual([]);
  });

  it('lists the parts of an area that have code, not those outside it', () => {
    const view = arch('area', [
      box('svc:api', { open: { component: 'cmp:api' }, area: 'area:b', outside: false }),
      box('svc:db', { area: 'area:b', outside: false }),
      box('svc:web', { open: { component: 'cmp:web' }, area: 'area:c', outside: true }),
    ]);
    const items = serviceItems(view, spot);
    expect(items.map((x) => x.key)).toEqual(['svc:api']);
    expect(items[0].on).toBe(true);
  });

  it('marks the folder holding the file in view, and leaves tests out', () => {
    const view = inside([
      box('f:handlers', { name: 'handlers', open: { path: 'api/handlers' } }),
      box('f:store', { name: 'store', open: { path: 'api/store' } }),
      box('f:tests', { name: 'tests', open: { path: 'api/tests' }, test: true }),
    ]);
    const items = folderItems(view, spot);
    expect(items.map((x) => [x.name, x.on])).toEqual([['handlers/', true], ['store/', false]]);
  });

  it('marks the declaration the line sits in', () => {
    const at = (id: string, line: number) => box(id, { kind: 'function', file_path: 'api/handlers/items.go', line });
    const file = box('items.go', { kind: 'File', file_path: 'api/handlers/items.go', line: 1 });
    const param = box('id', { kind: 'Parameter', file_path: 'api/handlers/items.go', line: 29 });
    const items = codeItems(inside([file, at('Delete', 50), at('Get', 12), at('List', 28), param]), spot);
    expect(items.map((x) => [x.name, x.on])).toEqual([['Get', false], ['List', true], ['Delete', false]]);
  });

  it('keeps what is below the name on the path, and starts afresh below any other', () => {
    const same = enter(spot, { key: 'area:b', name: 'b', on: true, to: { level: 'area', area: 'area:b' } })!;
    expect(same.lens).toEqual(spot.lens);
    expect(same.level).toBe('area');
    const other = enter(spot, { key: 'area:a', name: 'a', on: false, to: { level: 'area', area: 'area:a' } })!;
    expect(other).toMatchObject({ level: 'area', area: 'area:a', component: null, lens: null, folder: undefined });
  });
});

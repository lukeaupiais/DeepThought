import ELK from 'elkjs/lib/elk.bundled.js';
import { describe, expect, it } from 'vitest';
import { defaultFilters, layout, routePath, visible } from './layout';
import type { Box, Line, ServiceMap } from './view';

const box = (name: string, kind = 'go_module'): Box => ({
  id: `repo::${name}`,
  name,
  kind,
  group: 'package',
  root: name,
  manifest: `${name}/go.mod`,
  files: 3,
  shared_name: false,
});

const line = (from: string, to: string, kind: string, counts: Record<string, number>): Line => ({
  id: `line:${from}-${to}-${kind}`,
  from: `repo::${from}`,
  to: `repo::${to}`,
  kind,
  reads_as: 'uses',
  links: Object.values(counts).reduce((a, b) => a + b, 0),
  evidence_type: Object.keys(counts)[0],
  evidence_counts: counts,
  rules: [],
  contracts: [],
});

const map: ServiceMap = {
  format: 'deepthought.view/1',
  level: 'services',
  repo_url: 'repo',
  snapshot_id: 'rev',
  boxes: [box('web'), box('api'), box('db-tools'), box('lonely')],
  lines: [
    line('web', 'api', 'USES_CONTRACT_OF', { pattern_matched: 2 }),
    line('api', 'db-tools', 'REQUIRES', { resolved: 1 }),
    line('web', 'db-tools', 'REQUIRES', { name_matched: 1 }),
  ],
  summary: { boxes: 4, lines: 3, links: 4, unconnected_boxes: 1, links_left_out: 0 },
  complete: true,
  reading: '',
};

describe('visible', () => {
  it('keeps every line and box by default for a small system', () => {
    const shown = visible(map, defaultFilters(map));
    expect(shown.boxes).toHaveLength(4);
    expect(shown.lines).toHaveLength(3);
  });

  it('drops lines by evidence and kind, and unlinked boxes on request', () => {
    const filters = defaultFilters(map);
    filters.evidence.delete('name_matched');
    filters.kinds.delete('USES_CONTRACT_OF');
    filters.unlinked = false;
    const shown = visible(map, filters);
    expect(shown.lines.map((l) => l.id)).toEqual(['line:api-db-tools-REQUIRES']);
    expect(shown.boxes.map((b) => b.name)).toEqual(['api', 'db-tools']);
  });

  it('hides contracts by kind, and contracts only one component touches', () => {
    const contract = (name: string, kind: string, components: number): Box => ({
      ...box(name, kind),
      group: 'contract',
      components,
      shared: components > 1,
    });
    const data = {
      ...map,
      boxes: [box('orders'), box('billing'), contract('orders-table', 'db_table', 2), contract('jobs', 'queue', 1), contract('GET /x', 'http_route', 2)],
      lines: [
        line('orders', 'orders-table', 'WRITES', { resolved: 1 }),
        line('orders-table', 'billing', 'READS', { resolved: 1 }),
        line('billing', 'jobs', 'PUBLISHES', { pattern_matched: 1 }),
        line('orders', 'GET /x', 'REQUESTS', { pattern_matched: 1 }),
        line('GET /x', 'billing', 'HANDLES', { pattern_matched: 1 }),
      ],
    };
    const filters = defaultFilters(data);
    // Routes are only called, so they start hidden: the service map draws calls.
    expect([...filters.contractKinds].sort()).toEqual(['db_table', 'queue']);
    filters.onlyShared = true;
    expect(visible(data, filters).boxes.map((b) => b.name)).toEqual(['orders', 'billing', 'orders-table']);
    filters.onlyShared = false;
    filters.contractKinds.delete('db_table');
    filters.unlinked = false;
    const shown = visible(data, filters);
    expect(shown.boxes.map((b) => b.name)).toEqual(['billing', 'jobs']);
    expect(shown.lines).toHaveLength(1);
  });
});

describe('layout', () => {
  it('places users above what they use, and gives the same picture every time', async () => {
    const elk = new ELK();
    const { boxes, lines } = visible(map, defaultFilters(map));
    const first = await layout(elk, boxes, lines);
    const again = await layout(new ELK(), boxes, lines);
    const y = (name: string) => first.boxes.get(`repo::${name}`)!.y;
    expect(y('web')).toBeLessThan(y('api'));
    expect(y('api')).toBeLessThan(y('db-tools'));
    expect([...again.boxes.entries()]).toEqual([...first.boxes.entries()]);
    expect([...again.routes.entries()]).toEqual([...first.routes.entries()]);
    for (const route of first.routes.values()) {
      // Right angles only: each step keeps x or y.
      for (let i = 1; i < route.length; i++) {
        const straight = Math.abs(route[i].x - route[i - 1].x) < 0.5 || Math.abs(route[i].y - route[i - 1].y) < 0.5;
        expect(straight, JSON.stringify(route)).toBe(true);
      }
    }
  });

  it('writes a route as an SVG path', () => {
    expect(routePath([{ x: 0, y: 0 }, { x: 0, y: 10 }, { x: 5, y: 10 }])).toBe('M0 0 L0 10 L5 10');
  });
});

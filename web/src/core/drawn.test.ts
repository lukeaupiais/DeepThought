import { describe, expect, it } from 'vitest';
import { crossings, foldAround, layoutStar, lineWords } from './drawn';
import type { Box, Layer, Line } from './view';

const box = (id: string, layer: Layer): Box & { layer: Layer } => ({
  id,
  name: id,
  kind: 'go_module',
  group: 'drawn',
  root: id,
  manifest: null,
  files: 1,
  shared_name: false,
  layer,
});

const line = (from: string, to: string, label = 'calls · 2 gRPC methods'): Line & { label: string } => ({
  id: `${from}->${to}`,
  from,
  to,
  kind: 'DRAWN',
  reads_as: label,
  label,
  links: 1,
  evidence_type: 'resolved',
  evidence_counts: {},
  rules: [],
  contracts: [],
});

describe('lineWords', () => {
  it('keeps a short label on one row', () => {
    expect(lineWords('calls · 2 gRPC methods')).toEqual(['calls 2 gRPC methods']);
  });
  it('puts the verb on its own row and cuts a long name from the front', () => {
    const rows = lineWords('calls · hipstershop.RecommendationService/ListRecommendations');
    expect(rows[0]).toBe('calls');
    expect(rows[1].endsWith('ListRecommendations')).toBe(true);
    expect(rows[1].length).toBeLessThanOrEqual(28);
  });
  it('shows at most three rows', () => {
    expect(lineWords('calls · a; sends · b; shares · c; uses · d')).toEqual(['calls a', 'sends b', '+2 more']);
  });
});

describe('foldAround', () => {
  const boxes = ['f', 'a', 'b', 'c', 'd', 'e', 'g', 'h', 'i', 'j'].map((id) => box(id, id === 'f' ? 'entry' : 'services'));
  const lines = [line('f', 'a'), line('f', 'b'), line('a', 'b'), line('c', 'd')];
  it('keeps the focus, its hops and only the lines that touch the focus', () => {
    const folded = foldAround(boxes, lines, 'f');
    expect(folded.boxes.map((b) => b.id).sort()).toEqual(['a', 'b', 'f']);
    expect(folded.lines.map((l) => l.id).sort()).toEqual(['f->a', 'f->b']);
    expect(folded.more).toHaveLength(7);
  });
  it('shows a focus with no lines among the busiest boxes, with all their lines', () => {
    const folded = foldAround(boxes, lines, 'j');
    expect(folded.boxes).toHaveLength(9);
    expect(folded.boxes.map((b) => b.id)).toContain('j');
    expect(folded.lines.map((l) => l.id)).toContain('a->b');
  });
  it('keeps a pinned box without drawing its own lines', () => {
    const folded = foldAround(boxes, lines, 'f', new Set(), 9, new Set(['c']));
    expect(folded.boxes.map((b) => b.id)).toContain('c');
    expect(folded.lines.map((l) => l.id)).not.toContain('c->d');
  });
});

describe('layoutStar', () => {
  const boxes = [box('client', 'clients'), box('f', 'entry'), box('a', 'services'), box('b', 'services'), box('db', 'data')];
  const lines = [line('client', 'f'), line('f', 'a'), line('f', 'b'), line('a', 'f', 'sends · topic'), line('f', 'db', 'connects to')];
  it('draws one box per row in layer order, with no crossings', () => {
    const placed = layoutStar(boxes, lines, 'f')!;
    const ys = ['client', 'f', 'a', 'b', 'db'].map((id) => placed.boxes.get(id)!.y);
    expect([...ys].sort((x, y) => x - y)).toEqual(ys);
    expect(crossings(placed)).toBe(0);
    expect(placed.bands.map((b) => b.layer)).toEqual(['clients', 'entry', 'services', 'data']);
    expect(placed.boxWords.get('a')).toBe('calls 2 gRPC methods');
  });
  it('declines a picture with a line that misses the focus', () => {
    expect(layoutStar(boxes, [...lines, line('a', 'b')], 'f')).toBeNull();
  });
});

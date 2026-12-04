import {
  BaseEdge,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  Controls,
  MiniMap,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
} from '@xyflow/react';
import { memo, useMemo } from 'react';
import { routePath, type Placed } from './layout';
import { kindWords, type Box, type Line } from './view';

type BoxData = { box: Box; dimmed: boolean };
type LineData = { line: Line; route: { x: number; y: number }[]; dimmed: boolean };
type BoxNodeType = Node<BoxData, 'box'>;
type LineEdgeType = Edge<LineData, 'route'>;

const BoxNode = memo(({ data, selected }: NodeProps<BoxNodeType>) => (
  <div
    className={`dt-box dt-box-${data.box.group}${selected ? ' is-selected' : ''}${
      data.dimmed ? ' is-dimmed' : ''
    }`}
    title={data.box.root ? `${data.box.name} · ${data.box.root}/` : data.box.name}
  >
    <Handle type="target" position={Position.Top} className="dt-handle" isConnectable={false} />
    <div className="dt-box-name">{data.box.name}</div>
    <div className="dt-box-meta">
      {kindWords(data.box.kind)}
      {data.box.files ? ` · ${data.box.files} files` : ''}
    </div>
    {data.box.shared_name && data.box.manifest && (
      <div className="dt-box-meta" title={data.box.manifest}>
        {data.box.manifest}
      </div>
    )}
    <Handle type="source" position={Position.Bottom} className="dt-handle" isConnectable={false} />
  </div>
));

/** Line style is the evidence: solid resolved, dashed pattern-matched, dotted name-matched. */
export const DASH: Record<string, string | undefined> = {
  resolved: undefined,
  pattern_matched: '7 4',
  name_matched: '2 4',
};

const RouteEdge = memo(({ id, data, selected, markerEnd }: EdgeProps<LineEdgeType>) => {
  if (!data) return null;
  const width = Math.min(3, 1.25 + Math.log2(data.line.links) * 0.5);
  return (
    <BaseEdge
      id={id}
      path={routePath(data.route)}
      markerEnd={markerEnd}
      interactionWidth={14}
      className={`dt-line${selected ? ' is-selected' : ''}${data.dimmed ? ' is-dimmed' : ''}`}
      style={{ strokeDasharray: DASH[data.line.evidence_type], strokeWidth: selected ? width + 1 : width }}
    />
  );
});

const nodeTypes = { box: BoxNode };
const edgeTypes = { route: RouteEdge };

export interface CanvasProps {
  boxes: Box[];
  lines: Line[];
  placed: Placed;
  selected: { box?: string; line?: string };
  onSelectBox(id: string | undefined): void;
  onSelectLine(id: string | undefined): void;
}

export function Canvas({ boxes, lines, placed, selected, onSelectBox, onSelectLine }: CanvasProps) {
  // With a box selected, everything not touching it steps back.
  const focus = useMemo(() => {
    if (!selected.box) return null;
    const near = new Set([selected.box]);
    for (const l of lines) {
      if (l.from === selected.box) near.add(l.to);
      if (l.to === selected.box) near.add(l.from);
    }
    return near;
  }, [lines, selected.box]);

  const nodes = useMemo<BoxNodeType[]>(
    () =>
      boxes.map((box) => {
        const at = placed.boxes.get(box.id)!;
        return {
          id: box.id,
          type: 'box',
          position: { x: at.x, y: at.y },
          width: at.width,
          height: at.height,
          data: { box, dimmed: focus !== null && !focus.has(box.id) },
          selected: selected.box === box.id,
          draggable: false,
          connectable: false,
        };
      }),
    [boxes, placed, focus, selected.box],
  );

  const edges = useMemo<LineEdgeType[]>(
    () =>
      lines
        .filter((line) => placed.routes.has(line.id))
        .map((line) => ({
          id: line.id,
          type: 'route',
          source: line.from,
          target: line.to,
          selected: selected.line === line.id,
          markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 },
          data: {
            line,
            route: placed.routes.get(line.id)!,
            dimmed: focus !== null && line.from !== selected.box && line.to !== selected.box,
          },
        })),
    [lines, placed, focus, selected.box, selected.line],
  );

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable
      fitView
      minZoom={0.05}
      maxZoom={2.5}
      proOptions={{ hideAttribution: false }}
      onNodeClick={(_, node) => onSelectBox(node.id)}
      onEdgeClick={(_, edge) => onSelectLine(edge.id)}
      onPaneClick={() => {
        onSelectBox(undefined);
        onSelectLine(undefined);
      }}
    >
      <Controls showInteractive={false} />
      <MiniMap pannable zoomable className="dt-minimap" />
    </ReactFlow>
  );
}

import {
  useReactFlow,
  useViewport,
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
import { memo, useEffect, useMemo, type CSSProperties } from 'react';
import { routePath, type Placed } from './layout';
import { badgeTexts, boxLabel, boxMeta, shortNames, type Box, type Line, type Marks } from './view';

type BoxData = { box: Box; dimmed: boolean; marks?: Marks[string]; short: string };
type LineData = { line: Line; route: { x: number; y: number }[]; dimmed: boolean };
type BoxNodeType = Node<BoxData, 'box'>;
type LineEdgeType = Edge<LineData, 'route'>;

const BoxNode = memo(({ data, selected }: NodeProps<BoxNodeType>) => (
  <div
    className={`dt-box dt-box-${data.box.group}${data.box.start ? ' is-start' : ''}${selected ? ' is-selected' : ''}${
      data.dimmed ? ' is-dimmed' : ''
    }${
      data.marks?.gap || data.marks?.left || data.marks?.not_done
        ? ' has-gap'
        : data.marks?.edit || data.marks?.done
          ? ' has-edit'
          : ''
    }`}
    title={
      (data.box.root ? `${boxLabel(data.box)} · ${data.box.root}/` : boxLabel(data.box)) +
      (data.box.open ? '\nDouble-click to open' : '')
    }
  >
    <Handle type="target" position={Position.Top} className="dt-handle" isConnectable={false} />
    <div className="dt-box-name">{boxLabel(data.box)}</div>
    <div className="dt-box-short">{data.short}</div>
    <div className="dt-box-meta">{boxMeta(data.box)}</div>
    {data.marks && <PlanBadges marks={data.marks} />}
    {data.box.shared_name && data.box.manifest && (
      <div className="dt-box-meta" title={data.box.manifest}>
        {data.box.manifest}
      </div>
    )}
    <Handle type="source" position={Position.Bottom} className="dt-handle" isConnectable={false} />
  </div>
));

/** What a plan, or a change reviewed against it, names in a box. */
export function PlanBadges({ marks }: { marks: Marks[string] }) {
  return (
    <div className="dt-badges">
      {badgeTexts(marks).map((b) => (
        <span key={b.text} className={`dt-badge dt-badge-${b.tone}`}>
          {b.text}
        </span>
      ))}
    </div>
  );
}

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
/** Below this zoom a box's full name and details are too small to read. */
const FAR_ZOOM = 0.7;
const edgeTypes = { route: RouteEdge };

export interface CanvasProps {
  boxes: Box[];
  lines: Line[];
  placed: Placed;
  selected: { box?: string; line?: string };
  marks?: Marks;
  onSelectBox(id: string | undefined): void;
  onSelectLine(id: string | undefined): void;
  /** Double-click on a box that opens into a view of its own. */
  onOpenBox(box: Box): void;
  /** Boxes to keep in front instead of the selected box's neighbours. */
  focusOn?: Set<string> | null;
}

export function Canvas({
  boxes,
  lines,
  placed,
  selected,
  marks,
  onSelectBox,
  onSelectLine,
  onOpenBox,
  focusOn,
}: CanvasProps) {
  // Zoomed out until names are too small to read, each box shows its short
  // name only, drawn larger so it stays about the same size on screen.
  const { zoom } = useViewport();
  const far = zoom < FAR_ZOOM;
  const short = useMemo(() => shortNames(boxes), [boxes]);

  // Boxes brought to the front are also brought into view, readable.
  const flow = useReactFlow();
  useEffect(() => {
    if (!focusOn?.size) return;
    const ids = [...focusOn].filter((id) => placed.boxes.has(id)).map((id) => ({ id }));
    if (ids.length) void flow.fitView({ nodes: ids, padding: 0.15, duration: 300 });
  }, [focusOn, placed, flow]);

  // With a box selected, everything not touching it steps back.
  const focus = useMemo(() => {
    if (focusOn) return focusOn;
    if (!selected.box) return null;
    const near = new Set([selected.box]);
    for (const l of lines) {
      if (l.from === selected.box) near.add(l.to);
      if (l.to === selected.box) near.add(l.from);
    }
    return near;
  }, [lines, selected.box, focusOn]);

  const nodes = useMemo<BoxNodeType[]>(
    () =>
      // Until a new layout arrives, draw only the boxes the last one placed.
      boxes.filter((box) => placed.boxes.has(box.id)).map((box) => {
        const at = placed.boxes.get(box.id)!;
        return {
          id: box.id,
          type: 'box',
          position: { x: at.x, y: at.y },
          width: at.width,
          height: at.height,
          data: {
            box,
            dimmed: focus !== null && !focus.has(box.id),
            marks: marks?.[box.id],
            short: short.get(box.id) ?? boxLabel(box),
          },
          selected: selected.box === box.id,
          draggable: false,
          connectable: false,
        };
      }),
    [boxes, placed, focus, selected.box, marks, short],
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
            dimmed: focusOn
              ? !(focusOn.has(line.from) && focusOn.has(line.to))
              : focus !== null && line.from !== selected.box && line.to !== selected.box,
          },
        })),
    [lines, placed, focus, focusOn, selected.box, selected.line],
  );

  return (
    <ReactFlow
      className={far ? 'is-far' : undefined}
      style={{ '--dt-unzoom': String(1 / Math.max(zoom, 0.05)) } as CSSProperties}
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
      onNodeDoubleClick={(_, node) => onOpenBox((node as BoxNodeType).data.box)}
      zoomOnDoubleClick={false}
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

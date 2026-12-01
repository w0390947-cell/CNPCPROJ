import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from '@xyflow/react';
import { useEffect, useRef, useState } from 'react';
import type { TraceTransfer } from '../../shared/api/generated/algorithm-trace';
import {
  nodeLabels,
  type FlowScenario,
  type NodeId,
  type NodeState,
} from './model';
import '@xyflow/react/dist/style.css';
import styles from './style.module.css';

type DiagramNode = Node<
  {
    label: string;
    status: string;
    tone: 'idle' | 'running' | 'returned' | 'error' | 'received' | 'stale';
    compact: boolean;
  },
  'algorithm'
>;

function ActivityNode({ data }: NodeProps<DiagramNode>) {
  return (
    <div className={styles.node} data-tone={data.tone}>
      <Handle
        type="target"
        position={data.compact ? Position.Top : Position.Left}
      />
      <strong>{data.label}</strong>
      <span>{data.status}</span>
      <Handle
        type="source"
        position={data.compact ? Position.Bottom : Position.Right}
      />
    </div>
  );
}
const nodeTypes = { algorithm: ActivityNode };

// Positions remain stable across stage changes and replay.
type GraphNode = Exclude<NodeId, 'baseline'>;

const wide: Record<GraphNode, [number, number]> = {
  inputs: [0, 0],
  reference: [187, 0],
  execution: [374, 0],
  publish: [561, 0],
  misocp: [187, 114],
  milp: [187, 114],
  scip: [374, 114],
  highs: [374, 114],
  ac_check: [561, 114],
  ac_recovery: [748, 114],
  admm: [0, 236],
  regional: [187, 236],
  rolling: [374, 236],
  targets: [561, 236],
  devices: [748, 236],
  feedback: [748, 344],
};
const narrow: Record<GraphNode, [number, number]> = {
  inputs: [0, 0],
  reference: [151, 0],
  publish: [151, 91],
  misocp: [0, 182],
  milp: [0, 182],
  scip: [151, 182],
  highs: [151, 182],
  ac_check: [0, 273],
  ac_recovery: [151, 273],
  admm: [0, 364],
  regional: [151, 364],
  execution: [0, 455],
  rolling: [151, 455],
  targets: [0, 546],
  devices: [151, 546],
  feedback: [151, 637],
};
const links: readonly [NodeId, NodeId][] = [
  ['inputs', 'reference'],
  ['reference', 'misocp'],
  ['reference', 'milp'],
  ['misocp', 'scip'],
  ['milp', 'highs'],
  ['misocp', 'ac_check'],
  ['ac_recovery', 'scip'],
  ['rolling', 'misocp'],
  ['regional', 'misocp'],
  ['reference', 'admm'],
  ['reference', 'execution'],
  ['admm', 'regional'],
  ['admm', 'execution'],
  ['regional', 'rolling'],
  ['execution', 'rolling'],
  ['rolling', 'targets'],
  ['rolling', 'devices'],
  ['targets', 'devices'],
  ['devices', 'feedback'],
  ['feedback', 'rolling'],
  ['execution', 'publish'],
];
const fit = { padding: 0.08, minZoom: 0.57, maxZoom: 1 };

function describe(
  state: NodeState | undefined,
  inactive: boolean,
): Pick<DiagramNode['data'], 'status' | 'tone'> {
  if (state?.running)
    return inactive
      ? { status: '最后记录为运行中', tone: 'stale' }
      : {
          status: state.running > 1 ? `运行中 · ${state.running} 项` : '运行中',
          tone: 'running',
        };
  if (state?.result === 'error') return { status: '异常退出', tone: 'error' };
  if (state?.result === 'returned')
    return { status: '已返回', tone: 'returned' };
  if (state?.result === 'received')
    return { status: '已有交接记录', tone: 'received' };
  return { status: '暂无记录', tone: 'idle' };
}

export default function AlgorithmGraph({
  scenario,
  states,
  observed,
  transfer,
  animate,
  inactive,
  legacy,
}: {
  scenario: FlowScenario;
  states: ReadonlyMap<NodeId, NodeState>;
  observed: ReadonlySet<NodeId>;
  transfer?: TraceTransfer;
  animate: boolean;
  inactive: boolean;
  legacy: boolean;
}) {
  const size = useRef<HTMLDivElement>(null);
  const [compact, setCompact] = useState(false);
  useEffect(() => {
    const element = size.current;
    if (!element) return;
    let width = element.clientWidth;
    const updateLayout = () => {
      if (width > 0) setCompact(width < 690);
    };
    updateLayout();

    let frame: number | undefined;
    const resize = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width === width) return;
      width = entry.contentRect.width;
      if (width === 0 || frame !== undefined) return;
      // Switching layouts resizes the canvas. Apply it outside observer delivery.
      frame = window.requestAnimationFrame(() => {
        frame = undefined;
        updateLayout();
      });
    });
    resize.observe(element);
    return () => {
      resize.disconnect();
      if (frame !== undefined) window.cancelAnimationFrame(frame);
    };
  }, []);
  const positions = compact ? narrow : wide;
  const showMilp = observed.has('milp') || legacy;
  const showMisocp = observed.has('misocp') || !showMilp;
  const bothSolvers = showMilp && showMisocp;
  const nodes: DiagramNode[] = (Object.keys(positions) as GraphNode[])
    .filter((id) => {
      if (id === 'milp' || id === 'highs') return showMilp;
      if (id === 'misocp' || id === 'scip') return showMisocp;
      if (id === 'ac_recovery') return observed.has(id);
      if (id === 'admm' || id === 'regional')
        return scenario === 'cluster_coordination';
      if (id === 'targets') return scenario === 'single_microgrid';
      return true;
    })
    .map((id) => {
      const [x, y] = positions[id];
      const showOnExtraRow =
        bothSolvers &&
        (id === 'milp' || id === 'highs' || y > positions.misocp[1]);
      const skipClusterRow =
        compact && scenario === 'single_microgrid' && y > positions.admm[1];
      const top =
        y +
        (showOnExtraRow ? (compact ? 91 : 114) : 0) -
        (skipClusterRow ? 91 : 0);
      const description = describe(states.get(id), inactive);
      return {
        id,
        type: 'algorithm',
        position: { x, y: top },
        data: { label: nodeLabels[id], ...description, compact },
        ariaLabel: `${nodeLabels[id]}，${description.status}`,
        style: { width: compact ? 130 : 153 },
      };
    });
  const visible = new Set(nodes.map((node) => node.id));
  const routes = [...links];
  if (
    transfer &&
    !routes.some(
      ([from, to]) => from === transfer.source && to === transfer.target,
    )
  )
    routes.push([transfer.source, transfer.target]);
  const edges: Edge[] = routes
    .filter(([from, to]) => visible.has(from) && visible.has(to))
    .map(([source, target]) => {
      const selected =
        transfer?.source === source && transfer.target === target;
      const color = selected
        ? 'var(--science-accent)'
        : 'var(--science-border)';
      return {
        id: `${source}-${target}${selected && animate ? `-${transfer.sequence}` : ''}`,
        source,
        target,
        type: 'smoothstep',
        animated: selected && animate,
        className: selected ? styles.transfer : undefined,
        style: { stroke: color, strokeWidth: selected ? 2.5 : 1.5 },
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color,
          width: 13,
          height: 13,
        },
        zIndex: selected ? 2 : 0,
      };
    });
  return (
    <div
      className={styles.canvas}
      data-compact={compact}
      data-both-solvers={bothSolvers}
      ref={size}
    >
      <ReactFlow
        key={`${compact}-${bothSolvers}`}
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        zoomOnScroll={false}
        preventScrolling={false}
        fitView
        fitViewOptions={fit}
        minZoom={0.35}
        maxZoom={2}
        aria-label="算法流程节点与连线"
      >
        <Background gap={22} size={1} color="var(--science-border)" />
        <Controls showInteractive={false} aria-label="流程图缩放" />
      </ReactFlow>
    </div>
  );
}

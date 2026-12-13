import { memo } from 'react';
import type { SimulationResult } from '@/shared/api/simulation-client';
import { SingleLineDiagram } from '@/shared/ui/single-line-diagram';
import styles from './topology.module.css';

type RecordedTopology = Pick<
  SimulationResult,
  'topology_nodes' | 'topology_edges'
>;

const busKinds: Record<string, string> = {
  pcc: '并网点 · PCC',
  main: '母线',
  wind: '风电接入',
  pv: '光伏接入',
  flex: '可调资源接入',
};

export const SingleMicrogridTopology = memo(function SingleMicrogridTopology({
  result,
  showSelectionControls,
}: {
  result: RecordedTopology | null;
  showSelectionControls?: boolean;
}) {
  if (!result)
    return <p className={styles.notice}>运行后显示本次算例的母线和支路。</p>;

  const nodes = result.topology_nodes ?? [];
  const edges = result.topology_edges ?? [];
  if (!nodes.length || new Set(nodes.map(({ id }) => id)).size !== nodes.length)
    return <p className={styles.notice}>该结果缺少可绘制的母线接线记录。</p>;

  return (
    <SingleLineDiagram
      label="微电网母线与支路接线图"
      showSelectionControls={showSelectionControls}
      topology={{
        pcc: nodes.find(({ kind }) => kind === 'pcc')?.id,
        buses: nodes.map(({ id, kind }) => ({
          id,
          detail: busKinds[kind] ?? '母线',
        })),
        branches: edges.map((edge) => ({
          id: edge.id,
          from: edge.source,
          to: edge.target,
          transformer: edge.branch_kind === 'transformer',
          detail: `${edge.branch_kind === 'transformer' ? '变压器' : '支路'} · 容量 ${edge.capacity_mva} MVA`,
        })),
      }}
    />
  );
});

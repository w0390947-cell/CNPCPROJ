import type { RadialEnvelope } from '@/shared/api/generated/single-execution';
import type {
  TopologyEdge,
  TopologyNode,
} from '@/shared/api/generated/topology';

type WiringMatch =
  | { branches: readonly TopologyEdge[] }
  | { difference: string };

// Drawn branches have no power-flow direction. Compare endpoint pairs
// independently of the order in which each record lists its elements.
function endpoints(first: string, second: string) {
  return JSON.stringify(first < second ? [first, second] : [second, first]);
}

export function matchReferenceWiring(
  network: RadialEnvelope,
  nodes: readonly TopologyNode[],
  edges: readonly TopologyEdge[],
): WiringMatch {
  const referencePcc = nodes.filter(({ kind }) => kind === 'pcc');
  if (referencePcc.length !== 1)
    return { difference: '参考接线缺少唯一的 PCC 标识。' };
  if (referencePcc[0].id !== network.buses[network.slack])
    return { difference: '两份记录的 PCC 不一致。' };

  const referenceBuses = new Set(nodes.map(({ id }) => id));
  if (
    referenceBuses.size !== nodes.length ||
    referenceBuses.size !== network.buses.length ||
    network.buses.some((id) => !referenceBuses.has(id))
  )
    return { difference: '两份记录的母线编号无法一一对应。' };

  const referenceBranches = new Map(
    edges.map((edge) => [endpoints(edge.source, edge.target), edge]),
  );
  const executionPairs = network.branches.map(({ parent, child }) =>
    endpoints(network.buses[parent], network.buses[child]),
  );
  if (
    edges.length !== executionPairs.length ||
    new Set(edges.map(({ id }) => id)).size !== edges.length ||
    referenceBranches.size !== edges.length ||
    new Set(executionPairs).size !== executionPairs.length
  )
    return { difference: '两份记录的支路数量或标识无法一一对应。' };

  const branches: TopologyEdge[] = [];
  for (const pair of executionPairs) {
    const branch = referenceBranches.get(pair);
    if (!branch) return { difference: '两份记录包含不同的支路端点。' };
    branches.push(branch);
  }
  return { branches };
}

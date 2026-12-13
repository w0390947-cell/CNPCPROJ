import type { SimulationResult } from '@/shared/api/simulation-client';

type RecordedTopology = Pick<
  SimulationResult,
  'topology_nodes' | 'topology_edges'
>;

export function recordedClusterMembers(
  result: SimulationResult | null,
): string[] {
  if (!result) return [];
  const declared = result.metadata.region
    .split(',')
    .map((name) => name.trim())
    .filter(Boolean);
  if (new Set(declared).size > 1) return [...new Set(declared)];

  const members = new Set(
    result.coordination_snapshot?.regions.map(({ name }) => name),
  );
  for (const point of result.cluster_timeseries)
    for (const name of Object.keys(point.regional_import_mw)) members.add(name);
  for (const point of result.admm_history)
    for (const row of point.coordination?.regions ?? [])
      members.add(row.region);
  for (const node of result.topology_nodes ?? [])
    if (node.region) members.add(node.region);
  return [...members];
}

export function recordedMemberTopology(
  result: RecordedTopology,
  region: string,
): RecordedTopology {
  const nodes = result.topology_nodes ?? [];
  const edges = result.topology_edges ?? [];
  const scopedNodes = nodes.filter((node) => node.region === region);
  const scopedEdges = edges.filter((edge) => edge.region === region);
  if (scopedNodes.length || scopedEdges.length)
    return { topology_nodes: scopedNodes, topology_edges: scopedEdges };

  const prefix = `${region}::`;
  const namespaced = nodes.filter(
    (node) => !node.region && node.id.startsWith(prefix),
  );
  if (namespaced.length)
    return {
      topology_nodes: namespaced,
      topology_edges: edges.filter(
        (edge) => !edge.region && edge.id.startsWith(prefix),
      ),
    };

  // Older packaged results identify a member by its PCC and recorded branches.
  const roots = nodes.filter(
    (node) =>
      !node.region && node.kind === 'pcc' && node.id.startsWith(`${region}_`),
  );
  if (roots.length !== 1) return { topology_nodes: [], topology_edges: [] };
  const seen = new Set([roots[0].id]);
  const children = new Map<string, string[]>();
  for (const { region: owner, source, target } of edges) {
    if (owner) continue;
    const outgoing = children.get(source);
    if (outgoing) outgoing.push(target);
    else children.set(source, [target]);
  }
  for (const source of seen)
    for (const target of children.get(source) ?? []) seen.add(target);
  const connected = nodes.filter((node) => seen.has(node.id));
  if (
    connected.some(
      (node) => node.region || (node.kind === 'pcc' && node.id !== roots[0].id),
    )
  )
    return { topology_nodes: [], topology_edges: [] };
  return {
    topology_nodes: connected,
    topology_edges: edges.filter(
      ({ region: owner, source, target }) =>
        !owner && seen.has(source) && seen.has(target),
    ),
  };
}

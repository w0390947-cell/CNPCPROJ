import type {
  InventoryNode,
  InventoryRegion,
  NetworkInventory,
} from '@/shared/api/generated/research-case';
import type { DiagramTopology } from '@/shared/ui/single-line-model';

export function inventoryNodeLabel(node: InventoryNode) {
  return node.station + ' · ' + node.name;
}

// Saved inventory branches have no ID, and a name can recur at different sites.
export const inventoryBranchId = (index: number) => `inventory-branch-${index}`;

export const inventoryResourceLabels = {
  wind: '风电',
  pv: '线路光伏',
  storage: '储能',
  svg: 'SVG',
};

export function inventoryTies(catalog: NetworkInventory) {
  const regions = new Map(catalog.regions.map((region) => [region.id, region]));
  const endpoint = (regionId: string, nodeId: string) => {
    const node = regions.get(regionId)?.nodes.find(({ id }) => id === nodeId);
    return node ? inventoryNodeLabel(node) : nodeId;
  };
  return catalog.ties.map((tie) => ({
    ...tie,
    firstLabel: endpoint(tie.first_region, tie.first_node),
    secondLabel: endpoint(tie.second_region, tie.second_node),
  }));
}

export function inventoryRegionTopology(
  region: InventoryRegion,
  ties: ReturnType<typeof inventoryTies>,
): DiagramTopology {
  const nodes = new Map(
    region.nodes.map((node) => [node.id, inventoryNodeLabel(node)]),
  );
  const resources = new Map<string, Map<string, number>>();
  for (const device of region.resources) {
    const counts = resources.get(device.node) ?? new Map<string, number>();
    const label = inventoryResourceLabels[device.kind];
    counts.set(label, (counts.get(label) ?? 0) + 1);
    resources.set(device.node, counts);
  }
  const connections = new Map<string, string[]>();
  for (const tie of ties) {
    if (tie.first_region !== region.id && tie.second_region !== region.id)
      continue;
    const first = tie.first_region === region.id;
    const node = first ? tie.first_node : tie.second_node;
    const other = first ? tie.secondLabel : tie.firstLabel;
    const details = connections.get(node) ?? [];
    details.push(`${tie.name} · 对端 ${other} · ${tie.source}`);
    connections.set(node, details);
  }
  return {
    buses: region.nodes.map((node) => ({
      id: node.id,
      label: inventoryNodeLabel(node),
      detail: [
        node.voltage_kv == null ? '电压待核' : `${node.voltage_kv} kV`,
        node.external && '区外端点',
        ...Array.from(
          resources.get(node.id) ?? [],
          ([kind, count]) => `${kind} × ${count}`,
        ),
        ...(connections.get(node.id) ?? []),
      ]
        .filter(Boolean)
        .join(' · '),
    })),
    branches: region.branches.map((branch, index) => ({
      id: inventoryBranchId(index),
      label: `${branch.name} · ${nodes.get(branch.start)} — ${nodes.get(branch.end)}`,
      from: branch.start,
      to: branch.end,
      transformer: /主变|变压器/.test(branch.name),
      detail: [
        branch.name,
        branch.rating_mva != null && `${branch.rating_mva} MVA`,
        branch.source,
      ]
        .filter(Boolean)
        .join(' · '),
    })),
  };
}

export function inventoryClusterTopology(
  catalog: NetworkInventory,
  ties: ReturnType<typeof inventoryTies>,
): DiagramTopology {
  return {
    buses: catalog.regions.map((region) => ({
      id: region.id,
      label: region.title,
      detail: `${region.nodes.length} 个节点 · ${region.branches.length} 条支路`,
    })),
    branches: ties.map((tie, index) => ({
      id: `inventory-tie-${index}`,
      label: tie.name,
      from: tie.first_region,
      to: tie.second_region,
      detail: `${tie.name} · ${tie.firstLabel} — ${tie.secondLabel} · ${tie.source}`,
    })),
  };
}

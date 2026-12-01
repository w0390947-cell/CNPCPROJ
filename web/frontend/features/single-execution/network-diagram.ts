import type { RadialEnvelope } from '../../shared/api/generated/single-execution';
import type { TopologyEdge } from '../../shared/api/generated/topology';
import { radialTopologyLayout } from '../../shared/lib/radial-topology';
import { singleLineModel } from '../../shared/ui/single-line-model';

export function executionDiagram(
  network: RadialEnvelope,
  referenceBranches?: readonly Pick<TopologyEdge, 'id' | 'branch_kind'>[],
) {
  return singleLineModel(
    {
      pcc: network.buses[network.slack],
      buses: network.buses.map((id) => ({ id })),
      branches: network.branches.map(({ parent, child }, index) => ({
        id: referenceBranches?.[index]?.id ?? String(index),
        from: network.buses[parent],
        to: network.buses[child],
        transformer: referenceBranches?.[index]?.branch_kind === 'transformer',
      })),
    },
    radialTopologyLayout(network),
  );
}

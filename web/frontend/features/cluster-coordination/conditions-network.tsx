import type { SimulationResult } from '@/shared/api/simulation-client';
import { SingleMicrogridTopology } from '@/features/network-topology';
import { recordedMemberTopology } from './recorded-members';

export function ClusterConditionsNetwork({
  result,
  member,
  emptyLabel,
}: {
  result: SimulationResult | null;
  member?: string;
  emptyLabel: string;
}) {
  const topology =
    result && member ? recordedMemberTopology(result, member) : undefined;
  return topology?.topology_nodes.length ? (
    <SingleMicrogridTopology key={member} result={topology} />
  ) : (
    <p>{result ? '本次结果未记录所选成员的接线。' : emptyLabel}</p>
  );
}

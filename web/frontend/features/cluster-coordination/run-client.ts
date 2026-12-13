import type { ClusterLiveEvent } from '@/shared/api/generated/cluster-live';
import liveSchema from '@/shared/api/generated/cluster-live.schema.json';
import { validate, type Schema } from '@/shared/api/schema';
import { getSimulationLive } from '@/shared/api/simulation-client';

export async function getClusterLive(
  id: string,
  cursor: number,
  stream: string | null,
) {
  const batch = await getSimulationLive<ClusterLiveEvent>(id, cursor, stream);
  batch.events.forEach((event) => validate(event, liveSchema as Schema));
  return batch;
}

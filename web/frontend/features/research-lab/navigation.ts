import type { Draft } from './client';

export type ResearchScenario = 'single_microgrid' | 'cluster_coordination';

export function caseScenario(draft: Draft): ResearchScenario | undefined {
  if (draft.regions.length === 1) return 'single_microgrid';
  if (draft.version === 'research-cluster-v1' || draft.regions.length === 3)
    return 'cluster_coordination';
}

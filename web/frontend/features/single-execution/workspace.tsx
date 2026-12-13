'use client';

import { useMemo } from 'react';
import type { JobStatus, SimulationResult } from '@/shared/api/simulation-client';
import {
  completedExecution,
  LiveExecution,
  useLiveExecution,
  type SingleRunState,
  type SingleRunSections,
} from './live';

type CompletedRun = {
  simulationId: string;
  result: SimulationResult;
};

type RunProps = {
  status: JobStatus | null;
  runState: SingleRunState;
};

type StandardRunProps = RunProps & {
  completed?: CompletedRun;
  sections: SingleRunSections;
};

export function SingleRunEvidence({
  status,
  completed,
  runState,
  sections,
}: StandardRunProps) {
  const result = completed?.result ?? null;
  const id = status?.simulation_id ?? completed?.simulationId;
  const final = useMemo(
    () => (id && result ? completedExecution(id, result) : null),
    [id, result],
  );
  const stop =
    result != null ||
    (runState === 'error' &&
      (status?.state === 'queued' || status?.state === 'running'));
  const live = useLiveExecution(status, stop);
  const view = final ?? live;
  return (
    <LiveExecution
      key={id}
      data={view}
      status={status}
      result={result}
      runState={runState}
      sections={sections}
    />
  );
}

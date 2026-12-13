import { useEffect, useMemo, useState } from 'react';
import type { JobStatus, SimulationResult } from '@/shared/api/simulation-client';
import { codedRegionText } from '@/shared/lib/coded-region-display';
import {
  researchApi,
  verifyEvidence,
  type Evidence,
  type RunInput,
} from './client';
import type { ResearchScenario } from './navigation';

export function useRunEvidence(
  id: string | undefined,
  scenario: ResearchScenario | undefined,
  job: JobStatus | null,
  result?: SimulationResult,
) {
  const [attempt, setAttempt] = useState(0);
  const key = id && scenario ? `${scenario}:${id}:${attempt}` : undefined;
  const [loaded, setLoaded] = useState<{
    key: string;
    input?: RunInput;
    error?: string;
  }>();
  const [saved, setSaved] = useState<{
    key: string;
    status?: JobStatus;
    error?: string;
  }>();
  const currentJob = job?.simulation_id === id ? job : null;

  useEffect(() => {
    if (!id || !key) return;
    let active = true;
    researchApi.input(id).then(
      (input) => {
        if (active) setLoaded({ key, input });
      },
      (error: unknown) => {
        if (active) setLoaded({ key, error: String(error) });
      },
    );
    return () => {
      active = false;
    };
  }, [id, key]);

  const needsStatus = !currentJob;
  useEffect(() => {
    if (!id || !key || !needsStatus) return;
    let active = true;
    researchApi.status(id).then(
      (status) => {
        if (active) setSaved({ key, status });
      },
      (error: unknown) => {
        if (active) setSaved({ key, error: String(error) });
      },
    );
    return () => {
      active = false;
    };
  }, [id, key, needsStatus]);

  const input = loaded?.key === key ? loaded?.input : undefined;
  const status = currentJob ?? (saved?.key === key ? saved?.status : undefined);
  const readError =
    (loaded?.key === key ? loaded?.error : undefined) ??
    (needsStatus && saved?.key === key ? saved?.error : undefined);
  const verified = useMemo<{ evidence?: Evidence; error?: string }>(() => {
    if (readError) return { error: readError };
    if (!input || !status) return {};
    try {
      if (
        status.simulation_id !== id ||
        input.request.scenario_type !== scenario
      )
        throw Error('冻结输入或任务状态与当前运行不一致');
      return { evidence: verifyEvidence(input, status, result) };
    } catch (cause) {
      return { error: String(cause) };
    }
  }, [id, input, readError, result, scenario, status]);
  return {
    evidence: verified.evidence,
    error: verified.error ? codedRegionText(verified.error) : undefined,
    retry: () => setAttempt((n) => n + 1),
  };
}

export function RunEvidenceNotice({
  error,
  retry,
}: Pick<ReturnType<typeof useRunEvidence>, 'error' | 'retry'>) {
  return error ? (
    <p role="alert">
      {error}{' '}
      <button type="button" onClick={retry}>
        重新读取
      </button>
    </p>
  ) : (
    <output>正在读取本次运行的冻结输入…</output>
  );
}

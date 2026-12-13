import { API_BASE } from './origin.ts';
import {
  httpOperations,
  type HttpOperation,
} from './generated/http-operations.ts';
import type { JobStatus, RunHistoryEntry } from './generated/job-status';
import type { ScenarioEvent } from './generated/study-events';
import type { LiveBatch, LiveEvent } from './simulation-live';
import { readJobStatus, readJobStatuses } from './job-status.ts';
import {
  readSimulationResult,
  type SimulationResult,
} from './simulation-result.ts';

export type { JobState, JobStatus } from './generated/job-status';
export type { ScenarioEvent } from './generated/study-events';
export type { TimeSeriesPoint as SimulationPoint } from './generated/timeseries';
export type {
  RecordedSolverSummary,
  SimulationResult,
} from './simulation-result';
export type ScenarioType = 'single_microgrid' | 'cluster_coordination';
export type SimulationConfiguration = {
  region: 'SC' | 'YA_B' | 'YA_C';
  steps: number;
  storageEnabled: boolean;
};
export class SimulationCancelledError extends Error {
  constructor() {
    super('仿真已取消');
    this.name = 'SimulationCancelledError';
  }
}
export type HealthResponse = {
  status: string;
  service: string;
  schema_version: string;
  solvers: string[];
  packages: Record<string, string>;
};
function websocketUrl(simulationId: string): string {
  const url = new URL(`${API_BASE}/api/simulations/${simulationId}/stream`);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  return url.toString();
}
async function apiRequest<T>(
  operation: HttpOperation,
  init?: RequestInit,
  query = '',
): Promise<T> {
  const response = await fetch(`${API_BASE}${operation.path}${query}`, {
    ...init,
    method: operation.method,
    signal: init?.signal ?? AbortSignal.timeout(15_000),
  });
  if (!response.ok) {
    const raw = await response.text();
    let detail = raw || response.statusText;
    try {
      const body = JSON.parse(raw) as {
        detail?: unknown;
      };
      if (body.detail != null)
        detail =
          typeof body.detail === 'string'
            ? body.detail
            : JSON.stringify(body.detail);
    } catch {
      /* 非JSON错误也保留正文；响应流只读取一次。 */
    }
    throw new Error(`仿真服务返回 ${response.status}: ${detail}`);
  }
  return response.json() as Promise<T>;
}
export function getHealth(): Promise<HealthResponse> {
  return apiRequest<HealthResponse>(httpOperations.health());
}
/** Backend-managed quality for optimization views; research scenarios stay manual. */
/** Only cluster tasks override the configured time grid. */
export function effectiveSimulationSteps(
  scenarioType: ScenarioType,
  configuredSteps: number,
): number {
  return scenarioType === 'cluster_coordination' ? 96 : configuredSteps;
}
function simulationPayload(
  scenarioType: ScenarioType,
  configuration: SimulationConfiguration,
  events: ScenarioEvent[],
) {
  const steps = effectiveSimulationSteps(scenarioType, configuration.steps);
  return {
    name: `${configuration.region} ${steps}点${scenarioType}网页仿真`,
    scenario_type: scenarioType,
    region: configuration.region,
    steps,
    storage_enabled: configuration.storageEnabled,
    events,
    solver: {
      formulation: 'misocp',
      quality_policy: 'quality-first-v1',
    },
  };
}
export function createSimulation(
  scenarioType: ScenarioType = 'single_microgrid',
  configuration: SimulationConfiguration,
  events: ScenarioEvent[] = [],
): Promise<JobStatus> {
  return apiRequest<unknown>(httpOperations.create_simulation(), {
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(
      simulationPayload(scenarioType, configuration, events),
    ),
  }).then(readJobStatus);
}
export function getRecentSingleResults(): Promise<JobStatus[]> {
  return apiRequest<unknown>(httpOperations.recent_single_results()).then(
    readJobStatuses,
  );
}
export function getRunHistory(
  scenario: 'single_microgrid' | 'cluster_coordination',
) {
  return apiRequest<RunHistoryEntry[]>(
    httpOperations.run_history(),
    undefined,
    '?scenario=' + scenario,
  );
}
export function getSimulation(simulationId: string): Promise<JobStatus> {
  return apiRequest<unknown>(httpOperations.get_simulation(simulationId)).then(
    readJobStatus,
  );
}
export function cancelSimulation(simulationId: string): Promise<JobStatus> {
  return apiRequest<unknown>(
    httpOperations.cancel_simulation(simulationId),
  ).then(readJobStatus);
}
export type ResearchResultSelection = { caseId: string; revision: string };

export function getSimulationResult(
  simulationId: string,
  signal?: AbortSignal,
  selection?: ResearchResultSelection,
): Promise<SimulationResult> {
  // Complete execution receipts can be much larger than status or live batches.
  const deadline = AbortSignal.timeout(90_000);
  const query = selection
    ? '?' +
      new URLSearchParams({
        case_id: selection.caseId,
        case_revision: selection.revision,
      })
    : '';
  return apiRequest<unknown>(
    httpOperations.get_simulation_result(simulationId),
    { signal: signal ? AbortSignal.any([signal, deadline]) : deadline },
    query,
  ).then(readSimulationResult);
}

export async function getSimulationLive<Event = LiveEvent>(
  id: string,
  after = 0,
  stream: string | null = null,
): Promise<LiveBatch<Event>> {
  const query = new URLSearchParams({ after: String(after) });
  if (stream) query.set('stream', stream);
  return apiRequest(httpOperations.simulation_live(id), undefined, `?${query}`);
}

export function getAlgorithmTrace(
  id: string,
  after: number,
  stream: string | null,
  signal: AbortSignal,
): Promise<
  import('@/shared/api/generated/algorithm-trace').AlgorithmTraceBatch
> {
  const query = new URLSearchParams({ after: String(after) });
  if (stream) query.set('stream', stream);
  return apiRequest(
    httpOperations.simulation_algorithm_trace(id),
    {
      signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
    },
    `?${query}`,
  );
}

export async function waitForSimulationStatus(
  initial: JobStatus,
  onStatus: (status: JobStatus) => void,
  pollingIntervalMs = 350,
  signal?: AbortSignal,
): Promise<JobStatus> {
  let status = initial;
  onStatus(status);
  signal?.throwIfAborted();
  try {
    if (!['queued', 'running'].includes(status.state))
      throw new Error('Already terminal');
    status = await new Promise<JobStatus>((resolve, reject) => {
      const socket = new WebSocket(websocketUrl(initial.simulation_id));
      let settled = false;
      let watchdog: ReturnType<typeof setTimeout>;
      const cleanup = () => {
        clearTimeout(watchdog);
        signal?.removeEventListener('abort', abort);
        socket.close();
      };
      const fail = (reason = 'WebSocket status stream unavailable') => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(new Error(reason));
      };
      const abort = () => fail('Subscription aborted');
      const armWatchdog = () => {
        clearTimeout(watchdog);
        watchdog = setTimeout(() => fail('Status stream timed out'), 10000);
      };
      signal?.addEventListener('abort', abort, { once: true });
      armWatchdog();
      socket.onmessage = (event) => {
        if (settled) return;
        let update: JobStatus;
        try {
          update = readJobStatus(JSON.parse(String(event.data)));
        } catch {
          fail('Invalid status message');
          return;
        }
        if (update.simulation_id !== initial.simulation_id) {
          fail('Mismatched status message');
          return;
        }
        status = update;
        armWatchdog();
        onStatus(update);
        if (!['queued', 'running'].includes(update.state)) {
          settled = true;
          resolve(update);
          cleanup();
        }
      };
      socket.onerror = () => fail();
      socket.onclose = () => {
        if (!settled) fail();
      };
    });
  } catch {
    signal?.throwIfAborted();
    while (status.state === 'queued' || status.state === 'running') {
      await new Promise((resolve) =>
        globalThis.setTimeout(resolve, pollingIntervalMs),
      );
      signal?.throwIfAborted();
      status = await getSimulation(initial.simulation_id);
      signal?.throwIfAborted();
      if (status.simulation_id !== initial.simulation_id)
        throw new Error('读取的任务状态与本次仿真不一致。');
      onStatus(status);
    }
  }
  signal?.throwIfAborted();
  if (status.state === 'succeeded') {
    return status;
  }
  if (status.state === 'cancelled') {
    throw new SimulationCancelledError();
  }
  throw new Error(
    status.error_message ?? `仿真任务以 ${status.state} 状态结束`,
  );
}

export async function waitForSimulation(
  initial: JobStatus,
  onStatus: (status: JobStatus) => void,
  pollingIntervalMs = 350,
  signal?: AbortSignal,
): Promise<SimulationResult> {
  const status = await waitForSimulationStatus(
    initial,
    onStatus,
    pollingIntervalMs,
    signal,
  );
  return getSimulationResult(status.simulation_id, signal);
}

import type { ResearchSimulationRequest, SimulationRequestRecord, SolverOptions } from '../shared/api/generated/research-case';
import type { ClusterObjectiveReport, ExecutionBill, ReferenceEconomics } from '../shared/api/generated/economics';
import type { Patent2Evidence } from '../shared/api/generated/patent2';
import type { ComputationQualityReport } from '../shared/api/generated/computation-quality';
import type { JobStatus, RunHistoryEntry } from '../shared/api/generated/job-status';
export type { JobState, JobStatus } from '../shared/api/generated/job-status';
import type { ClusterExecution } from '../shared/api/generated/cluster-execution';
import type { ClusterRunInputs } from '../shared/api/generated/cluster-live';
import type { SingleExecution } from '../shared/api/generated/single-execution';
import type { StorageEnergyEventResult } from '../shared/api/generated/storage-energy-events';
import type { TopologyEdge, TopologyNode } from '../shared/api/generated/topology';
import type { LiveBatch, LiveEvent } from '../shared/api/simulation-live';
import type {
  ClusterValidation,
  CoordinationSnapshot,
} from '../shared/api/generated/cluster';
import type {
  ADMMHistoryPoint,
  ClusterTimeSeriesPoint,
} from '../shared/api/generated/coordination';
import type {
  CommunicationEventExecution,
  ScenarioEvent,
  ScenarioEventRecord,
} from '../shared/api/generated/study-events';
export type { ScenarioEvent } from '../shared/api/generated/study-events';
export type { TimeSeriesPoint as SimulationPoint } from '../shared/api/generated/timeseries';
import type { TimeSeriesPoint as SimulationPoint } from '../shared/api/generated/timeseries';
export type SimulationResult<Region extends string = string> = {
  cluster_objectives?: ClusterObjectiveReport | null;
  execution_bill?: ExecutionBill | null;
  execution_network?: import('../shared/api/generated/execution-network').ExecutionNetworkAssessment | null;
  daily_power_factor?: import('../shared/api/generated/daily-power-factor').DailyPowerFactorAssessment | null;
  local_operation?: import('../shared/api/generated/local-operation').OperatingEvidence | null;
  storage_energy_event_results?: StorageEnergyEventResult[] | null;
  patent2_evidence?: Patent2Evidence | null;
  cluster_inputs?: ClusterRunInputs | null;
  computation_quality?: ComputationQualityReport | null;
  solver?: {
    optimized?: RecordedSolverSummary;
  };
  economic_accounting_version?: string | null;
  reference_economics?: ReferenceEconomics | null;
  cluster_validation?: ClusterValidation | null;
  coordination_snapshot?: CoordinationSnapshot | null;
  cluster_execution?: ClusterExecution | null;
  single_execution?: SingleExecution | null;
  metadata: {
    dataset_sha256?: string | null;
    profile_kind?: string | null;
    schema_version: string;
    scenario_type: RecordedScenarioType;
    region: string;
    steps: number;
    formulation: string;
    generated_at: string;
    data_notice: string;
    dt_hours: number;
  };
  request: {
    sample_step_seconds?: ResearchSimulationRequest['sample_step_seconds'];
    name?: string;
    region: Region;
    steps: number;
    storage_enabled: boolean;
    solver: Required<Pick<SolverOptions, 'time_limit_seconds'>> &
      Pick<SolverOptions, 'quality_policy' | 'single_solve_seconds'>;
    admm_max_iterations: number;
    communication_loss_probability?: number | null;
    communication_max_delay_iterations?: number | null;
    communication_outage_region?: SimulationConfiguration['region'] | null;
    communication_outage_start_iteration?: number | null;
    communication_outage_end_iteration?: number | null;
    events: ScenarioEventRecord[];
  } & Pick<SimulationRequestRecord, 'disturbance' | 'single_boundary'>;
  executive_summary: {
    overall_passed: boolean;
    assessment_status?: 'not_applicable' | null;
    headline: string;
    optimized_economic_cost_cny: number | null;
    reference_plan_cost_cny?: number | null;
    optimized_peak_import_mw: number | null;
    total_active_loss_mwh: number | null;
  };
  topology_nodes: TopologyNode[];
  topology_edges: TopologyEdge[];
  validation_items: Array<{
    code: string;
    label: string;
    passed: boolean;
    explanation: string;
    actual?: number | string | boolean | null;
    unit?: string | null;
    limit?: number | string | boolean | null;
    scope?: string;
    validation_basis?:
      | 'centralized_reference'
      | 'admm_reference'
      | 'day_ahead'
      | 'intraday'
      | 'minute'
      | null;
    assessment_status?:
      | 'passed'
      | 'violated'
      | 'unknown'
      | 'not_computed'
      | 'not_applicable'
      | null;
  }>;
  timeseries: SimulationPoint[];
  cluster_timeseries: ClusterTimeSeriesPoint[];
  admm_history: ADMMHistoryPoint[];
  communication: {
    event_executions?: CommunicationEventExecution[];
    sent: number;
    delivered: number;
    dropped: number;
    delayed: number;
    outage_dropped: number;
    stale_uses: number;
    fallback_uses: number;
    loss_probability: number;
    loss_start_iteration: number | null;
    loss_end_iteration: number | null;
    outage_region: string | null;
    outage_start_iteration: number | null;
    outage_end_iteration: number | null;
  } | null;
};
export type RecordedSolverSummary = {
  status?: string | number | null;
  relative_gap?: number | null;
  model_lower_bound_cny?: number | null;
};
export type ScenarioType = 'single_microgrid' | 'cluster_coordination';
type RecordedScenarioType = ScenarioType | 'communication_fault';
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
const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://127.0.0.1:8000';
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
async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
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
  return apiRequest<HealthResponse>('/api/health');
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
  return apiRequest<JobStatus>('/api/simulations', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(
      simulationPayload(scenarioType, configuration, events),
    ),
  });
}
export function getRecentSingleResults(): Promise<JobStatus[]> {
  return apiRequest<JobStatus[]>('/api/simulations/recent-single');
}
export function getRunHistory(scenario: 'single_microgrid' | 'cluster_coordination') {
  return apiRequest<RunHistoryEntry[]>('/api/simulations/history?scenario=' + scenario);
}
export function getSimulation(simulationId: string): Promise<JobStatus> {
  return apiRequest<JobStatus>(`/api/simulations/${simulationId}`);
}
export function cancelSimulation(simulationId: string): Promise<JobStatus> {
  return apiRequest<JobStatus>(`/api/simulations/${simulationId}/cancel`, {
    method: 'POST',
  });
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
    ? '?' + new URLSearchParams({ case_id: selection.caseId, case_revision: selection.revision })
    : '';
  return apiRequest<SimulationResult>(
    `/api/simulations/${encodeURIComponent(simulationId)}/result${query}`,
    { signal: signal ? AbortSignal.any([signal, deadline]) : deadline },
  );
}

export async function getSimulationLive<Event = LiveEvent>(
  id: string,
  after = 0,
  stream: string | null = null,
): Promise<LiveBatch<Event>> {
  const query = new URLSearchParams({ after: String(after) });
  if (stream) query.set('stream', stream);
  return apiRequest(`/api/simulations/${id}/live?${query}`);
}

export function getAlgorithmTrace(
  id: string,
  after: number,
  stream: string | null,
  signal: AbortSignal,
): Promise<import('@/shared/api/generated/algorithm-trace').AlgorithmTraceBatch> {
  const query = new URLSearchParams({ after: String(after) });
  if (stream) query.set('stream', stream);
  return apiRequest(`/api/simulations/${encodeURIComponent(id)}/algorithm-trace?${query}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
  });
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
        let update: JobStatus;
        try {
          update = JSON.parse(String(event.data)) as JobStatus;
        } catch {
          fail('Invalid status message');
          return;
        }
        if (
          update.simulation_id !== initial.simulation_id ||
          ![
            'queued',
            'running',
            'succeeded',
            'failed',
            'cancelled',
            'interrupted',
          ].includes(update.state)
        ) {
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
    initial, onStatus, pollingIntervalMs, signal,
  );
  return getSimulationResult(status.simulation_id, signal);
}

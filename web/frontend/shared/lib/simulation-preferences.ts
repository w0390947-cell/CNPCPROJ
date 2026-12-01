import {
  defaultSingleSolveSeconds,
  maxSolveBudgetSeconds,
  type DisturbanceSettings,
  type ResearchSimulationRequest,
} from '../api/generated/research-case';

export type SamplingStep = NonNullable<
  ResearchSimulationRequest['sample_step_seconds']
>;
export const samplingSteps = [
  1, 5, 10,
] as const satisfies readonly SamplingStep[];

export type ModelPreferences = Required<DisturbanceSettings> & {
  sample_step_seconds: SamplingStep;
  time_limit_seconds: number;
  single_solve_seconds: [number, number, number];
  admm_max_iterations: number;
  regional_plan_workers: number;
};

export const defaults: ModelPreferences = {
  sample_step_seconds: 1,
  time_limit_seconds: 15,
  single_solve_seconds: [...defaultSingleSolveSeconds],
  admm_max_iterations: 220,
  regional_plan_workers: 3,
  seed: 20261110,
  correlation_seconds: 30,
  load_fraction: 0.002,
  renewable_fraction: 0.01,
};
const storageKey = 'simulation.modelPreferences.v1';
const legacyKey = 'simulation.sampleStepSeconds';

function inRange(
  value: unknown,
  min: number,
  max: number,
  integer = false,
): value is number {
  return (
    typeof value === 'number' &&
    Number.isFinite(value) &&
    value >= min &&
    value <= max &&
    (!integer || Number.isSafeInteger(value))
  );
}

function validSingleSolveSeconds(values: unknown): boolean {
  return (
    Array.isArray(values) &&
    values.length === 3 &&
    values.every((seconds) => inRange(seconds, Number.MIN_VALUE, maxSolveBudgetSeconds)) &&
    values[0] < values[1] &&
    values[1] < values[2]
  );
}

function valid(value: unknown): value is ModelPreferences {
  if (!value || typeof value !== 'object') return false;
  const p = value as Record<string, unknown>;
  return (
    samplingSteps.some((step) => step === p.sample_step_seconds) &&
    inRange(p.time_limit_seconds, Number.MIN_VALUE, maxSolveBudgetSeconds) &&
    validSingleSolveSeconds(p.single_solve_seconds) &&
    inRange(p.admm_max_iterations, 4, 1000, true) &&
    inRange(p.regional_plan_workers, 1, 3, true) &&
    inRange(p.seed, 0, Number.MAX_SAFE_INTEGER, true) &&
    inRange(p.correlation_seconds, 1, Number.MAX_SAFE_INTEGER, true) &&
    inRange(p.load_fraction, 0, 0.2) &&
    inRange(p.renewable_fraction, 0, 0.5)
  );
}

// A primitive snapshot stays stable between storage writes, including across tabs.
export function preferencesSnapshot(): string {
  try {
    const saved = window.localStorage.getItem(storageKey);
    if (saved !== null) return saved;
    const previous = window.localStorage.getItem(legacyKey);
    const step =
      samplingSteps.find((s) => String(s) === previous) ??
      defaults.sample_step_seconds;
    return JSON.stringify({ ...defaults, sample_step_seconds: step });
  } catch {
    return '';
  }
}

export function readPreferences(
  snapshot = preferencesSnapshot(),
): ModelPreferences {
  try {
    const stored: unknown = JSON.parse(snapshot);
    if (stored && typeof stored === 'object') {
      const preferences = { single_solve_seconds: [...defaultSingleSolveSeconds], ...stored };
      if (valid(preferences)) return preferences;
    }
  } catch {
    /* A missing or damaged local value uses the research defaults. */
  }
  return defaults;
}

export function subscribeToPreferences(listener: () => void) {
  window.addEventListener('storage', listener);
  window.addEventListener(storageKey, listener);
  return () => {
    window.removeEventListener('storage', listener);
    window.removeEventListener(storageKey, listener);
  };
}

export function savePreferences(p: ModelPreferences) {
  if (!validSingleSolveSeconds(p.single_solve_seconds))
    throw new RangeError(`单微网三档预算须严格递增，每档大于 0 且不超过 ${maxSolveBudgetSeconds} 秒。`);
  if (!valid(p)) throw new RangeError('请检查模型配置的数值范围和整数项。');
  window.localStorage.setItem(storageKey, JSON.stringify(p));
  window.dispatchEvent(new Event(storageKey));
}

export function disturbanceSettings(
  p: ModelPreferences,
): Required<DisturbanceSettings> {
  const { seed, correlation_seconds, load_fraction, renewable_fraction } = p;
  return { seed, correlation_seconds, load_fraction, renewable_fraction };
}

export function describeModelSettings(
  request: Pick<
    ResearchSimulationRequest,
    | 'sample_step_seconds'
    | 'solver'
    | 'scenario_type'
    | 'admm_max_iterations'
    | 'regional_plan_workers'
    | 'disturbance'
  >,
): string {
  const d = { ...disturbanceSettings(defaults), ...request.disturbance };
  const parts = [
    `分钟内仿真步长 ${request.sample_step_seconds ?? 1} 秒`,
    request.solver?.quality_policy === 'quality-first-v1'
      ? `质量优先 · 优化分级预算 ${(request.solver.single_solve_seconds ?? defaultSingleSolveSeconds).join(' / ')} 秒`
      : `求解器单次预算 ${request.solver?.time_limit_seconds ?? defaults.time_limit_seconds} 秒`,
  ];
  if (request.scenario_type === 'cluster_coordination') {
    parts.push(
      `最大协调轮次 ${request.admm_max_iterations ?? defaults.admm_max_iterations}`,
      `区域规划并行数 ${request.regional_plan_workers ?? defaults.regional_plan_workers}`,
    );
  }
  parts.push(
    `负荷扰动 ${d.load_fraction * 100}%`,
    `风光扰动 ${d.renewable_fraction * 100}%`,
    `执行扰动种子 ${d.seed}`,
    `扰动相关时间 ${d.correlation_seconds} 秒`,
  );
  return parts.join(' · ');
}

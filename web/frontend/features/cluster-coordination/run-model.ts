import type { SimulationResult } from '@/shared/api/simulation-client';
import type { ClusterExecution } from '@/shared/api/generated/cluster-execution';
import type { ClusterRunInputs } from '@/shared/api/generated/cluster-live';
import type { Patent2Inputs } from '@/shared/api/generated/patent2';
import { storageEnergy, type DeviceModel, type DeviceState } from '../../shared/lib/device-energy.ts';

export type DisplayInputs = Omit<ClusterRunInputs, 'planning_pf_min'> & {
  planning_pf_min?: number;
  source_start_minute?: number;
};

export function archivedInputs(
  example: Patent2Inputs,
  interval = 15,
): DisplayInputs {
  let planningPf: number | undefined;
  try {
    const pf: unknown = JSON.parse(example.input_snapshot_json).assumptions?.pf_min;
    if (typeof pf === 'number' && Number.isFinite(pf)) planningPf = pf;
  } catch {
    // The typed top-level display fields are still usable without this detail.
  }
  return {
    duration_minutes: example.duration_minutes ?? 60,
    interval_minutes: interval,
    source_start_minute: example.source_start_minute ?? 0,
    regions: example.regions,
    price_cny_per_mwh: example.price_cny_per_mwh,
    cluster_limit_mw: example.cluster_limit_mw,
    planning_pf_min: planningPf,
  };
}

/** Partial committed evidence has no overall assessment or replay verdict. */
export type ExecutionView = Pick<
  ClusterExecution,
  | 'algorithm_version'
  | 'policy'
  | 'safety'
  | 'rolling_updates'
  | 'reserve_recovery_history'
  | 'reserve_observations'
> & {
  measurements: {
    region: string;
    time_minutes?: number[];
    p_mw?: number[];
    q_mvar?: number[];
    p_target_mw?: (number | null)[];
    q_target_mvar?: (number | null)[];
  }[];
};
export function executionView(e: ClusterExecution): ExecutionView {
  return {
    ...e,
    measurements: (
      e.stages.find((s) => s.stage === 'minute')?.regions ?? []
    ).map((r) => ({
      ...r,
      time_minutes: e.algorithm_version === 'fleet-joint-interval-v1'
        ? r.time_minutes?.map((end) => end - 1)
        : r.time_minutes,
      p_target_mw: r.p_target_samples_mw?.length
        ? r.p_target_samples_mw
        : r.p_target_mw,
      q_target_mvar: r.q_target_samples_mvar?.length
        ? r.q_target_samples_mvar
        : r.q_target_mvar,
    })),
  };
}

/** Coverage counts describe the archive; its assessment comes from the simulation. */
export function metrics(result: Pick<SimulationResult, 'cluster_execution' | 'patent2_evidence'>) {
  const execution = result.cluster_execution;
  const steps = execution?.safety?.steps;
  return {
    completed: steps?.length,
    economic: steps?.filter(step => step.source === 'economic').length,
    backup: steps?.filter(step => step.source === 'backup').length,
    adopted: execution?.rolling_updates?.filter(window => window.adopted).length,
    replayed: result.patent2_evidence?.replayed_minutes,
    status: execution?.status,
  };
}

export const sourceLabels = {
  economic: '经济动作',
  backup: '认证后备',
  terminal: '终端控制',
  reserve: '备用调用',
  scheduled_command: '编排设备指令',
};
export const statusLabels: Record<string, string> = {
  passed: '通过',
  violated: '未通过',
  unknown: '未获完整证明',
  not_computed: '未计算',
  certified: '通过',
  recovered: '已恢复',
  recovering: '恢复中',
  pending: '尚未到期',
  met: '按期完成',
  missed: '已逾期',
};
export const number = (v: number | null | undefined, digits = 4) =>
  v == null || !Number.isFinite(v) ? '—' : v.toFixed(digits);
export function reason(text?: string) {
  if (!text) return '未记录额外原因';
  return text
    .replaceAll(
      'joint continuous power factor unproven',
      '联合连续功率因数未获证明',
    )
    .replaceAll('joint power factor', '联合功率因数调用条件未获证明')
    .replaceAll('joint import capacity', '联合受电容量调用条件未获证明')
    .replaceAll('response command/power', '响应指令或功率边界')
    .replaceAll('one-minute ramp', '一分钟爬坡约束')
    .replaceAll('continuous AC box', '连续交流网络包络')
    .replaceAll('power factor envelope', '功率因数包络')
    .replaceAll(
      'full response/support energy',
      '完整响应及持续支撑的电量条件未获证明',
    )
    .replaceAll('standby energy not restored', '待命电量尚未恢复')
    .replaceAll('missing regional PCC enclosure', '缺少区域 PCC 调用包络')
    .replaceAll('voltage envelope', '电压包络');
}
/** History contains repeated observations of a task, not new tasks each minute. */
export function recoveryTasks(
  e: Pick<ClusterExecution, 'reserve_recovery_history'>,
) {
  const tasks = new Map<
    string,
    NonNullable<ClusterExecution['reserve_recovery_history']>[number]
  >();
  for (const task of e.reserve_recovery_history ?? []) {
    const key = `${task.region}:${task.direction}:${task.first_minute}:${task.deadline_minute}`;
    const previous = tasks.get(key);
    if (!previous || task.last_observed_minute >= previous.last_observed_minute)
      tasks.set(key, task);
  }
  return [...tasks.values()];
}
export function states(
  execution: Pick<ClusterExecution, 'safety'>,
  minute: number,
) {
  const safety = execution.safety;
  if (!safety) return [];
  if (minute === 0) return safety.domain.regions.map((r) => r.initial);
  const step = safety.steps?.[minute - 1];
  return step?.minute === minute - 1
    ? step.after
    : (safety.steps?.find((row) => row.minute + 1 === minute)?.after ?? []);
}

export function recordedDeviceEnergy(
  state: DeviceState | undefined,
  model: DeviceModel,
  id: string,
) {
  if (state && 'energy_mwh' in state) {
    const storages = model.resources.filter(({ kind }) => kind === 'storage');
    if (storages.length !== 1 || storages[0].resource_id !== id) return undefined;
  }
  return storageEnergy(state, id);
}
/** Preparation may observe minute zero twice; show its latest recorded certificate. */
export function reserveNodes(
  e: Pick<ClusterExecution, 'reserve_observations'>,
) {
  const nodes = new Map<
    number,
    NonNullable<ClusterExecution['reserve_observations']>[number]
  >();
  for (const certificate of e.reserve_observations ?? [])
    nodes.set(certificate.start_minute, certificate);
  return [...nodes.values()].sort((a, b) => a.start_minute - b.start_minute);
}
export function keyMinutes(
  e: Pick<
    ClusterExecution,
    'safety' | 'rolling_updates' | 'reserve_recovery_history'
  >,
) {
  const max = e.safety?.steps?.length ?? 0;
  return [
    ...new Set([
      0,
      max,
      ...(e.rolling_updates ?? []).map((w) => w.start_minute),
      ...(e.reserve_recovery_history ?? []).flatMap((t) => [
        t.first_minute,
        t.deadline_minute,
        t.completed_minute ?? -1,
      ]),
    ]),
  ]
    .filter((m) => m >= 0 && m <= max)
    .sort((a, b) => a - b);
}

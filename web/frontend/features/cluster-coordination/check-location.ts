import type { SimulationResult } from '@/shared/api/simulation-client';
import { validationStatus } from '../../shared/lib/execution-display-text';
import type { DescribeRunCheck } from '../../shared/ui/run-verdict';
import { trackingAnchor } from './presentation';
import { recordedDeviceEnergy } from './run-model';

export type ClusterCheck = SimulationResult['validation_items'][number];
export type CheckLocation = {
  view: 'coordination' | 'execution';
  target: string;
  description: string;
  member?: string;
  storageId?: string;
  start?: number;
  round?: number;
  replayMinute?: number;
  selectWindow?: true;
};

function storageEnergyEvent(item: ClusterCheck, result: SimulationResult) {
  const prefix = 'STORAGE_ENERGY_EVENT:';
  if (!item.code.startsWith(prefix)) return;
  const id = item.code.slice(prefix.length);
  return result.storage_energy_event_results?.find(
    (event) => event.event_id === id && event.region === item.scope,
  );
}

export function describeStorageEnergyCheck(
  item: ClusterCheck,
  result: SimulationResult,
): ReturnType<DescribeRunCheck> {
  const event = storageEnergyEvent(item, result);
  if (!event) return;
  return {
    statusLabel: {
      met: '达标',
      missed: '未达标',
      pending: '未记录到期电量',
    }[event.status],
    explanation: `第 ${event.deadline_minute} 分钟末核对 ${event.device_name} 的储能电量。`,
    values: [
      {
        label: '目标 ± 容差',
        value: `${event.target_mwh} ± ${event.tolerance_mwh} MWh`,
      },
      {
        label: '到时电量',
        value: event.actual_mwh == null ? '未记录' : `${event.actual_mwh} MWh`,
      },
    ],
  };
}

export function clusterCheckLocation(
  item: ClusterCheck,
  result: SimulationResult,
): CheckLocation | undefined {
  const event = storageEnergyEvent(item, result);
  if (event) {
    const { device_id, device_name, region, deadline_minute, actual_mwh } =
      event;
    const safety = result.cluster_execution?.safety;
    const index =
      safety?.domain.regions.findIndex((row) => row.region === region) ?? -1;
    const member = safety?.domain.regions[index];
    const step = safety?.steps?.[deadline_minute - 1];
    if (
      actual_mwh != null &&
      member?.devices.resources.some(
        ({ kind, resource_id }) =>
          kind === 'storage' && resource_id === device_id,
      ) &&
      step?.minute === deadline_minute - 1 &&
      recordedDeviceEnergy(step.after[index], member.devices, device_id) != null
    ) {
      return {
        view: 'execution',
        target: 'cluster-storage-response',
        description: `${region} · ${device_name} · 第 ${deadline_minute} 分钟末`,
        member: region,
        storageId: device_id,
        replayMinute: deadline_minute,
      };
    }
    return;
  }
  if (validationStatus(item) !== 'violated') return;
  if (item.code === 'ADMM_CONVERGENCE') {
    const round = result.admm_history.at(-1)?.iteration;
    if (round != null)
      return {
        view: 'coordination',
        round,
        target: 'cluster-iteration-' + round,
        description: `协调终止记录 · 第 ${round} 轮`,
      };
  }
  const execution = result.cluster_execution;
  if (!execution || !item.scope) return;
  const member = item.scope;
  if (item.validation_basis === 'intraday') {
    const window = execution.rolling_updates?.find((row) =>
      row.regional_checks?.[member]?.some(
        (check) =>
          check.status === 'violated' && item.code === 'INTRADAY_' + check.code,
      ),
    );
    if (window)
      return {
        view: 'execution',
        selectWindow: true,
        member,
        start: window.start_minute,
        replayMinute: window.start_minute + 1,
        target: 'cluster-window-' + window.start_minute,
        description: `${member} · 未通过窗口 ${window.start_minute}—${window.end_minute} min`,
      };
  }
  if (item.code !== 'MINUTE_ECONOMIC_TRACKING') return;
  const region = execution.stages
    .find((stage) => stage.stage === 'minute')
    ?.regions?.find((row) => row.region === member);
  let earliest: CheckLocation | undefined;
  for (const axis of ['p', 'q'] as const) {
    const assessment = region?.dynamic_tracking?.[axis];
    if (assessment?.status !== 'violated') continue;
    for (const t of assessment.transitions ?? []) {
      if (t.response_status !== 'violated' && t.steady_status !== 'violated')
        continue;
      if (t.start_minute >= (earliest?.start ?? Infinity)) continue;
      earliest = {
        view: 'execution',
        member,
        start: t.start_minute,
        replayMinute: t.start_minute + 1,
        target: trackingAnchor(member, axis, t.start_minute),
        description: `${member} · ${axis.toUpperCase()} 跟踪时段 ${t.start_minute}—${t.observed_until_minute} min`,
      };
    }
  }
  return earliest;
}

import {
  storageEnergy,
  totalStorageBounds,
} from '../../shared/lib/device-energy.ts';
import type { SimulationResult } from '@/shared/api/simulation-client';
import type { ClusterExecution } from '@/shared/api/generated/cluster-execution';
import type {
  ClusterRegionDomain,
  ClusterRunInputs,
} from '@/shared/api/generated/cluster-live';
import type { LiveInitial } from '@/shared/api/simulation-live';
import type { InputContext } from '@/shared/ui/input-curves';
import type { Draft, RunInput } from './client';
import { recipeForRun } from './run-input-view.ts';
import {
  eventLabel,
  randomChannels,
  type ExecutionEvent,
} from './case-event-model.ts';

type ClusterInputs = Pick<
  ClusterRunInputs,
  | 'start'
  | 'duration_minutes'
  | 'interval_minutes'
  | 'price_cny_per_mwh'
  | 'regions'
  | 'cluster_limit_mw'
> & { planning_pf_min?: number; source_start_minute?: number };
type ClusterExecutionInputs = Pick<ClusterExecution, 'policy' | 'safety'>;

export function caseLoadBuses(
  draft?: Draft,
): ReadonlyMap<string, ReadonlySet<string>> {
  return new Map(
    draft?.regions.map(({ region_id, loads }) => [
      region_id,
      new Set(loads.map(({ bus_id }) => bus_id)),
    ]),
  );
}

const missing = '未记录';
const format = (value: number, maximumFractionDigits = 3) =>
  value.toLocaleString('zh-CN', { maximumFractionDigits });
const measured = (value: number | null | undefined, unit = '') =>
  value == null || !Number.isFinite(value)
    ? missing
    : `${format(value, 6)}${unit ? ` ${unit}` : ''}`;

function range(
  low: number | undefined,
  high: number | undefined,
  unit: string,
) {
  const lower = measured(low);
  const upper = measured(high);
  if (lower === missing)
    return upper === missing ? missing : `上限 ${upper} ${unit}`;
  if (upper === missing) return `下限 ${lower} ${unit}`;
  return `${lower}–${upper} ${unit}`;
}

function inputClock(minute?: number) {
  if (
    minute == null ||
    !Number.isInteger(minute) ||
    minute < 0 ||
    minute >= 1440
  )
    return undefined;
  return [Math.floor(minute / 60), minute % 60]
    .map((part) => String(part).padStart(2, '0'))
    .join(':');
}

function clockMinute(start?: string | null) {
  const time = start?.match(/(?:^|T)(\d{2}):(\d{2})/);
  return time ? Number(time[1]) * 60 + Number(time[2]) : undefined;
}

function referencePrices(
  points: SimulationResult['timeseries'],
  total: number,
  interval: number,
  start: number,
) {
  const prices = new Map(
    points.map((point) => [
      Math.round(point.time_hour * 60) % 1440,
      point.price_cny_per_mwh,
    ]),
  );
  return Array.from({ length: total }, (_, minute) => {
    const periodStart =
      (start + Math.floor(minute / interval) * interval) % 1440;
    return prices.get(periodStart) ?? null;
  });
}

export function runInputContext({
  scenario,
  result,
  frozen,
  initial,
  clusterInputs,
  clusterExecution,
  member,
  memberDomain,
}: {
  scenario: 'single_microgrid' | 'cluster_coordination';
  result: SimulationResult | null;
  frozen?: RunInput;
  initial?: LiveInitial;
  clusterInputs?: ClusterInputs | null;
  clusterExecution?: ClusterExecutionInputs;
  member?: string;
  memberDomain?: ClusterRegionDomain;
}): InputContext {
  const single = scenario === 'single_microgrid';
  const request = frozen?.request ?? result?.request;
  const region = single ? (result?.metadata.region ?? request?.region) : member;
  const savedRegion = recipeForRun(frozen)?.regions.find(
    (entry) => entry.region_id === region,
  );
  const clusterMember = clusterInputs?.regions.find(
    (entry) => entry.name === member,
  );
  const domain = initial?.domain;
  const network = domain?.network ?? initial?.network ?? memberDomain?.network;
  const devices = domain?.devices ?? initial?.devices ?? memberDomain?.devices;
  const buses = network?.buses ?? clusterMember?.buses;
  const branches = network?.branches ?? clusterMember?.branches;
  const startingEnergy =
    storageEnergy(initial?.initial) ??
    storageEnergy(memberDomain?.initial) ??
    clusterMember?.initial_energy_mwh;
  const limits = totalStorageBounds(devices);
  const minimumEnergy = limits?.low ?? clusterMember?.minimum_energy_mwh;
  const maximumEnergy = limits?.high ?? clusterMember?.maximum_energy_mwh;
  const storagePower = devices?.resources?.filter(
    (resource) => resource.kind === 'storage',
  );
  const interval =
    clusterInputs?.interval_minutes ??
    (result ? result.metadata.dt_hours * 60 : savedRegion?.interval_minutes);
  const total =
    initial?.total ??
    clusterInputs?.duration_minutes ??
    (result && interval != null ? result.metadata.steps * interval : 0);
  const points = single ? result?.timeseries : undefined;
  const firstPoint = points?.[0];
  const recordedStart =
    initial?.input_forecast?.start ??
    clusterInputs?.start ??
    inputClock(clusterInputs?.source_start_minute) ??
    savedRegion?.start;
  const referencePeriods =
    clusterInputs && interval && interval > 0
      ? clusterInputs.duration_minutes / interval
      : (result?.metadata.steps ?? savedRegion?.intervals);
  const start =
    clockMinute(recordedStart) ??
    (firstPoint && points?.length === result?.metadata.steps
      ? Math.round(firstPoint.time_hour * 60)
      : undefined);
  let prices: (number | null)[] | undefined;
  const executionPrices = domain?.economic_prices_cny_per_mwh;
  if (executionPrices?.length) {
    prices = executionPrices;
  } else if (
    clusterInputs?.price_cny_per_mwh?.length &&
    clusterInputs.interval_minutes > 0
  ) {
    prices = Array.from(
      { length: total },
      (_, minute) =>
        clusterInputs.price_cny_per_mwh[
          Math.floor(minute / clusterInputs.interval_minutes)
        ] ?? null,
    );
  } else if (
    points?.length &&
    start != null &&
    interval != null &&
    interval > 0
  ) {
    prices = referencePrices(points, total, interval, start);
  }

  const execution = single
    ? result?.single_execution
    : result?.cluster_execution;
  const clusterPolicy =
    clusterExecution?.policy ?? result?.cluster_execution?.policy;
  const clusterDomain =
    clusterExecution?.safety?.domain ??
    result?.cluster_execution?.safety?.domain;
  const reserve =
    clusterDomain?.reserve_policy ?? clusterPolicy?.storage_reserve;
  const storage = execution?.storage_enabled ?? request?.storage_enabled;
  const disturbance = (single ? execution?.policy : clusterPolicy)
    ?.second_inputs;
  const energyTask = domain?.energy_task ?? initial?.energy_task;
  const pBand = domain?.p_band_mw ?? initial?.p_band_mw;
  const qBand = domain?.q_band_mvar ?? initial?.q_band_mvar;
  const loadEvents = request?.events?.filter(
    (event) =>
      event.target === region &&
      event.time_axis === 'clock_minute' &&
      (event.event_type === 'load_surge' || event.event_type === 'load_drop'),
  );
  const executionEvents =
    frozen?.research_version === 3 || frozen?.research_version === 4
      ? (frozen.case.execution_events ?? []).filter(
          (event) =>
            event.target.replace(/[-.:]/g, '_').toUpperCase().slice(0, 32) ===
            region,
        )
      : undefined;
  const energyEvents = result?.storage_energy_event_results?.filter((event) => event.region === region) ??
    (frozen?.research_version === 3 || frozen?.research_version === 4
      ? frozen.case.storage_energy_events?.filter(
          (event) => event.target.replace(/[-.:]/g, '_').toUpperCase().slice(0, 32) === region,
        )
      : undefined);
  const boundary = request?.single_boundary;
  const target =
    frozen?.pcc_target ??
    (boundary ? [boundary.target_p_mw, boundary.target_q_mvar] : undefined);
  function eventStatus(minute: number) {
    if (!region || !loadEvents) return missing;
    if (!loadEvents.length) return '无';
    if (start == null || interval == null || interval <= 0) return missing;
    // Physical events apply to the planning interval whose start is in [start, end).
    const periodStart =
      start + Math.floor(Math.max(0, minute - 1) / interval) * interval;
    const active = loadEvents.filter((event) => {
      const offset = event.end <= 1440 && event.end <= start ? 1440 : 0;
      return event.start + offset <= periodStart && periodStart < event.end + offset;
    });
    if (!active.length) return '无';
    return active
      .map((event) => {
        const label =
          event.event_type === 'load_surge' ? '负荷升高' : '负荷下降';
        return event.magnitude == null
          ? label
          : `${label} ×${format(event.magnitude)}`;
      })
      .join('、');
  }
  function describeExecutionEvent(event: ExecutionEvent) {
    const window = `${event.start_second}–${event.end_second} 秒`;
    if (event.event_type === 'random_disturbance') {
      const amplitudes = randomChannels
        .map(([key, label]) => {
          const fraction = event[key];
          return `${label} ${fraction == null ? '沿用背景' : format(fraction * 100) + '%'}`;
        })
        .join(' / ');
      return `${eventLabel(event.event_type)} · ${window} · ${amplitudes} · 种子 ${event.seed ?? 20261110} · 相关时间 ${event.correlation_seconds ?? 30} 秒`;
    }
    return `${eventLabel(event.event_type)} · ${window} · ${event.device_id ?? '全部同类设备'} ×${format(event.magnitude)}`;
  }
  function executionEventStatus(minute: number) {
    const begin = Math.max(0, minute - 1) * 60;
    const end = minute * 60;
    const active = executionEvents?.filter(
      (event) => event.start_second <= end && begin < event.end_second,
    );
    return active?.map(describeExecutionEvent).join('、') || '无';
  }
  return {
    total,
    prices,
    timing: [
      { label: '输入起点', value: recordedStart ?? missing },
      {
        label: '参考计划时域',
        value:
          referencePeriods && interval && interval > 0
            ? `${format(referencePeriods, 6)} 个时段 · 每时段 ${format(interval, 6)} min`
            : missing,
      },
    ],
    model: [
      {
        label: '接线规模',
        value:
          buses && branches
            ? `${buses.length} 母线 · ${branches.length} 支路`
            : missing,
      },
      { label: '储能初始电量', value: measured(startingEnergy, 'MWh') },
      {
        label: '储能物理范围',
        value: range(minimumEnergy, maximumEnergy, 'MWh'),
      },
      {
        label: '储能放电功率上限',
        value: measured(
          storagePower?.length
            ? storagePower.reduce((total, device) => total + device.p.high, 0)
            : clusterMember?.storage_power_mw,
          'MW',
        ),
      },
      single
        ? {
            label: 'PCC 有功范围',
            value: range(network?.pcc_min_mw, network?.pcc_max_mw, 'MW'),
          }
        : {
            label: '集群联合受电上限',
            value: measured(clusterInputs?.cluster_limit_mw, 'MW'),
          },
      {
        label: '电压允许范围',
        value: range(network?.voltage_min_pu, network?.voltage_max_pu, 'pu'),
      },
      ...(single
        ? []
        : [
            {
              label: '区域规划功率因数下限',
              value: measured(clusterInputs?.planning_pf_min),
            },
          ]),
    ],
    control: (minute) => [
      {
        label: '储能策略',
        value: storage == null ? missing : storage ? '启用' : '停用',
      },
      { label: '所选时段负荷事件', value: eventStatus(minute) },
      ...(energyEvents ? [{
        label: '储能电量事件',
        value: energyEvents.map((event) =>
          `${'device_name' in event ? event.device_name : event.device_id} · 第 ${event.deadline_minute} 分钟末 · ${format(event.target_mwh)} ± ${format(event.tolerance_mwh)} MWh`,
        ).join(' / ') || '无',
      }] : []),
      ...(executionEvents?.length
        ? [
            {
              label: '已编排执行事件',
              value: executionEvents.map(describeExecutionEvent).join('、'),
            },
            {
              label: '所选周期执行事件（编排）',
              value: executionEventStatus(minute),
            },
          ]
        : []),
      {
        label: executionEvents?.length
          ? '背景负荷 / 风光扰动幅度'
          : '负荷 / 风光扰动幅度',
        value: [
          disturbance?.load_fraction ?? request?.disturbance?.load_fraction,
          disturbance?.renewable_fraction ??
            request?.disturbance?.renewable_fraction,
        ]
          .map((fraction) =>
            fraction == null ? missing : `${format(fraction * 100)}%`,
          )
          .join(' / '),
      },
      {
        label: '执行扰动种子',
        value: String(
          disturbance?.seed ?? request?.disturbance?.seed ?? missing,
        ),
      },
      {
        label: '扰动相关时间',
        value: measured(
          disturbance?.correlation_seconds ??
            request?.disturbance?.correlation_seconds,
          '秒',
        ),
      },
      ...(single
        ? [
            {
              label: '外部 PCC 目标',
              value: target
                ? `有功 ${measured(target[0], 'MW')} · 无功 ${measured(target[1], 'Mvar')}`
                : frozen || boundary === null
                  ? '未指定'
                  : missing,
            },
            {
              label: 'P / Q 跟踪误差带',
              value:
                pBand == null && qBand == null
                  ? missing
                  : [
                      pBand == null ? missing : `±${measured(pBand, 'MW')}`,
                      qBand == null ? missing : `±${measured(qBand, 'Mvar')}`,
                    ].join(' / '),
            },
            ...(!energyEvents ? [{
              label: '原期限电量任务',
              value: energyTask
                ? [energyTask, ...(domain?.additional_energy_tasks ?? [])].map((t) =>
                    [t.resource_id, measured(t.deadline_step, 'min'), range(t.energy_mwh.low, t.energy_mwh.high, 'MWh')].filter(Boolean).join(' · '),
                  ).join(' / ')
                : domain || initial?.energy_task === null
                  ? '未设置'
                  : missing,
            }] : []),
          ]
        : [
            {
              label: '集群功率因数目标',
              value: measured(
                clusterDomain?.pf_target ??
                  clusterPolicy?.cluster_power_factor?.target,
              ),
            },
            {
              label: '备用需求参数',
              value:
                reserve?.minimum_error_mw != null &&
                reserve.forecast_error_fraction != null
                  ? `${measured(reserve.minimum_error_mw, 'MW')} 下限 · ${format(100 * reserve.forecast_error_fraction, 6)}% 预测误差`
                  : missing,
            },
          ]),
    ],
  };
}

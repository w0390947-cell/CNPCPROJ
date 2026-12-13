import { sameStorageState } from '@/shared/lib/device-energy';
import { initialSourceLabel } from '@/shared/lib/initial-source';
import { useId, useState } from 'react';
import type { LiveCycle, LiveInitial } from '@/shared/api/simulation-live';
import type {
  ACBoxCertificate,
  SingleInitialNetwork,
} from '@/shared/api/generated/single-execution';
import type { SimulationResult } from '@/shared/api/simulation-client';
import { EvidenceTable } from '@/shared/ui/result-panel';
import controls from '@/shared/ui/execution-controls.module.css';
import { interval, kindLabels, value } from './presentation';

type NetworkMetrics = Pick<
  ACBoxCertificate,
  | 'certified'
  | 'reason'
  | 'pcc_p_mw'
  | 'pcc_q_mvar'
  | 'voltage_bounds'
  | 'branch_current_pu_bounds'
  | 'branch_mva_upper'
>;

export type InitialConditions = {
  startup?: SingleInitialNetwork['startup'];
  start?: string;
  observation?: SingleInitialNetwork['observation'];
  branches?: SingleInitialNetwork['branches'];
  branch_sending_p_mw_bounds?: SingleInitialNetwork['branch_sending_p_mw_bounds'];
  active_loss_mw?: SingleInitialNetwork['active_loss_mw'];
  metrics?: NetworkMetrics;
};

export function branchPowerDirection(bounds?: {
  low: number;
  high: number;
}): 1 | -1 | undefined {
  if (bounds && bounds.low > 0) return 1;
  if (bounds && bounds.high < 0) return -1;
  return undefined;
}

const formatSendingPower = (mw: number) =>
  mw !== 0 && Math.abs(mw) < 1e-6 ? mw.toExponential(6) : value(mw);

export function initialConditionsFromRecord(
  record: SingleInitialNetwork,
): InitialConditions {
  const { certificate, ...inputs } = record;
  return { ...inputs, metrics: certificate };
}

export function recordedInitialConditions(
  current?: LiveInitial,
  result?: SimulationResult | null,
  firstCycle?: LiveCycle,
): InitialConditions | undefined {
  if (!current) return undefined;
  if (current.initial_network)
    return initialConditionsFromRecord(current.initial_network);
  const row = result?.single_execution?.unified?.steps?.[0] ?? firstCycle?.row;
  const trace = row?.simulation;
  const sample = trace?.network?.[0];
  const firstDevice = trace?.device?.samples?.[0];
  const sameState =
    firstDevice?.elapsed_seconds === 0 &&
    sameStorageState(firstDevice.state, current.initial) &&
    (['p_mw', 'q_mvar'] as const).every(
      (axis) =>
        firstDevice.state[axis].length === current.initial[axis].length &&
        firstDevice.state[axis].every((n, i) => n === current.initial[axis][i]),
    );
  const metrics =
    row?.step === 0 &&
    trace?.start_seconds === 0 &&
    sample?.elapsed_seconds === 0 &&
    sameState
      ? {
          certified: sample.status === 'certified',
          reason: sample.reason,
          voltage_bounds: sample.voltage_bounds_pu,
          branch_mva_upper: sample.branch_mva_upper,
          pcc_p_mw: sample.pcc_p_mw,
          pcc_q_mvar: sample.pcc_q_mvar,
        }
      : undefined;
  return {
    start: current.input_forecast?.start,
    observation: row?.step === 0 ? row.observed : undefined,
    metrics,
  };
}

const acReasons: Record<string, string> = {
  'voltage envelope': '电压区间',
  'branch envelope': '支路容量',
  'PCC import envelope': 'PCC 受电范围',
  'power factor envelope': '功率因数',
  'voltage centre unavailable': '无法确定电压求解中心',
  'high-voltage uniqueness bound unavailable': '未获得高电压解唯一性边界',
  'no self-mapping contraction disc found': '未找到满足收缩条件的电压区间',
};

const initialTables = [
  { kind: 'buses', title: '母线初始负荷与电压' },
  { kind: 'devices', title: '设备权限与初态' },
  { kind: 'branches', title: '支路参数与初始负载' },
] as const;

export function InitialNetworkDetails({
  current,
  evidence,
}: {
  current: Pick<LiveInitial, 'network' | 'initial' | 'devices'>;
  evidence?: InitialConditions;
}) {
  const [tableIndex, setTableIndex] = useState(0);
  const tableId = useId();
  const table = initialTables[tableIndex];
  const { network, initial, devices } = current;
  const metrics = evidence?.metrics;
  const sendingPowerBounds = evidence?.branch_sending_p_mw_bounds;
  const loads = new Map(
    evidence?.observation?.loads.map((item) => [item.bus, item]),
  );
  const available = new Map(
    evidence?.observation?.generation.map((item) => [
      item.resource_id,
      item.minimum_available_mw,
    ]),
  );
  return (
    <>
      <h3>初始潮流</h3>
      {metrics ? (
        <p>
          {metrics.certified ? '网络校核通过' : '网络约束未获认证'}
          {metrics.reason &&
            `（${metrics.reason
              .split(', ')
              .map((reason) => acReasons[reason] ?? reason)
              .join('、')}）`}
          {' · '}PCC 受电 P {interval(metrics.pcc_p_mw)} MW / Q{' '}
          {interval(metrics.pcc_q_mvar)} Mvar
          {' · '}有功网损 {interval(evidence?.active_loss_mw, 6)} MW
        </p>
      ) : (
        <p>本次记录未提供第 0 周期的潮流校核。</p>
      )}
      <p>
        PCC {network.buses[network.slack]} · 基准容量{' '}
        {value(network.base_mva, 3)} MVA ·
        母线电压和支路电流均使用标幺值（pu）。
      </p>
      <fieldset className={controls.controls} aria-label="初态表格">
        {initialTables.map(({ kind, title }, index) => (
          <button
            key={kind}
            type="button"
            aria-controls={tableId}
            aria-pressed={index === tableIndex}
            onClick={() => setTableIndex(index)}
          >
            {title}
          </button>
        ))}
      </fieldset>
      <div id={tableId}>
        {table.kind === 'buses' && (
          <EvidenceTable label={table.title}>
            <thead>
              <tr>
                <th>母线</th>
                <th>负荷 P / MW</th>
                <th>负荷 Q / Mvar</th>
                <th>电压区间 / pu</th>
              </tr>
            </thead>
            <tbody>
              {network.buses.map((bus, i) => (
                <tr key={bus}>
                  <td>{bus}</td>
                  <td>{interval(loads.get(bus)?.p_mw)}</td>
                  <td>{interval(loads.get(bus)?.q_mvar)}</td>
                  <td>{interval(metrics?.voltage_bounds?.[i], 6)}</td>
                </tr>
              ))}
            </tbody>
          </EvidenceTable>
        )}
        {table.kind === 'devices' && (
          <EvidenceTable label={table.title}>
            <thead>
              <tr>
                <th>设备 / 类型 / 母线</th>
                <th>P 范围 / MW</th>
                <th>Q 范围 / Mvar</th>
                <th>容量 / MVA</th>
                <th>初态 P / Q</th>
                <th>风光可用功率 / MW</th>
                <th>P 响应系数 / 爬坡 MW·min⁻¹</th>
              </tr>
            </thead>
            <tbody>
              {devices.resources.map((resource, i) => (
                <tr key={resource.resource_id}>
                  <td>
                    {resource.resource_id} · {kindLabels[resource.kind]} ·{' '}
                    {resource.bus}
                  </td>
                  <td>{interval(resource.p)}</td>
                  <td>{interval(resource.q)}</td>
                  <td>{value(resource.s_mva)}</td>
                  <td>
                    {value(initial.p_mw[i])} {initialSourceLabel(evidence?.startup?.sources[resource.resource_id]?.p_mw)}
                      {' / '}{value(initial.q_mvar[i])} {initialSourceLabel(evidence?.startup?.sources[resource.resource_id]?.q_mvar)}
                  </td>
                  <td>
                    {resource.kind === 'wind' || resource.kind === 'pv'
                      ? value(available.get(resource.resource_id))
                      : '—'}
                  </td>
                  <td>
                    {value(resource.alpha_p)} / {value(resource.ramp_p_mw)}
                  </td>
                </tr>
              ))}
            </tbody>
          </EvidenceTable>
        )}
        {table.kind === 'branches' && (
          <>
            {sendingPowerBounds != null && (
              <p>送端有功以父节点 → 子节点为正。区间包含零时方向无法确认。</p>
            )}
            <EvidenceTable label="支路参数">
              <thead>
                <tr>
                  <th>支路</th>
                  <th>父节点 → 子节点</th>
                  <th>r / x（模型值）</th>
                  <th>变比</th>
                  <th>容量 / MVA</th>
                  <th>电流区间 / pu</th>
                  <th>负载率上界</th>
                  <th>送端有功区间 / MW</th>
                  <th>有功方向</th>
                </tr>
              </thead>
              <tbody>
                {network.branches.map((branch, i) => {
                  const identity = evidence?.branches?.[i];
                  const upper = metrics?.branch_mva_upper?.[i];
                  const sendingPower = sendingPowerBounds?.[i];
                  const direction = branchPowerDirection(sendingPower);
                  const parent = network.buses[branch.parent];
                  const child = network.buses[branch.child];
                  return (
                    <tr key={i}>
                      <td>
                        {identity
                          ? `${identity.id} · ${identity.branch_kind === 'transformer' ? '变压器' : '线路'}`
                          : `B${i + 1}`}
                      </td>
                      <td>
                        {parent} → {child}
                      </td>
                      <td>
                        {value(branch.r_pu, 6)} / {value(branch.x_pu, 6)}
                      </td>
                      <td>{value(branch.tap)}</td>
                      <td>{value(branch.rating_mva)}</td>
                      <td>
                        {interval(metrics?.branch_current_pu_bounds?.[i], 6)}
                      </td>
                      <td>
                        {upper == null
                          ? '未记录'
                          : `${value((100 * upper) / branch.rating_mva, 2)}%`}
                      </td>
                      <td>
                        {sendingPower
                          ? `[${formatSendingPower(sendingPower.low)}, ${formatSendingPower(sendingPower.high)}]`
                          : sendingPowerBounds == null
                            ? '未记录'
                            : '未取得'}
                      </td>
                      <td>
                        {direction === 1
                          ? `${parent} → ${child}`
                          : direction === -1
                            ? `${child} → ${parent}`
                            : sendingPowerBounds == null
                              ? '未记录'
                              : '方向无法确认'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </EvidenceTable>
          </>
        )}
      </div>
    </>
  );
}

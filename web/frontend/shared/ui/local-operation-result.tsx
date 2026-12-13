'use client';

import { useMemo, useState, type ReactNode } from 'react';
import type { SimulationResult } from '@/shared/api/simulation-client';
import type { OperatingEvidence } from '../api/generated/local-operation';
import { download } from '../lib/download';
import {
  localOperationMinuteLabel,
  summarizeLocalOperation,
} from '../lib/local-operation-summary';
import { RunResultLayout, type RunChapter } from './run-result-layout';
import { ResultPanel } from './result-panel';
import { ExecutionBillPanel } from './execution-bill';
import { DailyPowerFactorPanel } from './daily-power-factor';
import { ExecutionNetworkPanel } from './execution-network-summary';

const actions = {
  follow: '按可用功率发电',
  hold: '保持限发',
  debounce: '等待限发判定',
  emergency: '紧急限发',
  curtail: '已限发',
  restore: '分步恢复',
};
const number = (value: number) =>
  value.toLocaleString('zh-CN', { maximumFractionDigits: 4 });
const svgMeter = {
  transformer: '主变低压侧',
  equivalent: '等值量测',
  unavailable: '无量测支路',
};

export function LocalOperationResult({
  result,
  evidence,
  history,
  network,
  view,
  selectView,
}: {
  result: SimulationResult;
  evidence: OperatingEvidence;
  history: ReactNode;
  network: ReactNode;
  view: RunChapter;
  selectView: (view: RunChapter) => void;
}) {
  const members = Object.keys(evidence.regions);
  const single = result.metadata.scenario_type === 'single_microgrid';
  const [member, setMember] = useState(members[0]);
  const [minute, setMinute] = useState(0);
  const rows = evidence.regions[member] ?? [];
  const row = rows[minute];
  const limits = evidence.limits_by_region?.[member];
  const clusterLimits = evidence.cluster_pcc_limits;
  const hasStorageTargets = Object.keys(row?.storage_target_mw ?? {}).length > 0;
  const all = Object.values(evidence.regions).flat();
  const purchase = all.reduce((sum, r) => sum + r.purchased_mwh, 0);
  const cost = all.reduce((sum, r) => sum + r.purchase_cost_cny, 0);
  const throughput = all.reduce((sum, r) => sum + r.throughput_cost_cny, 0);
  const energyEvents = result.storage_energy_event_results ?? [];
  const summary = useMemo(() => summarizeLocalOperation(evidence), [evidence]);
  return (
    <RunResultLayout
      scope={members.length > 1 ? '集群' : '单微网'}
      history={history}
      running={false}
      view={view}
      selectView={selectView}
      conditions={{
        settings: (
          <ResultPanel title="现行运行条件">
            <p>
              {result.request.name} · {evidence.start} 起 ·{' '}
              {evidence.requested_minutes} 分钟 · 每 {evidence.sample_seconds}{' '}
              秒采样
            </p>
            {members.map((name) => (
              <details key={name}>
                <summary>{name} 运行依据与假设</summary>
                <dl>
                  {Object.entries(evidence.assumptions[name] ?? {}).map(
                    ([key, value]) => (
                      <div key={key}>
                        <dt>{key}</dt>
                        <dd>{value}</dd>
                      </div>
                    ),
                  )}
                </dl>
              </details>
            ))}
          </ResultPanel>
        ),
        inputs: null,
        network,
      }}
      process={{
        playback: (
          <ResultPanel title="运行回放">
            {members.length > 1 && (
              <label>
                区域{' '}
                <select
                  value={member}
                  onChange={(e) => setMember(e.target.value)}
                >
                  {members.map((name) => (
                    <option key={name}>{name}</option>
                  ))}
                </select>
              </label>
            )}
            {rows.length > 0 && (
              <label>
                第 {minute} 至 {minute + 1} 分钟{' '}
                <input
                  type="range"
                  min={0}
                  max={rows.length - 1}
                  value={minute}
                  onChange={(e) => setMinute(Number(e.target.value))}
                />
              </label>
            )}
          </ResultPanel>
        ),
        planning: row && (
          <ResultPanel title="光伏调控判断">
            <p>
              {actions[row.decision.action]} · 判断时并网点受电{' '}
              {number(row.decision.before_import_mw)} MW
            </p>
            <p>
              风险限值 {number(row.decision.risk_mw)} MW · 安全阈值{' '}
              {number(row.decision.safety_mw)} MW · 恢复阈值{' '}
              {number(row.decision.restore_mw)} MW
            </p>
            <p>区域光伏出力上限 {number(row.decision.cap_mw)} MW</p>
          </ResultPanel>
        ),
        response: row ? (
          <ResultPanel title="实际运行量">
            <p>
              分钟平均负荷 {number(row.load_mw)} MW · 平均受电 {number(row.pcc_mw)} MW
              {limits && <> · 受电目标范围 {number(limits.min_import_mw)}–{number(limits.max_import_mw)} MW</>}
              {' · '}风电 {number(row.wind_mw)} MW
            </p>
            <p>
              光伏可用 {number(row.pv_available_mw)} MW · 实发{' '}
              {number(row.pv_used_mw)} MW · SVG 无功 {number(row.svg_mvar)} Mvar
            </p>
            <p>
              电压实算 {number(row.min_voltage_pu)}–{number(row.max_voltage_pu)} pu
              {limits && <> · 电压目标范围 {number(limits.min_voltage_pu)}–{number(limits.max_voltage_pu)} pu</>}
            </p>
            <p>
              最高支路负载率 {number(row.max_loading_pu * 100)}%（上限 100%）
              {' · '}最低并网点功率因数 {number(row.min_pf)}
              {limits && (
                <>
                  {' '}
                  · {result.daily_power_factor
                    ? '逐点告警线'
                    : '功率因数下限'}{' '}
                  {number(limits.min_power_factor)}
                </>
              )}
            </p>
            <details>
              <summary>逐台设备功率与分钟末电量</summary>
              {hasStorageTargets && <p>储能正值为放电，负值为充电。功率为本分钟平均值。</p>}
              <table>
                <thead>
                  <tr>
                    <th>设备</th>
                    {hasStorageTargets && <th>储能计划 MW</th>}
                    <th>有功 MW</th>
                    <th>无功 Mvar</th>
                    <th>电量 MWh</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(row.device_p_mw).map(([id, p]) => (
                    <tr key={id}>
                      <td>{id}</td>
                      {hasStorageTargets && (
                        <td>{row.storage_target_mw?.[id] == null ? '—' : number(row.storage_target_mw[id])}</td>
                      )}
                      <td>{number(p)}</td>
                      <td>{number(row.device_q_mvar[id])}</td>
                      <td>
                        {row.storage_mwh[id] == null
                          ? '—'
                          : number(row.storage_mwh[id])}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
            {Object.keys(row.svg_power_factor ?? {}).length > 0 && (
              <details>
                <summary>SVG 低压侧功率因数</summary>
                <p>各设备取本分钟功率因数最低的采样点。</p>
                <table>
                  <thead>
                    <tr>
                      <th>SVG</th>
                      <th>测量支路</th>
                      <th>目标</th>
                      <th>实算</th>
                      <th>无功 Mvar</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(row.svg_power_factor ?? {}).map(([id, reading]) => (
                      <tr key={id}>
                        <td>{id}</td>
                        <td>{svgMeter[reading.meter_source]} {reading.meter}</td>
                        <td>{number(reading.target)}</td>
                        <td>{reading.power_factor === null ? '—' : number(reading.power_factor)}</td>
                        <td>{number(reading.output_mvar)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </details>
            )}
          </ResultPanel>
        ) : (
          <p>{evidence.failure}</p>
        ),
      }}
      tasks={
        energyEvents.length ? (
          <ResultPanel title="储能电量事件">
            {energyEvents.map((e) => (
              <p key={e.event_id}>
                {e.device_name} · 第 {e.deadline_minute} 分钟末
                {' · '}目标 {number(e.target_mwh)} ± {number(e.tolerance_mwh)} MWh
                {' · '}实算 {e.actual_mwh == null ? '—' : `${number(e.actual_mwh)} MWh`}
              </p>
            ))}
          </ResultPanel>
        ) : undefined
      }
      evidence={{
        verdict: (
          <>
            <ResultPanel title="现行运行结果">
              <p>
                <strong>{summary.headline}</strong>
              </p>
              {evidence.failure && <p>{evidence.failure}</p>}
              <p>
                已完成 {rows.length} / {evidence.requested_minutes} 分钟。
                {!single && (
                  <>
                    累计购电 {number(purchase)} MWh， 购电费用 {number(cost)}{' '}
                    元，储能吞吐费用 {number(throughput)} 元。
                  </>
                )}
              </p>
              {result.execution_network?.basis !== 'sampled_ac_points' &&
                (summary.violationMinutes > 0 ? (
                  <>
                    <p>
                      已执行时段共 {number(summary.violationMinutes)}{' '}
                      个分钟存在越限。
                    </p>
                    <table aria-label="运行越限汇总">
                      <thead>
                        <tr>
                          <th scope="col">范围</th>
                          <th scope="col">越限类型</th>
                          <th scope="col">分钟数</th>
                          <th scope="col">首个越限分钟起点</th>
                        </tr>
                      </thead>
                      <tbody>
                        {summary.groups.map(
                          ({ member, label, count, firstMinute }) => (
                            <tr key={JSON.stringify([member, label])}>
                              <td>{member ?? '集群总并网点'}</td>
                              <th scope="row">{label}</th>
                              <td>{number(count)}</td>
                              <td>
                                {localOperationMinuteLabel(
                                  evidence.start,
                                  firstMinute,
                                )}
                              </td>
                            </tr>
                          ),
                        )}
                      </tbody>
                    </table>
                  </>
                ) : (
                  <p>
                    {rows.length
                      ? '已记录分钟内未发现越限。'
                      : '尚无已执行分钟可供校核。'}
                  </p>
                ))}
              <p>
                {!single && <>合计费用 {number(cost + throughput)} 元 · </>}
                受电峰值{' '}
                {evidence.peak_import_mw == null
                  ? '—'
                  : number(evidence.peak_import_mw)}{' '}
                MW
              </p>
              {!single && clusterLimits && (
                <p>
                  集群受电上限 {number(clusterLimits.max_import_mw)} MW ·
                  最低功率因数实算{' '}
                  {evidence.minimum_pf == null
                    ? '—'
                    : number(evidence.minimum_pf)}
                  {' · '}集群功率因数下限{' '}
                  {number(clusterLimits.min_power_factor)}
                </p>
              )}
              {single && evidence.minimum_pf != null && (
                <p>
                  最低并网点功率因数 {number(evidence.minimum_pf)}
                  {limits && (
                    <>
                      {' '}
                      ·{' '}
                      {result.daily_power_factor
                        ? '逐点告警线'
                        : '功率因数下限'}{' '}
                      {number(limits.min_power_factor)}
                    </>
                  )}
                </p>
              )}
              <button
                type="button"
                onClick={() =>
                  void download('现行运行结果.json', JSON.stringify(result))
                }
              >
                下载运行结果
              </button>
            </ResultPanel>
            {single && (
              <ExecutionNetworkPanel assessment={result.execution_network} />
            )}
            {single && (
              <DailyPowerFactorPanel assessment={result.daily_power_factor} />
            )}
            {single && <ExecutionBillPanel result={result} />}
          </>
        ),
        quality: null,
      }}
    />
  );
}

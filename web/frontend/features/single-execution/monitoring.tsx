'use client';

import { type DeviceState, storageEnergy } from '@/shared/lib/device-energy';
import { codedRegionText } from '@/shared/lib/coded-region-display';
import { useState } from 'react';
import type { ACBoxCertificate } from '../../shared/api/generated/single-execution';
import type { LiveInitial, LiveCycle } from '../../shared/api/simulation-live';
import type { StorageEnergyEventResult } from '@/shared/api/generated/storage-energy-events';
import workspace from '../../shared/ui/execution-workspace.module.css';
import { EvidenceChart } from '../../shared/ui/evidence-chart';
import { EvidenceTable, panelClassName } from '../../shared/ui/result-panel';
import { NetworkTopology } from './network-topology';
import { StorageEnergyChart } from './storage-energy-chart';
import {
  executionColors as colors,
  interval,
  kindLabels,
  value,
} from './presentation';
import styles from './monitoring.module.css';
import plots from '../../shared/ui/evidence-chart.module.css';
import panel from '../../shared/ui/result-panel.module.css';

export function MonitoringPanels({
  initial,
  loadBuses,
  cycles,
  cursor,
  visible,
  animated,
  emptyLabel,
  branchCurrent,
  storageEnergyEvents,
  terminalTolerance,
  onSelect,
}: {
  initial?: LiveInitial;
  loadBuses?: ReadonlySet<string>;
  cycles: readonly LiveCycle[];
  cursor: number;
  visible: boolean;
  animated: boolean;
  emptyLabel: string;
  branchCurrent?: ACBoxCertificate['branch_current_pu_bounds'];
  storageEnergyEvents?: readonly StorageEnergyEventResult[] | null;
  terminalTolerance?: number;
  onSelect: (minute: number) => void;
}) {
  const [resourceId, setResourceId] = useState('aggregate');
  const last = cycles[cursor - 1];
  const excursion = last?.row.first_forecast_excursion;
  const simulation = last?.row.simulation;
  const opening = simulation?.closing_network ? simulation.network.at(-1) : undefined;
  const state = last?.row.after ?? initial?.initial;
  const resources = initial?.devices.resources ?? [];
  const sum = (
    s: DeviceState,
    kind: string,
    axis: 'p_mw' | 'q_mvar' = 'p_mw',
  ) => resources.reduce((v, r, i) => v + (r.kind === kind ? s[axis][i] : 0), 0);
  const mid = (v: { low: number; high: number } | null) =>
    v ? (v.low + v.high) / 2 : null;
  const minutes = [0, ...cycles.map((c) => c.minute)];
  const net = initial?.network;
  const forecasts = initial?.domain?.forecasts;
  const forecast =
    forecasts?.[Math.min(last?.row.step ?? 0, forecasts.length - 1)];
  const resourceIndex = resources.findIndex(
    (resource) => resource.resource_id === resourceId,
  );
  const deviceCurves = (axis: 'p_mw' | 'q_mvar', initialState: DeviceState) =>
    resourceIndex < 0
      ? (['wind', 'pv', 'storage', 'svg'] as const).map((kind, i) => ({
          label: kindLabels[kind],
          color: colors[i],
          values: [
            sum(initialState, kind, axis),
            ...cycles.map((c) => sum(c.row.after, kind, axis)),
          ],
        }))
      : [
          {
            label: `${resourceId} 已完成`,
            color: colors[0],
            values: [
              initialState[axis][resourceIndex],
              ...cycles.map((c) => c.row.after[axis][resourceIndex]),
            ],
          },
          {
            label: '采用命令',
            color: colors[1],
            dashed: true,
            values: [
              null,
              ...cycles.map((c) => c.row.command[axis][resourceIndex]),
            ],
          },
        ];
  const phase =
    !last || last.row.tracking_committed === false || last.tracking_until == null
      ? '未设置承诺'
      : last.minute < last.row.deadline_step
        ? '响应过渡中'
        : last.minute > last.tracking_until
          ? '保证区间外'
          : last.row.tracking_certified
            ? '通过'
            : '未通过';
  return (
    <div hidden={!visible} className={workspace.stack}>
      <section className={panelClassName}>
        <h2 className={panel.title}>当前执行周期</h2>
        <dl
          className={`${panel.facts} ${panel.planMetrics} ${panel.compactFacts}`}
        >
          <div>
            <dt>本周期末实际 PCC P 区间</dt>
            <dd>{last ? interval(last.row.pcc_p_mw, 4) + ' MW' : '未记录'}</dd>
          </div>
          <div>
            <dt>本周期末实际 PCC Q 区间</dt>
            <dd>
              {last ? interval(last.row.pcc_q_mvar, 4) + ' Mvar' : '未记录'}
            </dd>
          </div>
          <div>
            <dt>本周期跟踪</dt>
            <dd>{state ? phase : '未记录'}</dd>
          </div>
          <div>
            <dt>本周期网络校核</dt>
            <dd>
              {last?.network_certified == null
                ? '未记录'
                : last.network_certified
                  ? '通过'
                  : '未通过'}
            </dd>
          </div>
          {last && (
            <>
              <div>
                <dt>当前执行方式</dt>
                <dd>
                  {
                    {
                      economic: '经济反馈',
                      retained_feedback: '原目标反馈续接',
                      backup: '备用续接',
                      terminal: '安全终态保持',
                      scheduled_command: '编排设备指令',
                    }[last.row.disposition]
                  }
                </dd>
              </div>
              <div>
                <dt>PCC 目标 P / Q</dt>
                <dd>
                  {last.row.tracking_committed === false ? '未承诺' :
                    `${value(last.row.requested_p_mw, 4)} MW / ${value(last.row.requested_q_mvar, 4)} Mvar`}
                </dd>
              </div>
              <div>
                <dt>响应期限</dt>
                <dd>{last.row.tracking_committed === false ? '未承诺' : `第 ${last.row.deadline_step} 周期`}</dd>
              </div>
              <div>
                <dt>保证终点</dt>
                <dd>
                  {last.tracking_until == null
                    ? '未设置'
                    : '第 ' + last.tracking_until + ' 周期'}
                </dd>
              </div>
            </>
          )}
        </dl>
        {opening && (
          <p>
            本周期按负荷切换前的功率验收。切换后 PCC P 为 {interval(opening.pcc_p_mw, 4)} MW，
            Q 为 {interval(opening.pcc_q_mvar, 4)} Mvar，网络校核{opening.status === 'certified' ? '通过' : '未获证'}。
          </p>
        )}
        {last && excursion && (
          <p>
            仿真第 {excursion.second} 秒首次采样到
            {initial?.resource_labels?.[excursion.subject] ?? excursion.subject} 的
            {{
              boundary_load: '分钟边界负荷',
              boundary_availability: '分钟边界可用功率',
              minute_load: '分钟内负荷',
              endpoint_load_change: '分钟末负荷变化量',
              minute_availability: '分钟内可用功率',
              opening_availability: '首分钟可用功率轨迹',
            }[excursion.constraint]}
            越出预测范围。
            {last.row.external_continuation === 'certified'
              ? '已从实际末态重新认证后续执行。'
              : '后续执行未获证。' + (last.row.external_failure ?? '')}
          </p>
        )}
        {last?.row.proposal_reason && (
          <p>执行记录 · {codedRegionText(last.row.proposal_reason)}</p>
        )}
      </section>
      <section
        className={panelClassName}
        id={visible ? 'single-device-response' : undefined}
        tabIndex={-1}
      >
        <h2 className={panel.title}>周期设备响应</h2>
        {!state && <p>{emptyLabel}</p>}
        <div className={styles.devices}>
          {(['wind', 'pv', 'storage', 'svg'] as const).map((kind, i) => (
            <div
              key={kind}
              className={styles.device}
              style={{ borderTopColor: colors[i] }}
            >
              <svg viewBox="0 0 80 64" aria-hidden="true">
                {kind === 'wind' ? (
                  <>
                    <path d="M40 28V62" />
                    <g
                      className={
                        animated && state && sum(state, kind) > 0
                          ? styles.spin
                          : ''
                      }
                    >
                      {[0, 120, 240].map((a) => (
                        <path
                          key={a}
                          transform={`rotate(${a} 40 28)`}
                          d="M40 28L37 3L44 5Z"
                        />
                      ))}
                    </g>
                  </>
                ) : kind === 'pv' ? (
                  <>
                    <circle
                      cx="65"
                      cy="12"
                      r="7"
                      className={
                        animated && state && sum(state, kind) > 0
                          ? styles.pulse
                          : ''
                      }
                    />
                    <path d="M16 22H59L67 50H8ZM15 36H63M32 22L29 50M46 22L49 50M36 50V60" />
                  </>
                ) : kind === 'storage' ? (
                  <>
                    <rect x="15" y="12" width="47" height="40" rx="4" />
                    <path d="M63 25H70V38H63" />
                    <path
                      className={
                        animated && state && Math.abs(sum(state, kind)) > 0.001
                          ? styles.pulse
                          : ''
                      }
                      d="M41 18L29 34H43L35 47"
                    />
                  </>
                ) : (
                  <>
                    <circle cx="40" cy="32" r="24" />
                    <path
                      className={
                        animated &&
                        state &&
                        Math.abs(sum(state, kind, 'q_mvar')) > 0.001
                          ? styles.pulse
                          : ''
                      }
                      d="M18 32Q29 10 40 32T62 32"
                    />
                  </>
                )}
              </svg>
              <h3>{kindLabels[kind]}</h3>
              <strong>
                {state ? `${value(sum(state, kind), 3)} MW` : '—'}
              </strong>
              <span>
                {state ? `${value(sum(state, kind, 'q_mvar'), 3)} Mvar` : '—'}
              </span>
              {kind === 'storage' && (
                <span>
                  {state ? (
                    <>
                      {value(storageEnergy(state), 4)} MWh ·{' '}
                      {sum(state, kind) < -0.001
                        ? '充电'
                        : sum(state, kind) > 0.001
                          ? '放电'
                          : '保持'}
                    </>
                  ) : (
                    '—'
                  )}
                </span>
              )}
            </div>
          ))}
        </div>
        {initial && state && (
          <>
            <div className={panel.fields}>
              <label>
                查看设备
                <select
                  aria-label="选择实际响应资源"
                  value={resourceId}
                  onChange={(event) => setResourceId(event.target.value)}
                >
                  <option value="aggregate">按设备类型汇总</option>
                  {resources.map((r) => (
                    <option key={r.resource_id} value={r.resource_id}>
                      {initial.resource_labels?.[r.resource_id] ??
                        r.resource_id}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className={plots.grid}>
              <EvidenceChart
                title="设备有功 / MW"
                minutes={minutes}
                curves={deviceCurves('p_mw', initial.initial)}
                selected={cursor}
                onSelect={onSelect}
              />
              <EvidenceChart
                title="设备无功 / Mvar"
                minutes={minutes}
                curves={deviceCurves('q_mvar', initial.initial)}
                selected={cursor}
                onSelect={onSelect}
              />
            </div>
            <StorageEnergyChart
              initial={initial}
              cycles={cycles}
              resourceId={resources[resourceIndex]?.resource_id}
              cursor={cursor}
              onSelect={onSelect}
              events={storageEnergyEvents}
              terminalTolerance={terminalTolerance}
            />
            <section className={panel.subsection}>
              <h3 className={panel.subheading}>设备状态与动作额度</h3>
              <div className={styles.evidenceBody}>
                <EvidenceTable label="所选周期设备状态">
                  <caption>所选周期设备状态 · {cursor} min 完成节点</caption>
                  <thead>
                    <tr>
                      <th>设备 / 母线</th>
                      <th>指令 P / Q（MW / Mvar）</th>
                      <th>实际 P / Q（MW / Mvar）</th>
                      <th>额定容量 / MVA</th>
                      <th>区间观测可用有功下限 / MW</th>
                      <th>储能电量 / MWh</th>
                      <th>端点母线电压区间 / pu</th>
                      <th>|ΔP| / 本机额度 · MW</th>
                      <th>|ΔQ| / Mvar</th>
                      <th>物理 P / Q 范围（MW / Mvar）</th>
                      <th>保证可用有功下限 / MW</th>
                    </tr>
                  </thead>
                  <tbody>
                    {resources.map((r, i) => {
                      if (resourceIndex >= 0 && i !== resourceIndex)
                        return null;
                      const available = last?.row.observed?.generation.find(
                        (g) => g.resource_id === r.resource_id,
                      );
                      const busIndex = net?.buses.indexOf(r.bus) ?? -1;
                      const guaranteed = forecast?.generation.find(
                        (g) => g.resource_id === r.resource_id,
                      );
                      return (
                        <tr key={r.resource_id}>
                          <th scope="row">
                            {initial.resource_labels?.[r.resource_id] ??
                              r.resource_id}{' '}
                            / {r.bus}
                          </th>
                          <td>
                            {value(last?.row.command.p_mw[i])} /{' '}
                            {value(last?.row.command.q_mvar[i])}
                          </td>
                          <td>
                            {value(state.p_mw[i])} / {value(state.q_mvar[i])}
                          </td>
                          <td>{value(r.s_mva, 3)}</td>
                          <td>
                            {r.kind === 'wind' || r.kind === 'pv'
                              ? value(available?.minimum_available_mw)
                              : '不适用'}
                          </td>
                          <td>
                            {r.kind === 'storage'
                              ? value(storageEnergy(state, r.resource_id))
                              : '不适用'}
                          </td>
                          <td>{interval(last?.voltage?.[busIndex], 4)}</td>
                          <td>
                            {value(
                              last &&
                                Math.abs(
                                  last.row.after.p_mw[i] -
                                    last.row.before.p_mw[i],
                                ),
                            )}{' '}
                            / {r.ramp_p_mw}
                          </td>
                          <td>
                            {value(
                              last &&
                                Math.abs(
                                  last.row.after.q_mvar[i] -
                                    last.row.before.q_mvar[i],
                                ),
                            )}
                          </td>
                          <td>
                            {interval(r.p)} / {interval(r.q)}
                            {r.q_over_p != null && ` · |Q|≤${r.q_over_p}P`}
                          </td>
                          <td>
                            {r.kind === 'wind' || r.kind === 'pv'
                              ? value(guaranteed?.minimum_available_mw)
                              : '不适用'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </EvidenceTable>
                <p>
                  全部设备本周期无功绝对变化合计{' '}
                  {last
                    ? value(
                        last.row.after.q_mvar.reduce(
                          (sum, q, i) =>
                            sum + Math.abs(q - last.row.before.q_mvar[i]),
                          0,
                        ),
                      )
                    : '未执行'}{' '}
                  Mvar，声明额度 {initial.devices.aggregate_q_ramp_mvar} Mvar。
                </p>
              </div>
            </section>
          </>
        )}
      </section>
      <section className={panelClassName} id="single-tracking" tabIndex={-1}>
        <h2 className={panel.title}>PCC 目标与实际轨迹</h2>
        {initial && (
          <>
            <div className={plots.grid}>
              {(['p', 'q'] as const).map((axis) => {
                const band =
                  axis === 'p' ? initial.p_band_mw : initial.q_band_mvar;
                const range = (c: LiveCycle) =>
                  axis === 'p' ? c.row.pcc_p_mw : c.row.pcc_q_mvar;
                const target = (c: LiveCycle) =>
                  axis === 'p' ? c.row.requested_p_mw : c.row.requested_q_mvar;
                return (
                  <EvidenceChart
                    key={axis}
                    title={`PCC ${axis.toUpperCase()} 跟踪 / ${axis === 'p' ? 'MW' : 'Mvar'}`}
                    minutes={minutes}
                    curves={[
                      {
                        label: '区间中点',
                        color: colors[0],
                        values: [null, ...cycles.map((c) => mid(range(c)))],
                      },
                      {
                        label: '评价目标',
                        color: colors[1],
                        dashed: true,
                        values: [null, ...cycles.map(c => c.row.tracking_committed === false ? null : target(c))],
                      },
                      {
                        label: '外包上界',
                        color: colors[3],
                        values: [
                          null,
                          ...cycles.map((c) => range(c)?.high ?? null),
                        ],
                      },
                      {
                        label: '外包下界',
                        color: colors[3],
                        values: [
                          null,
                          ...cycles.map((c) => range(c)?.low ?? null),
                        ],
                      },
                      ...(band == null
                        ? []
                        : [
                            {
                              label: '误差带上界',
                              color: colors[2],
                              dashed: true,
                              values: [
                                null,
                                ...cycles.map((c) => c.row.tracking_committed === false ? null : target(c) + band),
                              ],
                            },
                            {
                              label: '误差带下界',
                              color: colors[2],
                              dashed: true,
                              values: [
                                null,
                                ...cycles.map((c) => c.row.tracking_committed === false ? null : target(c) - band),
                              ],
                            },
                          ]),
                    ]}
                    markers={
                      last?.tracking_until == null || last.row.tracking_committed === false
                        ? undefined
                        : [
                            {
                              minute: last.row.deadline_step,
                              label: '响应期限 D',
                            },
                            {
                              minute: last.tracking_until,
                              label: '保证终点 G',
                            },
                          ]
                    }
                    selected={cursor}
                    onSelect={onSelect}
                  />
                );
              })}
            </div>
            {(initial.p_band_mw == null || initial.q_band_mvar == null) && (
              <p>
                当前记录未提供 PCC
                误差带，已显示目标及功率区间；完整证据可用后再显示误差带。
              </p>
            )}
          </>
        )}
      </section>
      <section className={panelClassName}>
        <h2 className={panel.title}>网络节点状态</h2>
        {net && state ? (
          <NetworkTopology
            network={net}
            resources={resources}
            state={state}
            loadBuses={loadBuses}
            voltage={last?.voltage}
            branchCurrent={branchCurrent}
            animated={animated && visible && last !== undefined}
            visible={visible}
            embedded
          />
        ) : (
          <p>{initial ? '当前记录未提供网络拓扑。' : emptyLabel}</p>
        )}
      </section>
    </div>
  );
}

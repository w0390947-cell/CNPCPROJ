'use client';

import { storageEnergy } from '@/shared/lib/device-energy';
import { useMemo, useState, type ReactNode } from 'react';
import { NetworkEvidence } from './network';
import { EvidenceTable, ResultPanel } from '../../shared/ui/result-panel';
import panel from '../../shared/ui/result-panel.module.css';
import monitoring from './monitoring.module.css';
import {
  executionPoints,
  interval,
  sumKind,
  trackingPhase,
  trackingStatistics,
  value,
  type DisplayExecution,
} from './presentation';

const monitoringDetails = [
  ['devices', '关键周期设备状态'],
  ['pcc', 'PCC 目标跟踪'],
  ['network', '网络与约束证据'],
  ['review', '执行周期复核'],
] as const;
type MonitorTab = (typeof monitoringDetails)[number][0];

export function SingleExecutionDetails({
  execution: u,
  playback,
  review,
}: {
  execution: DisplayExecution;
  playback: { minute: number; onSelect: (minute: number) => void };
  review?: ReactNode;
}) {
  const [tab, setTab] = useState<MonitorTab>('devices');
  const points = useMemo(() => executionPoints(u), [u]);
  const stats = useMemo(() => trackingStatistics(u), [u]);
  const max = points.at(-1)?.minute ?? 0;
  const cursor = Math.min(playback.minute, max);
  const point = points[cursor];
  const locate = playback.onSelect;
  if (!point) return null;

  const row = point.row;
  const tracking = row ? u.plans[row.plan_index]?.tracking : undefined;
  const keyMinutes = new Set([
    0,
    max,
    ...u.economic_proposals.map(({ start_step }) => start_step),
    ...u.plans.map(({ start_step }) => start_step),
  ]);
  const keyPoints = points.filter(({ minute }) => keyMinutes.has(minute));
  return (
    <ResultPanel title="详细执行证据" label="单微网详细执行证据">
      <div className={monitoring.evidenceBody}>
        <fieldset className={monitoring.evidenceTabs}>
          <legend>执行证据视图</legend>
          {monitoringDetails
            .filter(([key]) => key !== 'review' || review != null)
            .map(([key, label]) => (
              <button
                key={key}
                type="button"
                aria-pressed={tab === key}
                onClick={() => setTab(key)}
              >
                {label}
              </button>
            ))}
        </fieldset>

        {tab === 'devices' && (
          <div className={monitoring.evidenceBody}>
            <section className={panel.subsection}>
              <div className={panel.assumptions}>
                <EvidenceTable label="关键周期设备状态">
                  <thead>
                    <tr>
                      <th>完成周期</th>
                      <th>风电 P</th>
                      <th>光伏 P</th>
                      <th>PCS P</th>
                      <th>风电 Q</th>
                      <th>SVG Q</th>
                      <th>电量 / MWh</th>
                    </tr>
                  </thead>
                  <tbody>
                    {keyPoints.map(({ minute, state }) => (
                      <tr key={minute}>
                        <th scope="row">
                          <button type="button" onClick={() => locate(minute)}>
                            {minute}
                          </button>
                        </th>
                        <td>{value(sumKind(u, state, 'wind'))}</td>
                        <td>{value(sumKind(u, state, 'pv'))}</td>
                        <td>{value(sumKind(u, state, 'storage'))}</td>
                        <td>{value(sumKind(u, state, 'wind', 'q_mvar'))}</td>
                        <td>{value(sumKind(u, state, 'svg', 'q_mvar'))}</td>
                        <td>{value(storageEnergy(state))}</td>
                      </tr>
                    ))}
                  </tbody>
                </EvidenceTable>
                <p>P 单位 MW，Q 单位 Mvar。</p>
              </div>
            </section>
          </div>
        )}

        {tab === 'pcc' && (
          <div className={monitoring.evidenceBody}>
            <dl className={panel.facts}>
              <div>
                <dt>原期限到期评价</dt>
                <dd>
                  {stats.passed} / {stats.count} 通过
                </dd>
              </div>
              <div>
                <dt>最大 P 误差外包界 / MW</dt>
                <dd>{value(stats.maxP, 10)}</dd>
              </div>
              <div>
                <dt>最大 Q 误差外包界 / Mvar</dt>
                <dd>{value(stats.maxQ, 10)}</dd>
              </div>
            </dl>
            <p>
              {u.domain.finite_purchase_dispatch ? '本次执行有限购电计划。' :
                u.domain.replan_on_command_release || u.domain.storage_plan_scope
                ? '统计已建立跟踪承诺、且完成分钟已到响应期限的周期。'
                : '统计按后台记录的原响应期限，纳入完成分钟已到期限的周期。保证终点后的记录单独标明。'}
            </p>
            <p>
              当前周期：D={row?.tracking_committed === false ? '未承诺' : row?.deadline_step ?? '未记录'}，采用证书的 G=
              {tracking?.guaranteed_until_step ?? '未承诺'}；
              {trackingPhase(u, row)}。P / Q 误差外包界 {value(point.pError)} MW
              / {value(point.qError)} Mvar；标准 ±{u.domain.p_band_mw} MW / ±
              {u.domain.q_band_mvar} Mvar。
            </p>
            <EvidenceTable label="逐周期 PCC 跟踪明细">
              <caption>逐周期 PCC 跟踪明细</caption>
              <thead>
                <tr>
                  <th>周期</th>
                  <th>评价目标 P / Q</th>
                  <th>实际 PCC P / Q 外包</th>
                  <th>误差外包界 P / Q</th>
                  <th>D / G</th>
                  <th>后台结果与阶段</th>
                </tr>
              </thead>
              <tbody>
                {points
                  .filter((p) => p.row)
                  .map((p) => {
                    const r = p.row!;
                    const t = u.plans[r.plan_index]?.tracking;
                    return (
                      <tr key={p.minute}>
                        <th scope="row">
                          <button
                            type="button"
                            onClick={() => locate(p.minute)}
                          >
                            {p.minute}
                          </button>
                        </th>
                        <td>
                          {value(p.targetP)} / {value(p.targetQ)}
                        </td>
                        <td>
                          {interval(r.pcc_p_mw)} / {interval(r.pcc_q_mvar)}
                        </td>
                        <td>
                          {value(p.pError)} / {value(p.qError)}
                        </td>
                        <td>
                          {r.tracking_committed === false ? '未承诺' : r.deadline_step} /{' '}
                          {t?.guaranteed_until_step ?? '未承诺'}
                        </td>
                        <td>{trackingPhase(u, r)}</td>
                      </tr>
                    );
                  })}
              </tbody>
            </EvidenceTable>
            <p>
              实际区间来自后台 AC
              外包；跟踪按区间端点最大绝对误差评价。图中连线不表示周期内连续跟踪已获证明。
            </p>
          </div>
        )}

        {tab === 'network' && <NetworkEvidence u={u} row={row} />}
        {tab === 'review' && review}
      </div>
    </ResultPanel>
  );
}

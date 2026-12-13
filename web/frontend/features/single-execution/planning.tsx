'use client';

import { storageEnergy } from '@/shared/lib/device-energy';
import { useState } from 'react';
import type { RollingPlanningWindow, SingleEconomicProposal } from '../../shared/api/generated/single-execution';
import { EvidenceTable, PlanningDecisionPanel } from '../../shared/ui/result-panel';
import { interval, value, type DisplayExecution } from './presentation';
import styles from '../../shared/ui/result-panel.module.css';

const planningStatusLabels = {
  passed: '规划通过',
  violated: '规划未通过',
  unknown: '规划待核',
  not_computed: '规划未计算',
};
const windowStatusLabels = { planning: '规划中', available: '已取得计划', unavailable: '未取得计划' };

export function planningWindowLabel(start: number, total: number, updateMinutes?: number) {
  const end = updateMinutes == null ? start : Math.min((Math.floor(start / updateMinutes) + 1) * updateMinutes, total);
  return end > start ? `${start}–${end} 分钟` : `第 ${start} 分钟起`;
}

export function recordedPlanningWindows(u?: DisplayExecution, liveWindows?: RollingPlanningWindow[]) {
  const proposals = new Map(u?.economic_proposals.map(p => [p.start_step, p]));
  const records = new Map((u ? u.planning_windows : liveWindows)?.map(w => [w.start_minute, w]));
  const starts = [...new Set([...proposals.keys(), ...records.keys()])].sort((a, b) => a - b);
  return starts.map(start => {
    const record = records.get(start);
    const proposal = proposals.get(start);
    const witness = proposal?.pq_witness?.inputs;
    const end = record?.end_minute ?? (witness ? start + witness.p_ceiling_mw.length - 1 : undefined);
    const label = record?.status === 'unavailable' ? '尝试规划' : '规划范围';
    const coverage = end == null ? `第 ${start} 分钟起 · 规划范围未记录` : `${label} ${start}–${end} 分钟（${end - start} 分钟）`;
    const status = proposal ? { code: proposal.result.status, label: planningStatusLabels[proposal.result.status] }
      : record && { code: record.status, label: windowStatusLabels[record.status] };
    return { start, record, proposal, coverage, status, text: status ? `${coverage} · ${status.label}` : coverage };
  });
}

export function PlanningWindow({
  u,
  window,
  totalMinutes,
  updateMinutes,
  onSelect,
  emptyLabel,
}: {
  u?: DisplayExecution;
  window?: ReturnType<typeof recordedPlanningWindows>[number];
  totalMinutes: number;
  updateMinutes?: number;
  onSelect: (minute: number) => void;
  emptyLabel: string;
}) {
  const proposal = window?.proposal;
  const record = window?.record;
  const planningReason = record?.reason || proposal?.result.reason;
  const admission = proposal && u?.target_admissions.find(
    (item) => item.start_step === proposal.start_step,
  );
  const tracking = admission?.plan?.tracking;
  const decision = tracking
    ? `接纳目标 P ${value(tracking.target_p_mw)} MW / Q ${value(tracking.target_q_mvar)} Mvar`
    : record?.admission_note || '未记录接纳目标';
  const configuredEnd = record && record.start_minute + record.configured_minutes
    - (updateMinutes ? record.start_minute % updateMinutes : 0);
  const reasons = [
    record && `配置前瞻 ${record.configured_minutes} 分钟 · ${record.source === 'reference' ? '复用全时域参考计划' : '滚动求解'}`,
    updateMinutes && window && window.start % updateMinutes !== 0 && '设备指令到期，从实际末态重新规划。',
    record && configuredEnd != null && (record.storage_deadline_minute != null && record.end_minute > configuredEnd
      ? `为覆盖第 ${record.storage_deadline_minute} 分钟的储能电量目标，规划延长至第 ${record.end_minute} 分钟。`
      : record.end_minute === totalMinutes && record.end_minute < configuredEnd
        ? '剩余仿真时长短于配置前瞻，规划截至仿真结束。'
        : record.storage_deadline_minute != null && `常规前瞻已覆盖第 ${record.storage_deadline_minute} 分钟的储能电量目标。`),
    planningReason && `规划记录 · ${planningReason}`,
    admission?.reason && `接纳记录 · ${admission.reason}`,
  ].filter((reason): reason is string => Boolean(reason));
  return (
    <PlanningDecisionPanel
      id="single-planning"
      summary={window && `本轮执行区间 ${planningWindowLabel(window.start, record?.execution_end_minute ?? totalMinutes, updateMinutes)} · ${window.coverage} · 窗口起点为已完成第 ${window.start} 周期的状态`}
      status={window?.status}
      emptyLabel={u?.economic_proposals.length
        ? '当前位置未记录对应的滚动窗口。'
        : u ? '未记录经济规划候选。' : emptyLabel}
      decision={proposal || record?.admission_note ? decision : undefined}
      reasons={reasons}
      detailsLabel="规划见证与目标分配"
      detailsMode="inline"
      details={u && proposal && (
        <PlanningEvidence u={u} proposal={proposal} admission={admission} admissionNote={record?.admission_note} onSelect={onSelect} />
      )}
    />
  );
}

function PlanningEvidence({
  u,
  proposal,
  admission,
  admissionNote,
  onSelect,
}: {
  u: DisplayExecution;
  proposal: SingleEconomicProposal;
  admission?: DisplayExecution['target_admissions'][number];
  admissionNote?: string;
  onSelect: (minute: number) => void;
}) {
  const [selection, setSelection] = useState({
    start: proposal.start_step,
    period: 0,
  });
  const [resource, setResource] = useState(0);
  const witness = proposal.pq_witness;
  const tracking = admission?.plan?.tracking;
  const periods = proposal.result.time_minutes ?? [];
  const index = Math.min(
    selection.start === proposal.start_step ? selection.period : 0,
    Math.max(0, periods.length - 1),
  );
  const resources = u.domain.devices.resources;
  const resourceIndex = Math.min(resource, Math.max(0, resources.length - 1));
  const selectedResource = resources[resourceIndex];

  return (
    <>
        {proposal.result.solver_relative_gap != null && (
          <p>规划模型求解间隙 {(100 * proposal.result.solver_relative_gap).toPrecision(3)}%
            {proposal.result.solver_objective_cny != null && ` · 模型目标值 ${value(proposal.result.solver_objective_cny)} 元`}
            {proposal.result.solver_objective_mwh != null && ` · 模型购电量 ${value(proposal.result.solver_objective_mwh)} MWh`}
            {proposal.result.solver_lower_bound_cny != null && ` · 求解下界 ${value(proposal.result.solver_lower_bound_cny)} 元`}
          </p>
        )}
        <EvidenceTable label="实际状态继承与经济候选">
          <caption>实际状态继承与经济候选 · P / MW，Q / Mvar</caption>
          <thead>
            <tr>
              <th>资源</th>
              <th>窗口初态 P / Q</th>
              <th>过渡见证初态 P / Q</th>
              <th>经济候选 P / Q</th>
              <th>实际 / 见证初始电量（MWh）</th>
            </tr>
          </thead>
          <tbody>
            {resources.map((device, i) => (
              <tr key={device.resource_id}>
                <th scope="row">{device.resource_id}</th>
                <td>
                  {value(proposal.initial.p_mw[i])} /{' '}
                  {value(proposal.initial.q_mvar[i])}
                </td>
                <td>
                  {value(witness?.inputs.initial.p_mw[i])} /{' '}
                  {value(witness?.inputs.initial.q_mvar[i])}
                </td>
                <td>
                  {value(proposal.command?.p_mw[i])} /{' '}
                  {value(proposal.command?.q_mvar[i])}
                </td>
                <td>
                  {device.kind === 'storage'
                    ? `${value(storageEnergy(proposal.initial, device.resource_id))} / ${value(storageEnergy(witness?.inputs.initial, device.resource_id))}`
                    : '不适用'}
                </td>
              </tr>
            ))}
          </tbody>
        </EvidenceTable>
        <label>
          计划区间
          <select
            aria-label="选择名义过渡区间"
            value={periods.length ? index : ''}
            disabled={!periods.length}
            onChange={(event) => setSelection({ start: proposal.start_step, period: Number(event.target.value) })}
          >
            {!periods.length && <option value="">未记录</option>}
            {periods.map((minute, i) => <option key={minute} value={i}>第 {minute} 分钟起</option>)}
          </select>
        </label>
        <EvidenceTable label="分设备计划端点">
          <thead>
            <tr><th>设备</th><th>计划 P / MW</th><th>计划 Q / Mvar</th><th>期末电量 / MWh</th></tr>
          </thead>
          <tbody>
            {resources.map(({ resource_id: key, kind }) => (
              <tr key={key}>
                <th scope="row">{key}</th>
                <td>{value(proposal.result.resource_p_mw?.[key]?.[index])}</td>
                <td>{value(proposal.result.resource_q_mvar?.[key]?.[index])}</td>
                <td>{kind === 'storage'
                  ? value(proposal.result.storage_energy_by_id_mwh?.[key]?.[index + 1] ?? proposal.result.storage_energy_mwh?.[index + 1])
                  : '不适用'}</td>
              </tr>
            ))}
          </tbody>
        </EvidenceTable>
        {witness ? (
          <>
            <p>
              {witness.inputs.version && `${witness.inputs.version} · `}规划覆盖{' '}
              {witness.inputs.p_ceiling_mw.length - 1}{' '}
              分钟，
              {witness.inputs.planning_steps} 个计划区间。本区间前{' '}
              {witness.commands[index].length}{' '}
              个一分钟子步构造联合过渡，其后保持计划端点。 爬坡 /
              整定构造利用系数 {witness.inputs.ramp_utilization} /{' '}
              {witness.inputs.settling_utilization}。
            </p>
            <div className={styles.fields}>
              <label>
                资源
                <select
                  aria-label="选择见证资源"
                  value={selectedResource ? resourceIndex : ''}
                  disabled={!selectedResource}
                  onChange={(event) => setResource(Number(event.target.value))}
                >
                  {!selectedResource && <option value="">无设备</option>}
                  {resources.map((device, i) => (
                    <option key={device.resource_id} value={i}>
                      {device.resource_id}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <EvidenceTable label="联合 P/Q 名义过渡见证">
              <caption>联合 P/Q 名义过渡见证与对应时刻执行记录</caption>
              <thead>
                <tr>
                  <th>完成分钟</th>
                  <th>名义命令 P / Q</th>
                  <th>命令起点 / 末态有功上限</th>
                  <th>实际命令 P / Q</th>
                  <th>实际末态 P / Q</th>
                </tr>
              </thead>
              <tbody>
                {witness.commands[index].map((command, j) => {
                  const offset = periods[index] - periods[0] + j;
                  const k = (witness.inputs.start_step ?? 0) + offset;
                  const actual = u.steps[k];
                  return (
                    <tr key={j}>
                      <th scope="row">
                        <button
                          type="button"
                          onClick={() => onSelect(k + 1)}
                          disabled={!actual}
                        >
                          {k + 1}
                        </button>
                      </th>
                      <td>
                        {value(command.p_mw[resourceIndex])} /{' '}
                        {value(command.q_mvar[resourceIndex])}
                      </td>
                      <td>
                        {value(
                          witness.inputs.p_ceiling_mw[offset]?.[resourceIndex],
                        )}{' '}
                        /{' '}
                        {value(
                          witness.inputs.p_ceiling_mw[offset + 1]?.[
                            resourceIndex
                          ],
                        )}
                      </td>
                      <td>
                        {value(actual?.command.p_mw[resourceIndex])} /{' '}
                        {value(actual?.command.q_mvar[resourceIndex])}
                      </td>
                      <td>
                        {value(actual?.after.p_mw[resourceIndex])} /{' '}
                        {value(actual?.after.q_mvar[resourceIndex])}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </EvidenceTable>
            <p>
              区间计划端点 P / Q：
              {value(witness.endpoints[index].p_mw[resourceIndex])} MW /{' '}
              {value(witness.endpoints[index].q_mvar[resourceIndex])}{' '}
              Mvar。
              {selectedResource?.kind === 'storage' && (
                <>期末电量 {value(proposal.result.storage_energy_by_id_mwh?.[selectedResource.resource_id]?.[index + 1]
                  ?? proposal.result.storage_energy_mwh?.[index + 1])} MWh。</>
              )}{' '}
              名义过渡与实际反馈执行分别记录；未来区间的实际状态可能已受后续滚动规划影响，不能将两者视为同一轨迹。
            </p>
          </>
        ) : (
          <p>本次候选未记录联合 P/Q 过渡见证。</p>
        )}
        <section className={styles.subsection}>
          <h3>本窗口后台校核及求解质量</h3>
          {proposal.result.solver_stop_reason && (
            <p>求解停止原因 <code>{proposal.result.solver_stop_reason}</code></p>
          )}
          <div className={styles.assumptions}>
            <EvidenceTable label="本窗口后台校核">
              <thead>
                <tr>
                  <th>检查</th>
                  <th>后台状态</th>
                  <th>记录</th>
                </tr>
              </thead>
              <tbody>
                {proposal.result.checks?.map((check, i) => (
                  <tr key={i}>
                    <th scope="row">{check.code}</th>
                    <td>{check.status}</td>
                    <td className={styles.tableText}>
                      {check.reason} · {String(check.actual ?? '未记录')} /{' '}
                      {String(check.limit ?? '未记录')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </EvidenceTable>
            {(proposal.result.optimization_quality ?? []).map((quality, i) => (
              <p key={i}>
                求解 {i + 1}：{quality.status}；
                {quality.attempts
                  .map(
                    (attempt) =>
                      `${attempt.budget_seconds}s / ${attempt.solver_status} / 相对间隙 ${value(attempt.relative_gap)}`,
                  )
                  .join('；')}
              </p>
            ))}
            {proposal.result.ac_recovery && (
              <p>
                AC 恢复：{proposal.result.ac_recovery.outcome}
                ；原经济目标最优性：
                {proposal.result.ac_recovery.original_optimality}。
              </p>
            )}
          </div>
        </section>
        <h3 className={styles.subheading}>目标请求与分配选择</h3>
        {admission ? (
          <>
            <dl className={`${styles.facts} ${styles.planMetrics}`}>
              <div>
                <dt>原请求 P / Q</dt>
                <dd>
                  {value(admission.requested_p_mw)} MW /{' '}
                  {value(admission.requested_q_mvar)} Mvar
                </dd>
              </div>
              <div>
                <dt>接纳 P / Q</dt>
                <dd>
                  {value(tracking?.target_p_mw)} MW /{' '}
                  {value(tracking?.target_q_mvar)} Mvar
                </dd>
              </div>
              <div>
                <dt>原响应期限</dt>
                <dd>D={tracking?.deadline_step ?? '未承诺'}</dd>
              </div>
              <div>
                <dt>有限保证终点</dt>
                <dd>G={tracking?.guaranteed_until_step ?? '未承诺'}</dd>
              </div>
            </dl>
            <EvidenceTable label="同一接纳目标的分配构造">
              <caption>
                同一接纳目标的分配构造 · 干预量优先，其次比较同口径预测费用
              </caption>
              <thead>
                <tr>
                  <th>构造</th>
                  <th>后台认证</th>
                  <th>指令干预量</th>
                  <th>预测费用 / 元</th>
                  <th>采用 / 原因</th>
                </tr>
              </thead>
              <tbody>
                {(tracking?.allocation_trials ?? []).map((trial) => (
                  <tr key={trial.construction}>
                    <th scope="row">{trial.construction}</th>
                    <td>{trial.status === 'certified' ? '获证' : '未获证'}</td>
                    <td>{value(trial.intervention, 9)}</td>
                    <td>{value(trial.economic_cost_cny, 3)}</td>
                    <td className={styles.tableText}>
                      {trial.construction === tracking?.construction
                        ? '采用'
                        : trial.reason || '其他获证候选'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </EvidenceTable>
            <section className={styles.subsection}>
              <h3>原请求与替代目标的搜索记录</h3>
              <div className={styles.assumptions}>
                <EvidenceTable label="原请求与替代目标的搜索记录">
                  <thead>
                    <tr>
                      <th>序号</th>
                      <th>尝试 P / Q</th>
                      <th>后台结果</th>
                      <th>预测费用 / 元</th>
                      <th>采用 / 原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    {admission.attempted_targets?.map((target, i) => (
                      <tr key={i}>
                        <th scope="row">{i}</th>
                        <td>
                          {value(target[0])} / {value(target[1])}
                        </td>
                        <td>{admission.candidate_outcomes?.[i]}</td>
                        <td>
                          {value(
                            admission.candidate_economic_costs_cny?.[i],
                            3,
                          )}
                        </td>
                        <td className={styles.tableText}>
                          {admission.selected_candidate === i
                            ? '采用'
                            : admission.candidate_reasons?.[i] || '—'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </EvidenceTable>
              </div>
            </section>
            <p>
              费用评价口径：{admission.economic_scope}
              ；仅对应获证候选的预测比较，不代表实际费用或全局最低费用。
            </p>
          </>
        ) : (
          <p>{admissionNote || '该窗口未记录目标接纳。'}</p>
        )}
        {tracking && (
          <section className={styles.subsection}>
            <h3>首周期共享反馈分配</h3>
            <div className={styles.assumptions}>
              <EvidenceTable label="首周期共享反馈分配">
                <thead>
                  <tr>
                    <th>资源</th>
                    <th>P 参与权重</th>
                    <th>Q 参与权重</th>
                    <th>基准 P / Q</th>
                  </tr>
                </thead>
                <tbody>
                  {resources.map((device, i) => {
                    const policy = tracking.policies[0];
                    return (
                      <tr key={device.resource_id}>
                        <th scope="row">{device.resource_id}</th>
                        <td>
                          {value(
                            policy?.p_participation?.[i] ??
                              (policy?.p_regulator === i ? 1 : 0),
                          )}
                        </td>
                        <td>
                          {value(
                            policy?.q_participation?.[i] ??
                              (policy?.q_regulator === i ? 1 : 0),
                          )}
                        </td>
                        <td>
                          {value(policy?.base.p_mw[i])} /{' '}
                          {value(policy?.base.q_mvar[i])}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </EvidenceTable>
              <p>
                认证状态盒与指令策略按各自绝对周期位置保存；完整记录仍可导出。
              </p>
            </div>
          </section>
        )}
        <p>
          {[u.domain.energy_task, ...(u.domain.additional_energy_tasks ?? [])].flatMap((task) =>
            task ? [`${task.resource_id ?? '储能'} · 第 ${task.deadline_step} 分钟 · ${interval(task.energy_mwh)} MWh`] : [],
          ).join(' / ') || '未设置期末任务'}
        </p>
    </>
  );
}

import type { SingleExecution } from '../../shared/api/generated/single-execution';
import { codedRegionText } from '../../shared/lib/coded-region-display';
import { EvidenceTable, panelClassName } from '../../shared/ui/result-panel';
import panel from '../../shared/ui/result-panel.module.css';
import { hardTaskGuaranteeLabels, hardTaskOutcomeLabels } from './presentation';

type Props = {
  execution?: SingleExecution | null;
  emptyLabel?: string;
};

export function SingleExecutionPanel({
  execution,
  emptyLabel = '未记录执行反馈。',
}: Props) {
  return (
    <section
      className={panelClassName}
      aria-label="单微电网执行反馈"
    >
      <h2 className={panel.title}>单微电网执行反馈</h2>
      <div className={panel.disclosureBody}>
        {execution ? (
          <SingleExecutionFeedback execution={execution} />
        ) : (
          <p>{emptyLabel}</p>
        )}
      </div>
    </section>
  );
}

function SingleExecutionFeedback({ execution: e }: { execution: SingleExecution }) {
  const u = e.unified;
  const hardTask = u?.hard_task;
  const steps = u?.steps ?? [];
  const admissions = u?.target_admissions ?? [];
  const accepted = admissions.filter((a) => a.plan != null);
  const rejected = admissions.filter((a) => a.plan == null);
  const adjusted = accepted.filter((a) => {
    const t = a.plan?.tracking;
    return (
      a.origin === 'economic' &&
      t != null &&
      (t.target_p_mw !== a.requested_p_mw ||
        t.target_q_mvar !== a.requested_q_mvar)
    );
  }).length;
  const economic = steps.filter((s) => s.disposition === 'economic').length;
  const retained = steps.filter(
    (s) => s.disposition === 'retained_feedback',
  ).length;
  const renewals = admissions.filter((a) => a.origin === 'retained').length;
  const failedPlanning = (u?.economic_proposals ?? []).filter(
    (p) => p.command == null,
  ).length;
  const backup = steps.filter((s) => s.disposition === 'backup').length;
  const terminal = steps.filter((s) => s.disposition === 'terminal').length;
  const allocationTrials = accepted.flatMap(
    (a) => a.plan?.tracking?.allocation_trials ?? [],
  );
  const sharedFeedback = steps.filter((s) => {
    const p = u?.plans?.[s.plan_index]?.tracking?.policies?.[s.plan_offset];
    return (
      p != null &&
      [p.p_participation, p.q_participation].some(
        (weights) => (weights ?? []).filter((w) => w > 0).length > 1,
      )
    );
  }).length;
  const filtered = steps.filter(
    (s) =>
      s.disposition === 'economic' &&
      s.proposed_command != null &&
      (s.command.p_mw.some((p, i) => p !== s.proposed_command?.p_mw[i]) ||
        s.command.q_mvar.some((q, i) => q !== s.proposed_command?.q_mvar[i])),
  ).length;
  const percent = (value?: number) =>
    value == null ? '未记录' : `${(value * 100).toFixed(2)}%`;
  return (
    <>
      <p>
        已完成 {e.completed_minutes ?? '未记录'} / {e.total_minutes} 分钟。
        {e.reason && codedRegionText(e.reason)}
      </p>
      {u ? (
        <>
          <EvidenceTable label="单微网执行评价" wrapText>
            <thead>
              <tr>
                <th>评价项目</th>
                <th>本次结论</th>
                <th>适用范围</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <th scope="row">硬任务续接保证</th>
                <td>
                  {(hardTask && hardTaskGuaranteeLabels[hardTask.guarantee]) ??
                    '未记录'}
                </td>
                <td className={panel.tableText}>
                  {(hardTask && hardTaskOutcomeLabels[hardTask.outcome]) ??
                    '未记录'}
                  {hardTask?.reason && (
                    <p>{codedRegionText(hardTask.reason)}</p>
                  )}
                  {u.domain.energy_task
                    ? [u.domain.energy_task, ...(u.domain.additional_energy_tasks ?? [])].map((task) =>
                        ` · ${task.resource_id ?? '储能'}，第 ${task.deadline_step} 分钟 [${task.energy_mwh.low}, ${task.energy_mwh.high}] MWh`).join('')
                    : ''}
                </td>
              </tr>
              <tr>
                <th scope="row">目标接纳认证</th>
                <td>
                  {u.target_admission_status === 'passed'
                    ? '通过'
                    : u.target_admission_status === 'rejected'
                      ? '存在未接纳目标'
                      : u.target_admission_status === 'not_applicable' ? '不适用' : '接纳证据不完整'}
                </td>
                <td className={panel.tableText}>
                  {u.domain.storage_plan_scope
                    ? `已记录 ${admissions.length} 次接纳判定，通过 ${accepted.length} 次，拒绝 ${rejected.length} 次`
                    : `接纳 ${accepted.length} / ${admissions.length} 个，拒绝 ${rejected.length} 个`}；接纳前调整内部目标 {adjusted} 个
                  ；其中原目标续接认证 {renewals} 个
                </td>
              </tr>
              <tr>
                <th scope="row">安全与备用续接</th>
                <td>
                  {u.status === 'passed'
                    ? '通过'
                    : u.status === 'assumption_violated'
                      ? '声明条件已失效'
                      : '未取得证书'}
                </td>
                <td className={panel.tableText}>
                  {u.domain.finite_backup
                    ? `有限时段备用初始方案${u.plans?.length ? '已获证' : '未获证'}，校核范围至第 ${u.requested_steps} 分钟末（本次仿真结束）`
                    : '声明模型与扰动包络内的准静态安全'}
                </td>
              </tr>
              <tr>
                <th scope="row">PCC 期限后跟踪</th>
                <td>
                  {u.tracking_status === 'passed'
                    ? '通过'
                    : u.tracking_status === 'violated'
                      ? '未通过'
                      : u.tracking_status === 'not_applicable' ? '不适用' : '尚无到期证据'}
                </td>
                <td className={panel.tableText}>
                  {u.domain.finite_purchase_dispatch
                    ? '本次执行有限购电计划。'
                    : `已执行周期末，有功 ±${u.domain.p_band_mw} MW、无功 ±${u.domain.q_band_mvar} Mvar`}
                </td>
              </tr>
            </tbody>
          </EvidenceTable>
          <p>
            经济策略执行 {economic} 次（其中安全过滤 {filtered} 次），备用续接{' '}
            {backup} 次，原目标反馈续接 {retained} 次，安全终态保持 {terminal}{' '}
            次。
          </p>
          {!u.domain.finite_purchase_dispatch && (
            <p>
              原目标优先；同目标获证候选先比较指令干预量，再比较预测成本。
              已接纳目标中记录分配试验 {allocationTrials.length}{' '}
              次，多资源反馈执行 {sharedFeedback} 次。
              有限构造未获证不等于物理不可达。
            </p>
          )}
          <section className={panel.subsection}>
            <h3>保证前提与反馈证据</h3>
            <div className={panel.assumptions}>
              <p>
                固定拓扑及控制权限，实际负荷和风光可用量留在声明包络内，设备响应符合所声明模型。目标接纳前联合认证反馈策略、期限可达性和安全续接；未接纳时继续原有尾部。
              </p>
              <p>
                跟踪证书覆盖到本次记录的接纳终点；取得硬任务联合证书时，续接同时保障原期限任务。{u.domain.storage_plan_scope
                  ? '储能分钟计划单独核对电量事件，有外部 PCC 目标时须另取得接纳证书。仅已承诺且到期的周期参加跟踪评价。'
                  : u.domain.replan_on_command_release
                  ? '设备指令交还后，从实际状态重新规划并核对目标。仅已承诺且到期的周期参加跟踪评价。'
                  : '更新失败仍按原目标与期限评价，不删除到期周期。'}外部固定目标不被改写。
                经济规划不可用时，可重新认证原目标的有限反馈窗口；认证失败则执行原安全尾部。
              </p>
              <p>
                安全保证不自动代表经济目标跟踪通过。周期末跟踪结果与周期内连续跟踪分别评价。
              </p>
              <p>
                负荷相对误差 {percent(u.domain.research.load_relative_error)}
                ，风电与光伏预测扣减分别为装机的{' '}
                {percent(u.domain.research.wind_nameplate_error)} 和{' '}
                {percent(u.domain.research.pv_nameplate_error)}
                。显式固定包络输入以记录的逐节点边界为准。
              </p>
              <p>
                {u.domain.finite_backup
                  ? '逐分钟核对储能电量、设备响应和网络限值。续接保证截至所选时段末。'
                  : `末段预测包络持续有效，固定备用策略的恢复搜索上限为 ${u.domain.research.backup_maximum_steps} 个周期。`}
                设备周期末收敛分辨率 {u.domain.research.settling_resolution} MW/Mvar。
              </p>
              <p>
                已记录 {u.economic_proposals?.length ?? 0}{' '}
                次从实际状态发起的经济规划，其中 {failedPlanning}{' '}
                次未取得可执行方案；
                {u.plans?.length ?? 0}{' '}
                份采用证书。原目标续接不计作经济规划成功。
              </p>
              {admissions.length > 0 && (
                <section className={panel.subsection}>
                  <h3>目标接纳与保证时段</h3>
                  <div className={panel.assumptions}>
                    <EvidenceTable label="目标接纳与保证时段">
                      <thead>
                        <tr>
                          <th>起止分钟</th>
                          <th>来源</th>
                          <th>请求 P / Q</th>
                          <th>接纳 P / Q</th>
                          <th>期限</th>
                          <th>分配认证</th>
                        </tr>
                      </thead>
                      <tbody>
                        {admissions.map((a) => {
                          const t = a.plan?.tracking;
                          return (
                            <tr key={a.start_step}>
                              <th scope="row">
                                {a.start_step} — {a.end_step}
                              </th>
                              <td>
                                {a.origin === 'external'
                                  ? '外部固定'
                                  : a.origin === 'retained'
                                    ? '原目标续接'
                                    : '内部规划'}
                              </td>
                              <td>
                                {a.requested_p_mw.toFixed(4)} /{' '}
                                {a.requested_q_mvar.toFixed(4)}
                              </td>
                              <td className={panel.tableText}>
                                {t
                                  ? `${t.target_p_mw.toFixed(4)} / ${t.target_q_mvar.toFixed(4)}`
                                  : `未接纳：${a.reason}`}
                              </td>
                              <td>{t?.deadline_step ?? '未承诺'}</td>
                              <td className={panel.tableText}>
                                {t
                                  ? `候选 ${t.construction}；${t.allocation_trials?.filter((x) => x.status === 'certified').length ?? 0} 个获证`
                                  : '构造未获证'}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </EvidenceTable>
                    <p>
                      功率单位 MW /
                      Mvar；保证截止至记录的终点分钟，原始请求与接纳目标分别保存。
                    </p>
                  </div>
                </section>
              )}
            </div>
          </section>
        </>
      ) : (
        <p>参考规划未通过执行前检查，尚未启动统一算法执行。</p>
      )}
      <p>
        执行从声明初态开始，启动前过渡未评估；后续规划继承已完成的 P/Q
        和储能能量。实际执行费用见“证据与结论”。
      </p>
    </>
  );
}

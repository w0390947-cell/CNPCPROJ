import { ClusterStartupDetails } from './startup-details';
import { EvidenceSection } from './evidence-section';
import type { ClusterExecution } from '@/shared/api/generated/cluster-execution';
import { DynamicTrackingDetails } from './dynamic-tracking';
import { planTimeLabel } from './presentation';
import { ReserveDetails } from './reserve-details';
import { executionDisplayText } from '../../shared/lib/execution-display-text';
import styles from './style.module.css';
import { EvidenceTable, ResultPanel } from '../../shared/ui/result-panel';
import panel from '../../shared/ui/result-panel.module.css';

export function ClusterExecutionPanel({
  execution,
  hasResult,
  emptyLabel = '运行仿真后显示执行校核结果。',
}: {
  execution?: ClusterExecution | null;
  hasResult: boolean;
  emptyLabel?: string;
}) {
  return (
    <ResultPanel title="执行校核" label="集群执行校核">
      {execution ? (
        <ExecutionEvidence
          execution={execution}
          includeChapterDetails={false}
        />
      ) : (
        <p>
          {hasResult
            ? '本次结果未记录执行校核证据，不能确认执行是否通过。'
            : emptyLabel}
        </p>
      )}
    </ResultPanel>
  );
}

export function ExecutionEvidence({
  execution,
  includeChapterDetails = true,
  collapsible = false,
}: {
  execution: ClusterExecution;
  includeChapterDetails?: boolean;
  collapsible?: boolean;
}) {
  const restorations = [
    ...execution.stages
      .filter((s) => s.stage === 'day_ahead')
      .flatMap((s) =>
        (s.regions ?? []).flatMap((r) =>
          r.ac_recovery
            ? [{ scope: `日前 ${r.region}`, evidence: r.ac_recovery }]
            : [],
        ),
      ),
    ...(execution.rolling_updates ?? []).flatMap((w) =>
      Object.entries(w.ac_recovery ?? {}).map(([region, evidence]) => ({
        scope: `第 ${w.start_minute} 分钟 ${region}`,
        evidence,
      })),
    ),
  ];
  return (
    <div
      className={
        includeChapterDetails
          ? styles.execution
          : `${styles.execution} ${styles.embeddedExecution}`
      }
      aria-label="自动执行校核"
    >
      {includeChapterDetails && (
        <h3 className={panel.subheading}>自动执行校核</h3>
      )}
      {!!restorations.length && (
        <EvidenceSection
          className={panel.subsection}
          collapsible={collapsible}
          title={`AC 可行性恢复（${restorations.length} 条）`}
        >
          <p>
            恢复保留原硬约束。物理可行性与经济最优性分别评价；实际采用仍须通过集群联合及连续安全认证。
          </p>
          {restorations.map(({ scope, evidence }) => (
            <p key={scope}>
              {scope}：
              {evidence.outcome !== 'certified'
                ? '未取得认证恢复计划'
                : evidence.original_optimality === 'proven'
                  ? '恢复计划通过，原目标达到规定精度'
                  : '可行恢复计划通过；原经济目标最优性未证明'}
              。
            </p>
          ))}
        </EvidenceSection>
      )}
      {execution.safety && (
        <EvidenceSection
          className={panel.subsection}
          collapsible={collapsible}
          title={`连续安全与认证后备（${execution.safety.steps?.length ?? 0} 个已执行区间）`}
        >
          <p>
            同时检查区域不倒送、电压、支路容量、设备与电量边界，以及集群受电上限和功率因数。每个获采用动作保留一条认证后续控制路径。
          </p>
          <p>
            经济动作{' '}
            {execution.safety.steps?.filter((s) => s.source === 'economic')
              .length ?? 0}{' '}
            个；后备或终端动作{' '}
            {execution.safety.steps?.filter(
              (s) => s.source === 'backup' || s.source === 'terminal',
            ).length ?? 0}{' '}
            个。后备可以偏离经济目标，安全结论与经济跟踪分开记录。
          </p>
          <p>
            {executionDisplayText(execution.safety.domain.policy?.source)}{' '}
            保证还要求输入始终位于记录的范围内，且末个声明包络持续有效。
          </p>
          {execution.safety.failure && (
            <p>未获证明或停止原因：{execution.safety.failure}</p>
          )}
        </EvidenceSection>
      )}
      <ol>
        {execution.stages.map((stage) => (
          <li key={stage.stage} data-status={stage.status}>
            <span>
              {
                {
                  day_ahead: '日前计划落实',
                  intraday: '日内更新',
                  minute: '分钟级响应',
                }[stage.stage]
              }
            </span>
            <b>
              {
                {
                  passed: '通过',
                  violated: '未通过',
                  unknown: '无法确认',
                  not_computed: '未执行',
                }[stage.status]
              }
            </b>
          </li>
        ))}
      </ol>
      <p>
        一次仿真依次执行以上阶段；中止或缺少证据时保留实际状态。具体偏差与约束见运行结论。
      </p>
      {includeChapterDetails && !!execution.rolling_updates?.length && (
        <>
          <p>
            自动滚动更新，{execution.algorithm_version === 'fleet-joint-interval-v1' ? '含经济动作' : '已采用'}{' '}
            {execution.rolling_updates.filter((row) => row.adopted).length}{' '}
            个窗口 · 每 {execution.policy.update_minutes ?? '未记录'} 分钟更新 ·
            向前规划{' '}
            {execution.policy.horizon_minutes == null
              ? '未记录'
              : execution.policy.horizon_minutes / 60}{' '}
            小时
          </p>
          {execution.rolling_updates
            .filter((row) => row.reason)
            .map((row) => (
              <p key={row.start_minute}>
                {Math.floor(row.start_minute / 60)
                  .toString()
                  .padStart(2, '0')}
                :{(row.start_minute % 60).toString().padStart(2, '0')} ·{' '}
                {row.reason}
              </p>
            ))}
        </>
      )}
      <p>{executionDisplayText(execution.policy.source)}</p>
      {execution.safety?.failure && <p>{execution.safety.failure}</p>}
      {execution.safety?.domain.regions.map(region => region.startup && (
        <ClusterStartupDetails key={region.region} name={region.region} initial={region.initial}
          devices={region.devices} startup={region.startup} />
      ))}
      {execution.policy.reactive_planning && (
        <EvidenceSection
          className={panel.subsection}
          collapsible={collapsible}
          title="无功计划余量与动态跟踪"
        >
          <p>
            日内计划预留{' '}
            {100 * (execution.policy.reactive_planning.reserve_fraction ?? 0)}%
            的无功能力，并依据已执行设备状态约束计划过渡。分钟控制在设备权限和
            AC 安全条件内修正实际无功偏差；响应期限及跟踪限值仍独立校核。
          </p>
          <p>
            {executionDisplayText(execution.policy.reactive_planning.source)}
          </p>
        </EvidenceSection>
      )}
      {execution.stages
        .filter((stage) => stage.reason)
        .map((stage) => (
          <p key={stage.stage}>{stage.reason}</p>
        ))}
      {includeChapterDetails && (
        <>
          <EvidenceSection
            className={panel.subsection}
            collapsible={collapsible}
            title={`滚动窗口记录（${execution.rolling_updates?.length ?? 0} 条）`}
          >
            {execution.rolling_updates?.length ? (
              <div className={panel.assumptions}>
                <EvidenceTable label="自动滚动更新执行记录">
                  <caption>窗口采用与执行反馈；未记录反馈不视为已完成</caption>
                  <thead>
                    <tr>
                      <th>仿真时段</th>
                      <th>规划截至</th>
                      <th>窗口校核</th>
                      <th>计划采用</th>
                      <th>执行反馈</th>
                      <th>ADMM 迭代</th>
                      <th>说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    {execution.rolling_updates.map((row) => (
                      <tr key={row.start_minute}>
                        <td>
                          {planTimeLabel(row.start_minute / 60)}—
                          {planTimeLabel(row.end_minute / 60)}
                        </td>
                        <td>{planTimeLabel(row.horizon_end_minute / 60)}</td>
                        <td>
                          {
                            {
                              passed: '通过',
                              violated: '未通过',
                              unknown: '无法确认',
                              not_computed: '未执行',
                            }[row.status]
                          }
                        </td>
                        <td>
                          {row.adopted === true
                            ? '已采用'
                            : row.continuation_available
                              ? '采用认证后备'
                              : row.adopted === false
                                ? '未采用'
                                : '未记录'}
                        </td>
                        <td>
                          {Object.keys(row.actual_end_energy_mwh ?? {}).length
                            ? '已记录'
                            : '未记录'}
                        </td>
                        <td>{row.admm_iterations ?? '未记录'}</td>
                        <td>{row.reason || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </EvidenceTable>
              </div>
            ) : (
              <p>本次结果未记录滚动窗口和实际执行覆盖。</p>
            )}
          </EvidenceSection>
          <DynamicTrackingDetails
            collapsible={collapsible}
            regions={
              execution.stages.find((stage) => stage.stage === 'minute')
                ?.regions ?? []
            }
            policy={execution.policy.dynamic_tracking}
          />
          <ReserveDetails execution={execution} collapsible={collapsible} />
        </>
      )}
    </div>
  );
}

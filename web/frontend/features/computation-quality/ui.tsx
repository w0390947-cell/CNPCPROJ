import { EvidenceTable, panelClassName } from '../../shared/ui/result-panel';
import panel from '../../shared/ui/result-panel.module.css';
import type { ClusterExecution } from '@/shared/api/generated/cluster-execution';
import type { ACRecoveryEvidence } from '@/shared/api/generated/cluster-execution';
import type {
  ComputationQualityReport,
  OptimizationQuality,
} from '@/shared/api/generated/computation-quality';

const statusLabels = {
  satisfied: '达到规定精度',
  budget_exhausted: '预算耗尽，尚未达到规定精度',
  infeasible: '求解器报告不可行',
  stopped: '停止，未确认达到规定精度',
};

type QualityDetailsProps = {
  quality: ComputationQualityReport;
  execution?: ClusterExecution | null;
  mode?: 'single' | 'cluster';
};

export function OptimizationQualityTable({
  quality,
  execution,
  mode = 'cluster',
}: QualityDetailsProps) {
  const rows: Array<{
    scope: string;
    records: OptimizationQuality[];
    recovery?: ACRecoveryEvidence | null;
  }> = [
    ...Object.entries(quality.reference_optimizations ?? {}).filter(([scope]) => scope !== 'baseline').map(
      ([scope, records]) => ({
        scope: mode === 'single' ? '单微网优化' : '集中式参考',
        records,
        recovery: quality.reference_ac_recovery?.[scope],
      }),
    ),
    ...Object.entries(quality.rolling_optimizations ?? {}).map(([minute, record]) => ({
      scope: `第 ${minute} 分钟滚动规划`,
      records: [record],
    })),
    ...(execution?.stages
      .filter((s) => s.stage === 'day_ahead')
      .flatMap((s) =>
        (s.regions ?? []).map((r) => ({
          scope: `日前 ${r.region}`,
          records: r.optimization_quality ?? [],
          recovery: r.ac_recovery,
        })),
      ) ?? []),
    ...(execution?.rolling_updates?.flatMap((w) =>
      Object.entries(w.optimization_quality ?? {}).map(([region, records]) => ({
        scope: `第 ${w.start_minute} 分钟 ${region}`,
        records,
        recovery: w.ac_recovery?.[region],
      })),
    ) ?? []),
  ];
  const recordedRows = rows.filter(
    ({ records, recovery }) => records.length || recovery,
  );
  return (
    <EvidenceTable label="优化求解记录" wrapText>
      <thead>
        <tr>
          <th>计算范围</th>
          <th>最终质量</th>
          <th>各次求解记录</th>
        </tr>
      </thead>
      <tbody>
        {!recordedRows.length && (
          <tr>
            <td colSpan={3}>未记录优化求解明细。</td>
          </tr>
        )}
        {recordedRows.map(({ scope, records, recovery }) => (
          <tr key={scope}>
            <th scope="row">{scope}</th>
            <td>
              {recovery
                ? recovery.outcome !== 'certified'
                  ? 'AC 恢复未获认证'
                  : recovery.original_optimality === 'proven'
                    ? 'AC 恢复通过，原目标达到规定精度'
                    : 'AC 可行恢复通过；原经济目标最优性未证明'
                : statusLabels[records.at(-1)!.status]}
            </td>
            <td>
              {recovery?.attempts?.map((attempt, index) => (
                <div key={`ac-${index}`}>
                  {attempt.phase === 'physical_feasibility'
                    ? '物理可行性恢复'
                    : '原目标改进'}
                  ：{attempt.certified ? '认证通过' : '未获认证'}；
                  {attempt.solver_status}；
                  {attempt.elapsed_seconds.toPrecision(3)} 秒
                  {recovery.selected_attempt === index + 1
                    ? '（保留候选）'
                    : ''}
                  。
                  {attempt.phase === 'physical_feasibility' &&
                    '此阶段的求解间隙不代表经济最优性。'}
                </div>
              ))}
              {records.map((record, index) => (
                <div key={index}>
                  模型求解 {index + 1}：
                  {record.attempts
                    .map(
                      (a, i) =>
                        [
                          `${a.budget_seconds} 秒`,
                          a.solver_status,
                          a.feasible ? '有可用方案' : '无可用方案',
                          ...(a.budget_exhausted ? ['本级规划预算耗尽'] : []),
                          `间隙 ${a.relative_gap == null ? '未记录' : `${(a.relative_gap * 100).toPrecision(3)}%`}`,
                          ...(a.model_lower_bound_cny == null ? [] : [`下界 ${a.model_lower_bound_cny.toFixed(2)} 元`]),
                          ...(a.objective_mwh == null ? [] : [`模型购电量 ${a.objective_mwh.toFixed(6)} MWh`]),
                          ...(a.model_lower_bound_mwh == null ? [] : [`购电量下界 ${a.model_lower_bound_mwh.toFixed(6)} MWh`]),
                          ...(a.forecast_purchased_mwh == null ? [] : [`交流复核估算 ${a.forecast_purchased_mwh.toFixed(6)} MWh`]),
                          ...(a.secondary_status == null ? [] : [{
                            accepted: '采用费用择优方案',
                            rejected: '保留购电量优先方案',
                            no_time: '余下预算不足以完成费用择优',
                          }[a.secondary_status]]),
                        ].join(' / ') + (i + 1 === record.selected_attempt && a.feasible ? '（保留）' : ''),
                    )
                    .join('；')}
                  {record.attempts.filter((attempt) => attempt.reason).map((attempt) => (
                    <div key={attempt.budget_seconds}>{attempt.budget_seconds} 秒 · {attempt.reason}</div>
                  ))}
                </div>
              ))}
            </td>
          </tr>
        ))}
      </tbody>
    </EvidenceTable>
  );
}

export function ComputationQualityDetails({
  quality,
  execution,
  mode = 'cluster',
  emptyLabel = '未记录求解质量。',
  historical,
}: Omit<QualityDetailsProps, 'quality'> & {
  quality?: ComputationQualityReport | null;
  emptyLabel?: string;
  historical?: {
    budgetSeconds: number;
    optimized?: { status?: string | number | null; relative_gap?: number | null; model_lower_bound_cny?: number | null };
  };
}) {
  const gap = quality?.policy?.relative_gap;
  const budgets = quality?.policy?.solve_seconds;
  const iterations = quality?.policy?.admm_iterations;
  const coordination = [
    { scope: '日前协调', records: quality?.reference_coordination ?? [] },
    ...(execution?.rolling_updates?.map((w) => ({
      scope: `第 ${w.start_minute} 分钟协调`,
      records: w.coordination_quality ?? [],
    })) ?? []),
  ].filter(({ records }) => records.length);
  return (
    <section
      className={panelClassName}
      aria-label={mode === 'single' ? '单微网求解质量' : '集群求解质量'}
    >
      <div aria-label="求解质量与计算预算">
        <h2 className={panel.title}>求解质量与计算预算</h2>
        <div className={panel.disclosureBody}>
          {quality ? (
            <>
              <dl
                className={`${panel.facts} ${panel.planMetrics} ${panel.compactFacts}`}
              >
                <div>
                  <dt>相对最优性差距要求</dt>
                  <dd>
                    {gap == null ? '未记录' : `≤ ${(gap * 100).toFixed(2)}%`}
                  </dd>
                </div>
                <div>
                  <dt>优化分级预算</dt>
                  <dd>
                    {budgets?.length ? `${budgets.join(' / ')} 秒` : '未记录'}
                  </dd>
                </div>
                <div>
                  <dt>策略版本</dt>
                  <dd>{quality.policy?.version ?? '未记录'}</dd>
                </div>
                {mode === 'cluster' && (
                  <div>
                    <dt>协调分级上限</dt>
                    <dd>
                      {iterations?.length
                        ? `${iterations.join(' / ')} 轮`
                        : '未记录'}
                    </dd>
                  </div>
                )}
              </dl>
              <p>
                仅预算不足时重试。模型精度与独立 AC 校核分别记录。
                {mode === 'cluster' &&
                  '协调收敛不代表整个系统已证明全局最优，ADMM 轮次上限为累计值。'}
              </p>
              <OptimizationQualityTable
                quality={quality}
                execution={execution}
                mode={mode}
              />
              {mode === 'cluster' &&
                (coordination.length ? (
                  <EvidenceTable label="协调预算与收敛证据" wrapText>
                    <thead>
                      <tr>
                        <th>协调范围</th>
                        <th>各级预算与收敛证据</th>
                      </tr>
                    </thead>
                    <tbody>
                      {coordination.map(({ scope, records }) => (
                        <tr key={scope}>
                          <th scope="row">{scope}</th>
                          <td>
                            {records.map((r) => (
                              <div key={r.iteration_budget}>
                                上限 {r.iteration_budget} 轮，完成{' '}
                                {r.completed_iterations} 轮：
                                {r.converged ? '已收敛' : '未收敛'}； 一致性残差{' '}
                                {r.primal_residual.toPrecision(3)}（阈值{' '}
                                {r.primal_tolerance.toPrecision(3)}）， 更新残差{' '}
                                {r.dual_residual.toPrecision(3)}（阈值{' '}
                                {r.dual_tolerance.toPrecision(3)}）
                              </div>
                            ))}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </EvidenceTable>
                ) : (
                  <p>未记录协调预算与收敛证据。</p>
                ))}
            </>
          ) : historical ? (
            <dl className={`${panel.facts} ${panel.planMetrics} ${panel.compactFacts}`}>
              <div><dt>历史固定求解预算</dt><dd>{historical.budgetSeconds} 秒</dd></div>
              {historical.optimized?.status != null && (
                <div><dt>参考计划求解状态</dt><dd>{historical.optimized.status}</dd></div>
              )}
              {historical.optimized?.relative_gap != null && (
                <div><dt>参考计划相对间隙</dt><dd>{(100 * historical.optimized.relative_gap).toPrecision(3)}%</dd></div>
              )}
              {historical.optimized?.model_lower_bound_cny != null && (
                <div><dt>参考计划模型下界</dt><dd>{historical.optimized.model_lower_bound_cny.toFixed(2)} 元</dd></div>
              )}
            </dl>
          ) : (
            <p>{emptyLabel}</p>
          )}
        </div>
      </div>
    </section>
  );
}

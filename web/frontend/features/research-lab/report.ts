import type { Evidence } from './client';
import { inputRevision, recipeForRun } from './run-input-view.ts';
import { validationExplanation } from '@/shared/lib/execution-display-text';
import { summarizeLocalOperation } from '../../shared/lib/local-operation-summary';

import { describeModelSettings } from '@/shared/lib/simulation-preferences';

export const stateNames = {
  queued: '排队中',
  running: '运行中',
  succeeded: '计算完成',
  failed: '计算失败',
  interrupted: '已中断',
  cancelled: '已取消',
};
export const statuses = {
  passed: '通过',
  violated: '越限',
  unknown: '未知',
  not_computed: '未计算',
  not_applicable: '不适用',
};
export function formatResearchReport(e: Evidence) {
  const { status, input, result } = e;
  const local = result?.local_operation;
  const objective = result?.cluster_objectives;
  const taskState = local?.failure || status.local_operation_incomplete
    ? '未完成'
    : stateNames[status.state];
  const single = result?.single_execution,
    cluster = result?.cluster_execution;
  const first = single?.unified?.steps?.find(
    (s) => s.external_failure || (!s.tracking_certified && (s.tracking_committed == null ||
      (s.tracking_committed && s.step + 1 >= s.deadline_step))),
  );
  const reserve = cluster?.minute_reserves?.find(
    (o) => o.deficient || o.delivery_status === 'unknown',
  );
  const unadopted = cluster?.rolling_updates?.find((w) => !w.adopted);
  const recipe = recipeForRun(input);
  const initialNetwork = single?.initial_network;
  const stepMinutes = recipe?.regions[0].interval_minutes ??
    (result?.metadata.dt_hours == null ? undefined : result.metadata.dt_hours * 60);
  const start = recipe?.regions[0].start ?? initialNetwork?.start;
  const environment = Object.keys(input.runtime_versions ?? {}).length
    ? input.runtime_versions
    : single?.input_record?.runtime_versions;
  const lossFromRows =
    single && result && stepMinutes != null && result.timeseries.length === input.request.steps
      ? result.timeseries.reduce((sum, row) => sum + row.active_loss_mw, 0) *
        (stepMinutes / 60)
      : undefined;
  return [
    '# ' + input.request.name,
    '任务 ' + status.simulation_id + ' · ' + taskState,
    ...(status.rolling
      ? [
          '任务已记录完成窗口 ' +
            status.rolling.completed_windows +
            ' / ' +
            status.rolling.total_windows +
            ' · 阶段 ' +
            status.rolling.phase,
        ]
      : []),
    '算例 ' + input.case.title,
    '输入校验摘要 SHA-256 ' + inputRevision(input),
    ...(recipe?.members ?? []).map(
      (m) => `成员 ${m.region} · ${m.title} · ${m.revision}`,
    ),
    '代码 SHA-256 ' + input.code_sha256,
    '数值运行环境 ' +
      (Object.entries(environment ?? {})
        .map(([pkg, version]) => pkg + ' ' + version)
        .join('，') || '此记录未提供'),
    '算法 ' +
      input.request.scenario_type +
      ' / ' +
      input.request.solver.formulation,
    describeModelSettings({ ...input.request, disturbance: input.research_version === 3 ? (single?.policy.second_inputs ?? null) : input.request.disturbance }),
    ...(input.parent_run_id ? ['派生自运行 ' + input.parent_run_id] : []),
    ...(recipe?.regions ?? []).map(
      (r) =>
        r.region_id +
        ' · ' +
        r.network.buses.length +
        ' 个母线，' +
        r.network.branches.length +
        ' 条台账支路，' +
        r.resources.length +
        ' 台登记设备。',
    ),
    ...(recipe?.curves ?? []).map(
      (c, i) =>
        c.filename +
        ' · ' +
        c.region +
        ' / ' +
        c.target +
        ' / ' +
        c.quantity +
        ' · ' +
        c.unit +
        ' · SHA-256 ' +
        ((input.research_version !== 3 && input.research_version !== 4 && input.curve_sha256?.[i]) || '未记录'),
    ),
    ...(single
      ? [
          '单区域实际覆盖 ' +
            (single.completed_minutes ?? 0) +
            ' / ' +
            single.total_minutes +
            ' 分钟 · ' +
            single.status +
            ' · ' +
            (single.reason ?? ''),
          '最早观测到的跟踪未获证或外部失败周期 ' +
            (first?.step ?? '无对应周期记录'),
          '目标接纳 ' +
            (single.unified?.target_admission_status ?? '未评估') +
            ' · PCC 跟踪 ' +
            (single.unified?.tracking_status ?? '未知') +
            ' · 原期限任务 ' +
            (single.unified?.hard_task?.outcome ?? '未评估'),
          ...(lossFromRows === undefined
            ? []
            : [
                '单区域规划网损复算：对各时段 active_loss_mw 求和，乘以 ' +
                  stepMinutes +
                  '/60 h，得到 ' +
                  lossFromRows +
                  ' MWh。报告合计 ' +
                  result?.executive_summary.total_active_loss_mwh +
                  ' MWh。',
              ]),
        ]
      : []),
    ...(cluster
      ? [
          '集群执行 ' + cluster.status,
          '有状态与命令的执行区间 ' +
            (cluster.safety?.steps?.length ?? 0) +
            ' 个 · 有实际备用交付观测的区间 ' +
            (cluster.safety?.steps?.filter(
              (s) => s.actual_reserve_delivery?.length,
            ).length ?? 0) +
            ' 个。',
          ...(unadopted
            ? [
                '首个未采用的滚动窗口 ' +
                  unadopted.start_minute +
                  '–' +
                  unadopted.end_minute +
                  ' 分钟 · ' +
                  unadopted.status +
                  ' · ' +
                  (unadopted.reason || '未记录原因'),
              ]
            : []),
          ...cluster.stages.map((s) =>
            [s.stage, s.status, s.reason].join(' · '),
          ),
          '最早观测到的备用不足或交付未知 ' +
            (reserve
              ? reserve.region + ' / ' + reserve.minute + ' 分钟'
              : '无对应观测'),
        ]
      : []),
    ...(result?.communication?.event_executions ?? []).map(
      (e) =>
        e.window.event_id +
        ' · ' +
        (e.window.target ?? '全局') +
        ' · 计划通信轮次 ' +
        e.window.start +
        '–' +
        e.window.end +
        ' · 实际轮次 ' +
        (e.observed_ticks.join('、') || '未到达') +
        ' · 匹配报文 ' +
        e.matched_messages +
        ' 条，丢弃 ' +
        e.dropped_while_active +
        ' 条。',
    ),
    '起点 ' +
      (start ?? '未记录') +
      '，计划 ' +
      input.request.steps +
      ' × ' + (stepMinutes ?? '未记录') + ' 分钟。',
    ...[status.error_message, ...(local
      ? [summarizeLocalOperation(local).headline, local.failure]
      : [result?.executive_summary.headline])].filter(
      Boolean,
    ),
    ...(objective
      ? [
          objective.voltage_budget_pu2 == null
            ? '集群规划目标为购电及储能吞吐费用最小化。'
            : `集群规划在 ${objective.voltage_budget_pu2} pu² 的平均电压平方偏差预算内最小化网损。`,
          objective.reference
            ? `参考计划有功网损 ${objective.reference.active_loss_mwh.toFixed(6)} MWh，平均电压偏差 ${objective.reference.mean_voltage_deviation_pu.toFixed(6)} pu。`
            : '未取得全天参考计划。',
          objective.sampled
            ? `执行采样覆盖 ${objective.metered_minutes} / ${objective.requested_minutes} 分钟，有功网损 ${objective.sampled.active_loss_mwh.toFixed(6)} MWh，平均电压偏差 ${objective.sampled.mean_voltage_deviation_pu.toFixed(6)} pu。`
            : '暂无执行采样计量。',
        ]
      : []),
    ...(result && !local && !objective && result.executive_summary.total_active_loss_mwh != null
      ? [
          '网损合计 ' +
            result.executive_summary.total_active_loss_mwh +
            ' MWh · 峰值受电 ' +
            result.executive_summary.optimized_peak_import_mw +
            ' MW。',
          '可按运行编号核对输入摘要和采样时段，并将规划结果、执行观测与预期判据逐项比较。',
        ]
      : []),
    ...(local ? [] : result?.validation_items ?? []).map((v) =>
      [
        v.code,
        v.label,
        v.assessment_status
          ? statuses[v.assessment_status]
          : v.passed
            ? '通过'
            : '未通过',
        v.actual ?? '未知',
        v.limit ?? '未给出',
        v.scope ?? '',
        validationExplanation(v, result),
      ].join(' · '),
    ),
    ...(result?.timeseries.length
      ? [
          '### ' + result.request.region + ' 区域规划时序',
          [
            '| 时刻 h | 负荷 MW | PCC 受电 MW | 最低电压 pu | 最高电压 pu | 网损 MW |',
            '|---:|---:|---:|---:|---:|---:|',
            ...result.timeseries.map(
              (p) =>
                '| ' +
                [
                  p.time_hour,
                  p.load_mw,
                  p.p_grid_optimized_mw,
                  p.minimum_voltage_pu,
                  p.maximum_voltage_pu,
                  p.active_loss_mw,
                ].join(' | ') +
                ' |',
            ),
          ].join('\n'),
        ]
      : []),
  ].join('\n\n');
}

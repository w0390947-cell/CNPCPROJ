import { recipeForRun, inputRevision } from './run-input-view.ts';
import type { SimulationResult } from '@/shared/api/simulation-client';
import type { ClusterExecution } from '@/shared/api/generated/cluster-execution';
import type { ClusterRunInputs } from '@/shared/api/generated/cluster-live';
import type { Patent2Inputs } from '@/shared/api/generated/patent2';
import type { LiveInitial } from '@/shared/api/simulation-live';
import { codedRegionText } from '@/shared/lib/coded-region-display';
import { download } from '@/shared/lib/download';
import { executionDisplayText } from '@/shared/lib/execution-display-text';
import controls from '@/shared/ui/execution-controls.module.css';
import type { ResearchScenario } from './navigation';
import { RunEvidenceNotice, type useRunEvidence } from './run-evidence';
import {
  RunSettingField as Field,
  RunSettingsPanel,
} from './run-settings-panel';

export function RunConditions({
  scenario,
  id,
  name,
  result,
  state,
  initial,
  clusterInputs,
  clusterExecution,
  snapshot,
  record,
}: {
  scenario: ResearchScenario;
  id?: string;
  name?: string;
  result: SimulationResult | null;
  state: 'idle' | 'pending' | 'settled';
  initial?: LiveInitial;
  clusterInputs?: Pick<ClusterRunInputs, 'dataset_sha256'> | null;
  clusterExecution?: Pick<ClusterExecution, 'policy'>;
  snapshot?: Patent2Inputs;
  record?: ReturnType<typeof useRunEvidence>;
}) {
  const input = record?.evidence?.input;
  const recipe = recipeForRun(input);
  const recorded = input?.request;
  const request = result?.request;
  const samplingStep =
    recorded?.sample_step_seconds ?? request?.sample_step_seconds;
  const single = scenario === 'single_microgrid';
  const execution = result?.single_execution;
  const archived = result?.metadata.profile_kind === 'archived_interval_dispatch';
  const liveInput = initial?.input_record;
  const singleInput = result ? execution?.input_record : liveInput;
  const checksum =
    snapshot?.input_sha256 ??
    (result ? result.metadata.dataset_sha256 : singleInput?.dataset_sha256) ??
    clusterInputs?.dataset_sha256 ??
    (input && inputRevision(input));
  const runName = name && codedRegionText(name);
  const solver = recorded?.solver ?? request?.solver;
  const solverBudget =
    solver?.time_limit_seconds ?? request?.solver?.time_limit_seconds;
  const formulation =
    result?.metadata.formulation ?? recorded?.solver?.formulation;
  const algorithm =
    formulation === 'misocp' ? '混合整数二阶锥优化（MISOCP）' : formulation;
  const quality = result?.computation_quality?.policy?.version ?? solver?.quality_policy;
  const qualityBudgets = result?.computation_quality?.policy?.solve_seconds ?? solver?.single_solve_seconds;
  const qualityLabel =
    quality === 'quality-first-v1' ? '质量优先' : (quality ?? '手动预算');
  const configuredQuality = execution?.policy?.computation_quality;
  const solverStrategy = [
    algorithm,
    solver && qualityLabel,
    configuredQuality && '执行策略已记录质量控制参数',
  ]
    .filter(Boolean)
    .join(' · ');
  const domain = initial?.domain;
  const executionDomain = result ? execution?.unified?.domain : domain;
  const research = executionDomain?.research;
  const clusterPolicy = clusterExecution?.policy;
  const region =
    result?.metadata.region ??
    recipe?.regions.map((member) => member.region_id).join('、') ?? recorded?.region;
  const missing =
    state === 'idle' ? '—' : state === 'pending' ? '待运行记录返回' : '未记录';
  const resultTime =
    result?.metadata.generated_at ??
    (result || state === 'idle'
      ? missing
      : state === 'pending'
        ? '待计算完成'
        : '未生成结果');
  const displaySource = (value?: string | null) =>
    value ? codedRegionText(executionDisplayText(value)) : missing;
  const numeric = (value?: number | null, digits = 6, unit = '') =>
    value == null || !Number.isFinite(value)
      ? missing
      : value.toFixed(digits) + unit;
  const percent = (fraction?: number | null) =>
    numeric(fraction == null ? null : fraction * 100, 2, '%');

  return (
    <RunSettingsPanel
      notice={
        <>
          {state === 'idle' && <p>尚未运行仿真。</p>}
          {archived && <p>{execution?.reason ?? '历史记录未提供分钟执行证据。'}</p>}
          {record && !input && (
            <RunEvidenceNotice error={record.error} retry={record.retry} />
          )}
        </>
      }
      actions={
        snapshot && (
          <div className={controls.controls}>
            <button
              type="button"
              onClick={() =>
                void download(
                  `cluster-${snapshot.scenario}-inputs.json`,
                  snapshot.input_snapshot_json,
                )
              }
            >
              下载原始输入快照
            </button>
          </div>
        )
      }
    >
      <Field label="算例">{input?.case.title ?? (archived ? request?.name : undefined) ?? missing}</Field>
      <Field label="仿真区域">{region || missing}</Field>
      <Field label="本次运行编号">{id ? <code>{id}</code> : missing}</Field>
      <Field label="结果生成时间">{resultTime}</Field>
      <Field label="分钟内仿真步长">
        {samplingStep == null ? missing : `${samplingStep} 秒`}
      </Field>
      <Field label={quality === 'quality-first-v1' ? '优化分级预算' : '求解器单次预算'}>
        {quality === 'quality-first-v1'
          ? qualityBudgets?.length
            ? `${qualityBudgets.join(' / ')} 秒`
            : '由后端管理'
          : solverBudget == null ? missing : `${solverBudget} 秒`}
      </Field>
      {single && (
        <>
          <Field label="执行模型版本">
            {displaySource(
              execution?.policy?.single_execution_version ??
                singleInput?.execution_version,
            )}
          </Field>
          <Field label="执行时域 / 控制步长">
            {domain && initial
              ? `${initial.total} min / ${domain.devices.step_minutes} min`
              : missing}
          </Field>
          <Field label="滚动间隔 / 响应期限">
            {domain
              ? `${initial?.update_steps == null ? missing : initial.update_steps + ' min'} / ${domain.response_steps} 个周期`
              : missing}
          </Field>
          <Field label="配置前瞻">
            {numeric(initial?.configured_horizon_minutes ?? execution?.policy?.horizon_minutes, 0, ' min')}
          </Field>
          {research && (
            <>
              <Field label="声明负荷相对误差">
                {percent(research.load_relative_error)}
              </Field>
              <Field label="风电容量扣减">
                {percent(research.wind_nameplate_error)}
              </Field>
              <Field label="光伏容量扣减">
                {percent(research.pv_nameplate_error)}
              </Field>
              <Field label="预测插值">
                {research.forecast_interpolation === 'linear'
                  ? '线性'
                  : research.forecast_interpolation === 'hold'
                    ? '保持'
                    : missing}
              </Field>
            </>
          )}
        </>
      )}
      {!single && (
        <>
          <Field label="最大协调轮次">
            {recorded?.admm_max_iterations ??
              request?.admm_max_iterations ??
              missing}
          </Field>
          <Field label="区域规划并行数">
            {recorded?.regional_plan_workers ?? missing}
          </Field>
          <Field label="滚动更新间隔">
            {numeric(clusterPolicy?.update_minutes, 0, ' min')}
          </Field>
          <Field label="滚动展望上限">
            {numeric(clusterPolicy?.horizon_minutes, 0, ' min')}
          </Field>
        </>
      )}
      <Field label="求解策略">{solverStrategy || missing}</Field>
      {runName && runName !== input?.case.title && (
        <Field label="运行名称">{runName}</Field>
      )}
      {input?.parent_run_id && (
        <Field label="来源运行编号">
          <code>{input.parent_run_id}</code>
        </Field>
      )}
      {single && research && (
        <Field label="末端安全保证条件" wide>
          {executionDomain?.finite_backup
            ? '备用方案按本次所选仿真结束时刻校核，储能可在期末持续放电。'
            : research.terminal_persistence === 'last_forecast_envelope'
            ? '研究末端之后的保证依赖末个声明预测包络继续有效。'
            : missing}
        </Field>
      )}
      {single && (
      <Field label="研究假设" wide>
        {Object.entries(execution?.profile_assumptions ?? initial?.profile_assumptions ?? {}).length
          ? <ul>{Object.entries(execution?.profile_assumptions ?? initial?.profile_assumptions ?? {}).map(([label, detail]) => (
              <li key={label}>{label} · {detail}</li>
            ))}</ul>
          : displaySource(research?.source)}
      </Field>
      )}
      <Field label="输入校验摘要" wide>
        {checksum ? <code>{checksum}</code> : missing}
      </Field>
      {result?.patent2_evidence && (
        <Field label="算法源码摘要" wide>
          <code>{result.patent2_evidence.code_sha256}</code>
        </Field>
      )}
      {!!recipe?.members?.length && (
        <Field label="集群成员与输入摘要" wide>
          <ul>
            {recipe.members.map((member) => (
              <li key={member.region}>
                {member.region} · {member.title} ·{' '}
                <code>{member.revision}</code>
              </li>
            ))}
          </ul>
        </Field>
      )}
    </RunSettingsPanel>
  );
}

import type {
  ExecutionNetworkAssessment,
  ExecutionNetworkCheck,
  ExecutionNetworkFinding,
} from '../api/generated/execution-network';
import { ResultPanel } from './result-panel';

const checks = {
  reverse_flow: ['区域总 PCC 倒送', 'MW'],
  import_below_minimum: ['区域总 PCC 受电低于正向下限', 'MW'],
  import_above_maximum: ['区域总 PCC 受电超过上限', 'MW'],
  voltage: ['母线电压越限', 'pu'],
  branch_capacity: ['线路或主变容量越限', 'MVA'],
  power_factor: ['区域总 PCC 功率因数逐点告警', ''],
} as const;

const stages = {
  startup: '启动状态校核',
  reference: '参考计划求解或校核',
  execution: '分钟执行',
  unknown: '阶段未记录',
};

function location(finding: ExecutionNetworkFinding, unit = '') {
  const at = `仿真起点后 ${finding.minute} 分${finding.sample_second != null ? ` ${finding.sample_second} 秒` : ''}`;
  const limit =
    finding.limit == null
      ? ''
      : `（限值 ${finding.limit}${unit ? ' ' + unit : ''}）`;
  const value =
    finding.value == null
      ? ''
      : `${finding.value.toPrecision(8)}${unit ? ' ' + unit : ''}${limit}`;
  return [at, finding.component, value, finding.reason]
    .filter(Boolean)
    .join(' · ');
}

function findings(check: ExecutionNetworkCheck | undefined, unit: string) {
  if (!check || (!check.assessed_minutes && !check.violation_minutes))
    return '证据不足';
  return (
    <>
      <div>
        确认 {check.violation_minutes} 分钟 · 完整采样 {check.assessed_minutes}{' '}
        分钟
      </div>
      {check.first && <div>首次 {location(check.first, unit)}</div>}
    </>
  );
}

function evidenceCount(
  count: number | null | undefined,
  first: ExecutionNetworkFinding | null | undefined,
) {
  return (
    <>
      {count == null ? '—' : `${count} 分钟`}
      {first && <div>首次 {location(first)}</div>}
    </>
  );
}

type SummaryColumn = {
  label: string;
  assessment?: ExecutionNetworkAssessment | null;
};

export function ExecutionNetworkTable({
  columns,
}: {
  columns: SummaryColumn[];
}) {
  return (
    <table aria-label="执行完整性与越限统计">
      <thead>
        <tr>
          <th scope="col">项目</th>
          {columns.map(({ label }) => (
            <th scope="col" key={label}>
              {label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        <tr>
          <th scope="row">执行进度</th>
          {columns.map(({ label, assessment: a }) => (
            <td key={label}>
              {a
                ? `${a.completed_minutes} / ${a.requested_minutes} 分钟`
                : '证据不足'}
            </td>
          ))}
        </tr>
        {Object.entries(checks).map(([kind, [title, unit]]) => (
          <tr key={kind}>
            <th scope="row">{title}</th>
            {columns.map(({ label, assessment }) => (
              <td key={label}>
                {findings(
                  assessment?.checks.find((check) => check.kind === kind),
                  unit,
                )}
              </td>
            ))}
          </tr>
        ))}
        <tr>
          <th scope="row">实际点潮流证据缺口</th>
          {columns.map(({ label, assessment: a }) => (
            <td key={label}>
              {evidenceCount(a?.missing_point_minutes, a?.first_missing_point)}
            </td>
          ))}
        </tr>
        <tr>
          <th scope="row">网络或续接未获证</th>
          {columns.map(({ label, assessment: a }) => (
            <td key={label}>
              {evidenceCount(a?.unproven_minutes, a?.first_unproven)}
            </td>
          ))}
        </tr>
        <tr>
          <th scope="row">执行停止</th>
          {columns.map(({ label, assessment: a }) => (
            <td key={label}>
              {a?.stop ? (
                <>
                  {stages[a.stop.stage]}
                  <div>{location(a.stop.at)}</div>
                </>
              ) : a && a.completed_minutes === a.requested_minutes ? (
                '已完成'
              ) : (
                '证据不足'
              )}
            </td>
          ))}
        </tr>
      </tbody>
    </table>
  );
}

export function ExecutionNetworkPanel({
  assessment,
}: {
  assessment?: ExecutionNetworkAssessment | null;
}) {
  return (
    <ResultPanel title="执行完整性与越限" label="执行完整性与越限">
      {assessment ? (
        <>
          <p>
            每 {assessment.sample_seconds}{' '}
            秒采样。同一项目在同一分钟内确认越限时计 1 分钟。
            {assessment.basis === 'archived_summary' &&
              ' 此归档仅有部分统计证据。'}
          </p>
          <ExecutionNetworkTable
            columns={[{ label: '本次执行', assessment }]}
          />
        </>
      ) : (
        <p>此归档缺少执行和越限统计证据。</p>
      )}
    </ResultPanel>
  );
}

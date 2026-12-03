import type { DailyPowerFactorAssessment } from '../api/generated/daily-power-factor';
import { ResultPanel } from './result-panel';

const labels = {
  passed: '达标',
  violated: '未达标',
  incomplete: '日计量不完整',
  no_exchange: '无有效交换',
  no_import: '仅倒送有功，不计受电功率因数',
  open: '开路',
};
const format = (value: number | null) =>
  value == null
    ? '—'
    : value.toLocaleString('zh-CN', { maximumFractionDigits: 6 });

export function DailyPowerFactorPanel({
  assessment,
}: {
  assessment?: DailyPowerFactorAssessment | null;
}) {
  if (!assessment) {
    return (
      <ResultPanel title="逐线日平均功率因数" label="逐线日平均功率因数">
        <p>本次结果缺少逐线计量证据，日考核状态无法判定。</p>
      </ResultPanel>
    );
  }
  return (
    <ResultPanel title="逐线日平均功率因数" label="逐线日平均功率因数">
      <p>
        北京时间自然日 · 达标下限 {(assessment.threshold ?? 0.9).toFixed(2)} ·
        计量取各线路微网侧端点
      </p>
      <p>
        正向有功用于考核，倒送有功单列，两个方向的无功电量均计入。区域并网点逐点告警{' '}
        {assessment.pcc_warning_minutes} 分钟。
      </p>
      <table aria-label="逐线日考核">
        <thead>
          <tr>
            <th scope="col">日期</th>
            <th scope="col">考核线路</th>
            <th scope="col">计量分钟</th>
            <th scope="col">受电 MWh</th>
            <th scope="col">倒送 MWh</th>
            <th scope="col">流入无功 Mvarh</th>
            <th scope="col">流出无功 Mvarh</th>
            <th scope="col">日平均功率因数</th>
            <th scope="col">逐点告警分钟</th>
            <th scope="col">日考核结果</th>
          </tr>
        </thead>
        <tbody>
          {assessment.rows.map((row) => (
            <tr key={row.day + '/' + row.line.branch_id}>
              <td>{row.day}</td>
              <th scope="row">{row.line.label}</th>
              <td>{row.energized ? `${row.metered_minutes} / 1440` : '—'}</td>
              <td>{row.energized ? format(row.import_mwh) : '—'}</td>
              <td>{row.energized ? format(row.export_mwh) : '—'}</td>
              <td>{row.energized ? format(row.reactive_import_mvarh) : '—'}</td>
              <td>{row.energized ? format(row.reactive_export_mvarh) : '—'}</td>
              <td>{format(row.average_power_factor)}</td>
              <td>{row.energized ? row.warning_minutes : '—'}</td>
              <td>{labels[row.status]}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </ResultPanel>
  );
}

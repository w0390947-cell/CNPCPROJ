import type { ClusterObjectiveMetrics, ClusterObjectiveReport } from '@/shared/api/generated/economics';
import { ResultPanel } from '@/shared/ui/result-panel';

const metrics: Array<[keyof ClusterObjectiveMetrics, string, number]> = [
  ['mean_voltage_deviation_pu', '平均电压偏差（pu）', 6],
  ['max_voltage_deviation_pu', '最大电压偏差（pu）', 6],
  ['mean_voltage_deviation_pu2', '平均电压平方偏差（pu²）', 8],
  ['active_loss_mwh', '有功网损电量（MWh）', 6],
  ['import_and_storage_cost_cny', '购电及储能吞吐费用（元）', 2],
];

export function ClusterNetworkObjectives({ report }: { report: ClusterObjectiveReport }) {
  const value = (row: ClusterObjectiveMetrics | null, key: keyof ClusterObjectiveMetrics, digits: number) =>
    row?.[key].toLocaleString('zh-CN', { maximumFractionDigits: digits }) ?? '暂无';
  return (
    <ResultPanel title="集群电压偏差与网损">
      <p>
        {report.voltage_budget_pu2 == null
          ? '费用基线采用购电及储能吞吐费用最小化。'
          : `以 1.00 pu 为电压参考值，将计划平均电压平方偏差控制在 ${report.voltage_budget_pu2} pu² 以内，并最小化有功网损。`}
      </p>
      <table>
        <thead>
          <tr><th scope="col">指标</th><th scope="col">参考计划</th><th scope="col">执行采样</th></tr>
        </thead>
        <tbody>
          {metrics.map(([key, label, digits]) => (
            <tr key={key}>
              <th scope="row">{label}</th>
              <td>{value(report.reference, key, digits)}</td>
              <td>{value(report.sampled, key, digits)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p>
        已计量 {report.metered_minutes} / {report.requested_minutes} 分钟。
        共 {report.checked_windows} 个求解窗口，其中 {report.accepted_windows} 个取得经交流校核的计划。
        由求解方案生成的指令执行 {report.adopted_minutes} 分钟，备用方案执行 {report.backup_minutes} 分钟。
      </p>
      {report.metering_detail && <p>{report.metering_detail}</p>}
    </ResultPanel>
  );
}

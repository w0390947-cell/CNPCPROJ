'use client';

import { useRef, useState } from 'react';
import type { SimulationResult } from '@/shared/api/simulation-client';
import {
  compareExecutionResults,
  fullPeriodImport,
} from '../lib/execution-cost-comparison';
import { download } from '../lib/download';
import resultSchema from '../api/generated/simulation-result.schema.json';
import { validate } from '../api/schema';
import { ExecutionNetworkTable } from './execution-network-summary';
import { ResultPanel } from './result-panel';

const money = (value: number) =>
  value.toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });

const energy = (value: number) =>
  value.toLocaleString('zh-CN', { maximumFractionDigits: 6 });
type Comparison = ReturnType<typeof compareExecutionResults>;
type Paired = Exclude<Comparison, string>;
type Economics = NonNullable<Paired['economics']>;

function MetricRow({
  label,
  metric,
  format,
  target,
}: {
  label: string;
  metric: Economics['pcc_import_mwh'];
  format: (value: number) => string;
  target?: number;
}) {
  const pct = metric.reduction_percent;
  let rate = metric.local === 0 ? '基准为零' : '无法计算';
  if (pct !== null) {
    rate = pct.toLocaleString('zh-CN', { maximumFractionDigits: 3 }) + '%';
    if (target !== undefined && pct < target && rate === target + '%')
      rate = '<' + target + '%';
  }
  return (
    <tr>
      <th scope="row">{label}</th>
      <td>{metric.local === null ? '—' : format(metric.local)}</td>
      <td>{metric.optimized === null ? '—' : format(metric.optimized)}</td>
      <td>{metric.reduction === null ? '—' : format(metric.reduction)}</td>
      <td>{rate}</td>
    </tr>
  );
}

function PairedMetrics({ pair }: { pair: Economics }) {
  const verdict =
    pair.pcc_import_target_met === null
      ? '无法判定'
      : pair.pcc_import_target_met
        ? '达标'
        : '未达标';
  return (
    <>
      <p>
        <strong>
          PCC 受电量降幅目标 {pair.pcc_import_target_percent}% · {verdict}
        </strong>
      </p>
      <table aria-label="两版全时段执行指标">
        <thead>
          <tr>
            <th>指标</th>
            <th>现运行版</th>
            <th>优化版</th>
            <th>减少量</th>
            <th>降幅</th>
          </tr>
        </thead>
        <tbody>
          <MetricRow
            label="PCC 受电量（MWh）"
            metric={pair.pcc_import_mwh}
            format={energy}
            target={pair.pcc_import_target_percent}
          />
          <MetricRow
            label="实际运行费用（元）"
            metric={pair.execution_cost_cny}
            format={money}
          />
        </tbody>
      </table>
    </>
  );
}

export function ExecutionBillPanel({ result }: { result: SimulationResult }) {
  const [comparison, setComparison] = useState<Paired | string | null>(null);
  const latest = useRef(0);
  const bill = result.execution_bill;
  const charges = bill?.metered_charges;
  const plan = result.executive_summary.reference_plan_cost_cny;
  const totalEnergy = bill ? fullPeriodImport(bill) : null;
  async function compare(file: File | undefined) {
    const id = ++latest.current;
    setComparison(null);
    if (!file) return;
    try {
      const imported: unknown = JSON.parse(await file.text());
      if (
        imported &&
        typeof imported === 'object' &&
        'execution_network' in imported &&
        imported.execution_network != null
      ) {
        validate(
          imported.execution_network,
          resultSchema.$defs.ExecutionNetworkAssessment,
          resultSchema,
        );
      }
      const pair = compareExecutionResults(result, imported);
      if (id !== latest.current) return;
      setComparison(pair);
    } catch {
      if (id === latest.current)
        setComparison('无法读取文件，请选择导出的运行结果 JSON。');
    }
  }
  return (
    <ResultPanel title="PCC 受电量与执行费用" label="PCC 受电量与执行费用">
      {plan != null && <p>参考计划预计费用 {money(plan)} 元</p>}
      {bill ? (
        <>
          <p>
            已执行 {bill.completed_minutes} / {bill.requested_minutes}{' '}
            分钟，已计费 {bill.metered_minutes} 分钟。
          </p>
          {charges && (
            <p>
              已计费时段购电{' '}
              {charges.purchased_mwh.toLocaleString('zh-CN', {
                maximumFractionDigits: 5,
              })}{' '}
              MWh， 购电费 {money(charges.purchase_cost_cny)} 元，储能吞吐费{' '}
              {money(charges.throughput_cost_cny)} 元， 合计{' '}
              {money(charges.purchase_cost_cny + charges.throughput_cost_cny)}{' '}
              元。
            </p>
          )}
          <p>
            全时段 PCC 受电量{' '}
            {totalEnergy === null ? '—' : `${energy(totalEnergy)} MWh`}
          </p>
          <p>
            全时段实际费用{' '}
            {bill.full_period_cost_cny == null
              ? '—'
              : `${money(bill.full_period_cost_cny)} 元`}
          </p>
          {bill.first_unmetered_minute != null && (
            <p>
              首个无法计费的分钟为第 {bill.first_unmetered_minute} 分钟。
              {bill.metering_issue}
            </p>
          )}
          {bill.comparison_input_sha256 && (
            <label>
              对比另一版本的运行结果 JSON{' '}
              <input
                type="file"
                accept=".json,application/json"
                onChange={(event) => void compare(event.target.files?.[0])}
              />
            </label>
          )}
          {typeof comparison === 'string' ? (
            <p>
              <output>{comparison}</output>
            </p>
          ) : (
            comparison && (
              <>
                {comparison.execution_network && (
                  <ExecutionNetworkTable
                    columns={[
                      {
                        label: '现运行版',
                        assessment: comparison.execution_network.local,
                      },
                      {
                        label: '优化版',
                        assessment: comparison.execution_network.optimized,
                      },
                    ]}
                  />
                )}
                {comparison.economics ? (
                  <PairedMetrics pair={comparison.economics} />
                ) : (
                  <p>{comparison.economics_issue}</p>
                )}
                {(comparison.execution_network || comparison.economics) && (
                  <button
                    type="button"
                    onClick={() => {
                      const { economics, ...evidence } = comparison;
                      void download(
                        economics
                          ? '单微网经济性对比.json'
                          : '单微网执行安全对比.json',
                        JSON.stringify({ ...evidence, ...economics }, null, 2),
                      );
                    }}
                  >
                    {comparison.economics
                      ? '导出双指标对比结果'
                      : '导出执行安全对比'}
                  </button>
                )}
              </>
            )
          )}
        </>
      ) : (
        <p>此归档缺少实际执行账单，无法核算全时段 PCC 受电量和实际费用。</p>
      )}
    </ResultPanel>
  );
}

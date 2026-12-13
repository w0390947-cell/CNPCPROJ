'use client';

import { useEffect, useMemo, useState } from 'react';
import type { JobStatus } from '@/shared/api/simulation-client';
import type { HourStudyResult } from '@/shared/api/generated/research-case';
import { SingleLineDiagram } from '@/shared/ui/single-line-diagram';
import { researchApi, type HourRunSnapshot } from './client';
import { hourInterval, hourNumber, HourStudyTables } from './hour-study-tables';
import {
  RunSettingField as Field,
  RunSettingsPanel,
} from './run-settings-panel';
import css from './style.module.css';

type Study = HourRunSnapshot['study'];
const fmt = (value: number) => hourNumber.format(value);
const netPower = (values: readonly number[]) =>
  values.reduce((sum, value) => sum + value, 0);

function HourConditions({
  snapshot,
  period,
}: {
  snapshot: HourRunSnapshot;
  period: number;
}) {
  const { study } = snapshot;
  const topology = useMemo(() => {
    const activeBranches = new Set(snapshot.active_branch_ids);
    return {
      pcc: study.network.pcc_bus_id,
      buses: study.network.buses.map((bus) => ({
        id: bus.bus_id,
        label: bus.name,
        detail:
          bus.nominal_voltage_kv == null
            ? undefined
            : `${bus.nominal_voltage_kv} kV`,
      })),
      branches: study.network.branches.map((branch) => ({
        id: branch.branch_id,
        from: branch.from_bus_id,
        to: branch.to_bus_id,
        label: `${branch.branch_id} · ${branch.from_bus_id} — ${branch.to_bus_id}`,
        detail: `${branch.provenance ?? ''} · 容量 ${branch.s_max_mva} MVA`,
        transformer: branch.kind === 'transformer',
        outOfService: !activeBranches.has(branch.branch_id),
      })),
    };
  }, [study.network, snapshot.active_branch_ids]);
  return (
    <>
      <RunSettingsPanel>
        <Field label="算例">{snapshot.name}</Field>
        <Field label="本次运行编号">
          <code>{snapshot.simulation_id}</code>
        </Field>
        <Field label="仿真时域">
          {study.start.slice(0, 10)} {hourInterval(study.start, 0)}–
          {hourInterval(study.start, study.periods * study.step_minutes)} ·{' '}
          {study.periods} 个 {study.step_minutes} 分钟时段
        </Field>
        <Field label="分钟内仿真步长">不适用</Field>
        <Field label="求解器单次预算">{fmt(study.solver_seconds)} 秒</Field>
        <Field label="运行约束">
          受电上限 {fmt(study.pcc_max_mw)} MW · 功率因数下限{' '}
          {fmt(study.min_power_factor)} · 电压 {fmt(study.min_voltage_pu)}–
          {fmt(study.max_voltage_pu)} pu
        </Field>
        <Field label="输入校验摘要" wide>
          <code>{snapshot.study_input_sha256}</code>
        </Field>
      </RunSettingsPanel>
      <section className={css.panel}>
        <h2>网络接线与储能初态</h2>
        <SingleLineDiagram topology={topology} label="单微网共同条件网络" />
        <div className={css.inspectionTable}>
          <table>
            <caption>储能初态与约束</caption>
            <thead>
              <tr>
                {[
                  '储能',
                  '接入点',
                  '额定功率 MW',
                  '初始电量 MWh',
                  '下限 / 容量 MWh',
                  '充电 / 放电效率',
                ].map((label) => (
                  <th key={label} scope="col">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {study.storage.map((device) => (
                <tr key={device.id}>
                  <th scope="row">{device.name}</th>
                  <td>
                    {study.network.buses.find(
                      (bus) => bus.bus_id === device.bus,
                    )?.name ?? device.bus}
                  </td>
                  <td>{fmt(device.power_mw)}</td>
                  <td>{fmt(device.initial_mwh)}</td>
                  <td>
                    {fmt(device.minimum_mwh)} / {fmt(device.capacity_mwh)}
                  </td>
                  <td>
                    {fmt(100 * device.eta_charge)}% /{' '}
                    {fmt(100 * device.eta_discharge)}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <section className={css.panel}>
        <h2>冻结负荷、风光与电价</h2>
        <div className={css.inspectionTable}>
          <table>
            <caption>各时段输入合计</caption>
            <thead>
              <tr>
                {[
                  '时刻',
                  '有功负荷 MW',
                  '无功负荷 Mvar',
                  '风电可用 MW',
                  '光伏可用 MW',
                  '电价 元/MWh',
                ].map((label) => (
                  <th key={label} scope="col">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {study.purchase_price.map((price, i) => (
                <tr key={i} aria-current={i === period ? 'true' : undefined}>
                  <th scope="row">
                    {hourInterval(study.start, i * study.step_minutes)}
                  </th>
                  <td>{fmt(netPower(study.p_load_mw[i]))}</td>
                  <td>{fmt(netPower(study.q_load_mvar[i]))}</td>
                  <td>
                    {fmt(
                      netPower(study.wind.map((item) => item.available_mw[i])),
                    )}
                  </td>
                  <td>
                    {fmt(
                      netPower(study.pv.map((item) => item.available_mw[i])),
                    )}
                  </td>
                  <td>{fmt(price)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <details>
          <summary>研究假设与资料口径</summary>
          <ul>
            {Object.entries(study.assumptions).map(([key, value]) => (
              <li key={key}>{value}</li>
            ))}
          </ul>
        </details>
      </section>
    </>
  );
}

function HourProcess({
  result,
  study,
  period,
  selectPeriod,
}: {
  result: HourStudyResult;
  study?: Study;
  period: number;
  selectPeriod: (period: number) => void;
}) {
  const flow = result.dispatched_flow[period];
  const names = new Map(
    study?.network.buses.map((bus) => [bus.bus_id, bus.name]),
  );
  return (
    <section className={css.panel}>
      <h2>15 分钟时段回放</h2>
      <label>
        选择调度时段
        <select
          value={period}
          onChange={(event) => selectPeriod(Number(event.target.value))}
        >
          {result.dispatched_flow.map((_, i) => (
            <option key={i} value={i}>
              {hourInterval(result.start, i * result.step_minutes)}–
              {hourInterval(result.start, (i + 1) * result.step_minutes)}
            </option>
          ))}
        </select>
      </label>
      <p>分钟级执行回放未生成。</p>
      <HourStudyTables result={result} period={period} />
      <div className={css.inspectionTable}>
        <table>
          <caption>所选时段储能电量</caption>
          <thead>
            <tr>
              <th scope="col">储能</th>
              <th scope="col">时段初 MWh</th>
              <th scope="col">时段末 MWh</th>
            </tr>
          </thead>
          <tbody>
            {result.storage.map((device) => (
              <tr key={device.id}>
                <th scope="row">{device.name}</th>
                <td>
                  {fmt(
                    period === 0
                      ? device.initial_mwh
                      : device.end_mwh[period - 1],
                  )}
                </td>
                <td>{fmt(device.end_mwh[period])}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <details>
        <summary>所选时段交流潮流明细</summary>
        <div className={css.inspectionTable}>
          <table>
            <caption>调度后母线电压</caption>
            <thead>
              <tr>
                <th scope="col">母线</th>
                <th scope="col">电压 pu</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(flow.voltage_pu).map(([id, value]) => (
                <tr key={id}>
                  <th scope="row">{names.get(id) ?? id}</th>
                  <td>{fmt(value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <table>
            <caption>调度后支路负载率</caption>
            <thead>
              <tr>
                <th scope="col">支路</th>
                <th scope="col">负载率 %</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(flow.loading_pu).map(([id, value]) => (
                <tr key={id}>
                  <th scope="row">{id}</th>
                  <td>{fmt(100 * value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );
}

function HourEvidence({ result }: { result: HourStudyResult }) {
  return (
    <section className={css.panel}>
      <h2>潮流与调度校核</h2>
      <p>{result.passed ? '潮流和调度复核通过。' : '潮流或调度复核未通过。'}</p>
      <dl>
        <dt>求解状态</dt>
        <dd>{result.solver_status}</dd>
        <dt>相对求解间隙</dt>
        <dd>{result.relative_gap.toExponential(3)}</dd>
        <dt>并网点功率最大复核差异</dt>
        <dd>{result.maximum_pcc_difference_mva.toExponential(3)} MVA</dd>
        <dt>交流复核后成本</dt>
        <dd>{fmt(result.ac_validated_cost_cny)} 元</dd>
        <dt>储能电量回放</dt>
        <dd>{result.storage.length} 套储能的逐时段功率与终态电量已核对</dd>
        <dt>输入校验摘要</dt>
        <dd>
          <code>{result.study_input_sha256}</code>
        </dd>
      </dl>
      <div className={css.inspectionTable}>
        <table>
          <caption>各时段约束判定</caption>
          <thead>
            <tr>
              <th scope="col">时刻</th>
              <th scope="col">调度后潮流</th>
            </tr>
          </thead>
          <tbody>
            {result.dispatched_flow.map((flow, i) => (
              <tr key={i}>
                <th scope="row">
                  {hourInterval(result.start, i * result.step_minutes)}
                </th>
                <td>{flow.constraints_passed ? '通过' : '未通过'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function useHourlyRunChapters(
  status: JobStatus | null,
  result: HourStudyResult | undefined,
  loadingResult: boolean,
) {
  const id = status?.simulation_id;
  const [input, setInput] = useState<{
    id: string;
    snapshot?: HourRunSnapshot;
    error?: string;
  }>();
  const [position, setPosition] = useState<{ id?: string; period: number }>();
  const period = position && position.id === id ? position.period : 0;
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    void researchApi.hourRunInput(id, controller.signal).then(
      (snapshot) => {
        if (!controller.signal.aborted) setInput({ id, snapshot });
      },
      (error: unknown) => {
        if (!controller.signal.aborted)
          setInput({
            id,
            error: error instanceof Error ? error.message : String(error),
          });
      },
    );
    return () => controller.abort();
  }, [id]);
  const snapshot = input?.id === id ? input?.snapshot : undefined;
  const mismatch =
    snapshot &&
    result &&
    (snapshot.study_input_sha256 !== result.study_input_sha256 ||
      snapshot.study.source_case_id !== result.case_id);
  const matchedInput = mismatch ? undefined : snapshot;
  const inputError = mismatch
    ? '冻结输入与结果摘要不一致。'
    : input?.id === id
      ? input?.error
      : undefined;
  const empty = (
    <p>{loadingResult ? '正在读取小时调度结果。' : '本任务无完整调度结果。'}</p>
  );
  return {
    conditions: matchedInput ? (
      <HourConditions snapshot={matchedInput} period={period} />
    ) : inputError ? (
      <p role="alert">{inputError}</p>
    ) : (
      <output>正在读取本任务的冻结输入。</output>
    ),
    process: result ? (
      <HourProcess
        result={result}
        study={matchedInput?.study}
        period={period}
        selectPeriod={(next) => setPosition({ id, period: next })}
      />
    ) : (
      empty
    ),
    evidence: result ? <HourEvidence result={result} /> : empty,
  };
}

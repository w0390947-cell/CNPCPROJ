import type { HourStudyResult } from '@/shared/api/generated/research-case';
import { EmptyTableRow } from './editor-empty';
import css from './style.module.css';

export const hourNumber = new Intl.NumberFormat('zh-CN', {
  maximumFractionDigits: 3,
});

export function hourInterval(start: string, minutes: number) {
  const hour = Number(start.slice(11, 13));
  const minute = Number(start.slice(14, 16));
  const offset = (hour * 60 + minute + minutes) % 1440;
  return [Math.floor(offset / 60), offset % 60]
    .map((value) => String(value).padStart(2, '0'))
    .join(':');
}

export function HourStudyTables({
  result,
  period,
}: {
  result: HourStudyResult;
  period?: number;
}) {
  const timings = result.dispatched_flow.map((_, i) =>
    hourInterval(result.start, result.step_minutes * i),
  );
  return (
    <div className={css.inspectionTable}>
      <table>
        <caption>并网点与网络复核</caption>
        <thead>
          <tr>
            {[
              '时刻',
              '调度有功 MW',
              '调度无功 Mvar',
              '风电 MW',
              '光伏 MW',
              '网损 MW',
              '最低电压 pu',
              '最高支路负载率 %',
            ].map((label) => (
              <th key={label} scope="col">
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {result.dispatched_flow.map((flow, index) => (
            <tr
              key={timings[index]}
              aria-current={index === period ? 'true' : undefined}
            >
              <th scope="row">{timings[index]}</th>
              {[
                flow.pcc_p_mw,
                flow.pcc_q_mvar,
                result.wind_mw[index],
                result.pv_mw[index],
                flow.loss_mw,
                Math.min(...Object.values(flow.voltage_pu)),
                100 * Math.max(...Object.values(flow.loading_pu)),
              ].map((value, column) => (
                <td key={column}>{hourNumber.format(value)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <table>
        <caption>储能计划 · 正为放电，负为充电（MW）</caption>
        <thead>
          <tr>
            <th scope="col">储能</th>
            {timings.map((time, index) => (
              <th key={index} scope="col">
                {time}
              </th>
            ))}
            <th scope="col">初始 / 终态 MWh</th>
          </tr>
        </thead>
        <tbody>
          {!result.storage.length && (
            <EmptyTableRow
              columns={timings.length + 2}
              message="暂无储能计划"
            />
          )}
          {result.storage.map((storage) => (
            <tr key={storage.id}>
              <th scope="row">{storage.name}</th>
              {storage.discharge_mw.map((power, index) => (
                <td key={timings[index]}>
                  {hourNumber.format(power - storage.charge_mw[index])}
                </td>
              ))}
              <td>
                {hourNumber.format(storage.initial_mwh)} /{' '}
                {hourNumber.format(storage.end_mwh[3])}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

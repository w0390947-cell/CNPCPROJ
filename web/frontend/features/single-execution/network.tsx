import { energyIntervals } from '@/shared/lib/device-energy';
import type {
  UnifiedExecution,
  UnifiedStep,
} from '../../shared/api/generated/single-execution';
import { interval, value } from './presentation';
import styles from './style.module.css';
import { EvidenceTable } from '../../shared/ui/result-panel';
import panel from '../../shared/ui/result-panel.module.css';
import monitoring from './monitoring.module.css';

export function NetworkEvidence({
  u,
  row,
}: {
  u: UnifiedExecution;
  row?: UnifiedStep;
}) {
  const net = u.domain.network;
  const cycle = row?.cycle_evidence;
  const path = cycle?.path_network;
  const endpoint = cycle?.endpoint_network;
  return (
    <div className={monitoring.evidenceBody}>
      <h3 className={monitoring.detailHeading}>径向网络与资源接入</h3>
      <p>
        {net.buses.length} 个节点、{net.branches.length} 条支路；基准{' '}
        {net.base_mva} MVA。节点显示已完成的设备出力汇总；电压显示后台证书区间。
      </p>
      {!cycle ? (
        <p className={styles.notice}>
          当前周期未记录过程网络与状态盒明细。历史结果保留原结论，页面不补造证书；新运行将保存这些证据。
        </p>
      ) : (
        <>
          <dl className={panel.facts}>
            <div>
              <dt>后台过程网络认证</dt>
              <dd>{path?.certified ? '通过' : '未获证'}</dd>
            </div>
            <div>
              <dt>后台端点网络认证</dt>
              <dd>{endpoint?.certified ? '通过' : '未获证'}</dd>
            </div>
            <div>
              <dt>过程压缩系数上界</dt>
              <dd>{value(path?.contraction_upper)}</dd>
            </div>
            <div>
              <dt>高电压解唯一性系数上界</dt>
              <dd>{value(path?.high_voltage_uniqueness_upper)}</dd>
            </div>
          </dl>
          <p>
            过程 PCC P {interval(path?.pcc_p_mw)} MW；Q{' '}
            {interval(path?.pcc_q_mvar)} Mvar。受电限值 [{net.pcc_min_mw},{' '}
            {net.pcc_max_mw}] MW。
            {net.enforce_power_factor === false ? '逐点功率因数告警线 0.90' : `功率因数下限 ${net.pf_min}`}
            。这些区间和认证结论均来自后台，页面不重新进行潮流或安全认证。
          </p>
          <EvidenceTable label="节点电压包络">
            <caption>
              节点电压包络 · pu；运行范围 [{net.voltage_min_pu},{' '}
              {net.voltage_max_pu}]
            </caption>
            <thead>
              <tr>
                <th>节点</th>
                <th>全过程外包</th>
                <th>周期末外包</th>
              </tr>
            </thead>
            <tbody>
              {net.buses.map((bus, i) => (
                <tr key={bus}>
                  <th scope="row">{bus}</th>
                  <td>{interval(path?.voltage_bounds?.[i])}</td>
                  <td>{interval(endpoint?.voltage_bounds?.[i])}</td>
                </tr>
              ))}
            </tbody>
          </EvidenceTable>
          <EvidenceTable label="支路容量与电流证据">
            <caption>支路容量与电流证据</caption>
            <thead>
              <tr>
                <th>支路</th>
                <th>容量 / MVA</th>
                <th>全过程容量上界 / MVA</th>
                <th>端点容量上界 / MVA</th>
                <th>过程电流 / pu</th>
                <th>r / x / 变比</th>
              </tr>
            </thead>
            <tbody>
              {net.branches.map((b, i) => (
                <tr key={i}>
                  <th scope="row">
                    {net.buses[b.parent]} → {net.buses[b.child]}
                  </th>
                  <td>{value(b.rating_mva, 3)}</td>
                  <td>{value(path?.branch_mva_upper?.[i])}</td>
                  <td>{value(endpoint?.branch_mva_upper?.[i])}</td>
                  <td>{interval(path?.branch_current_pu_bounds?.[i])}</td>
                  <td>
                    {b.r_pu} / {b.x_pu} / {b.tap}
                  </td>
                </tr>
              ))}
            </tbody>
          </EvidenceTable>
          <EvidenceTable label="设备状态盒">
            <caption>设备状态盒 · P 为 MW，Q 为 Mvar</caption>
            <thead>
              <tr>
                <th>资源</th>
                <th>源 P / Q</th>
                <th>全过程 P / Q</th>
                <th>响应端点 P / Q</th>
                <th>保留证书下一盒 P / Q</th>
              </tr>
            </thead>
            <tbody>
              {u.domain.devices.resources.map((r, i) => (
                <tr key={r.resource_id}>
                  <th scope="row">{r.resource_id}</th>
                  <td>
                    {interval(cycle.transition.initial.p_mw[i])} /{' '}
                    {interval(cycle.transition.initial.q_mvar[i])}
                  </td>
                  <td>
                    {interval(cycle.transition.path.p_mw[i])} /{' '}
                    {interval(cycle.transition.path.q_mvar[i])}
                  </td>
                  <td>
                    {interval(cycle.transition.endpoint.p_mw[i])} /{' '}
                    {interval(cycle.transition.endpoint.q_mvar[i])}
                  </td>
                  <td>
                    {interval(cycle.expected_next.p_mw[i])} /{' '}
                    {interval(cycle.expected_next.q_mvar[i])}
                  </td>
                </tr>
              ))}
            </tbody>
          </EvidenceTable>
          {energyIntervals(cycle.transition.path, u.domain.devices).map(({ key, bounds }, i) => (
            <p key={key}>
              {key} ? {interval(bounds)} MWh / {interval(energyIntervals(cycle.transition.endpoint, u.domain.devices)[i]?.bounds)} MWh
            </p>
          ))}
        </>
      )}
      <section className={panel.subsection}>
        <h3>输入负荷及风光保证可用量</h3>
        <div className={panel.assumptions}>
          <EvidenceTable label="本周期观测与声明区间">
            <caption>本周期观测与声明区间</caption>
            <thead>
              <tr>
                <th>母线</th>
                <th>观测 P / MW</th>
                <th>声明 P / MW</th>
                <th>观测 Q / Mvar</th>
                <th>声明 Q / Mvar</th>
              </tr>
            </thead>
            <tbody>
              {u.domain.forecasts[
                Math.min(row?.step ?? 0, u.domain.forecasts.length - 1)
              ]?.loads.map((b) => {
                const observed = row?.observed.loads.find(
                  (l) => l.bus === b.bus,
                );
                return (
                  <tr key={b.bus}>
                    <th scope="row">{b.bus}</th>
                    <td>{interval(observed?.p_mw)}</td>
                    <td>{interval(b.p_mw)}</td>
                    <td>{interval(observed?.q_mvar)}</td>
                    <td>{interval(b.q_mvar)}</td>
                  </tr>
                );
              })}
            </tbody>
          </EvidenceTable>
        </div>
      </section>
    </div>
  );
}

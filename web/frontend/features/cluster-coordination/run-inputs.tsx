import type { ClusterInputRegion } from '@/shared/api/generated/cluster-live';
import { SingleLineDiagram } from '@/shared/ui/single-line-diagram';
import { number, type DisplayInputs } from './run-model';
import styles from '../../shared/ui/execution-workspace.module.css';
import { EvidenceTable } from '../../shared/ui/result-panel';
import panel from '../../shared/ui/result-panel.module.css';

function Topology({ region }: { region: ClusterInputRegion }) {
  if (!region.buses.length) return null;
  const children = new Set(region.branches.map((branch) => branch.child));
  return (
    <SingleLineDiagram
      label={`${region.name}完整径向网络`}
      showSelectionControls={false}
      topology={{
        pcc: region.buses.find((bus) => !children.has(bus)),
        buses: region.buses.map((id) => ({ id })),
        branches: region.branches.map((branch) => ({
          id: branch.name,
          from: branch.parent,
          to: branch.child,
          detail: `容量 ${branch.s_max_mva} MVA · 变比 ${branch.tap_ratio}`,
        })),
      }}
    />
  );
}

export function Inputs({
  inputs,
  minute,
  member,
}: {
  inputs: DisplayInputs;
  minute: number;
  member?: string;
}) {
  const sum = (series: Record<string, number[]>, i: number) => {
    const values = Object.values(series).map((samples) => samples[i]);
    return values.some((value) => value == null)
      ? null
      : values.reduce((total, value) => total + value, 0);
  };
  const period = Math.min(
    inputs.price_cny_per_mwh.length - 1,
    Math.floor(Math.max(0, minute - 1) / inputs.interval_minutes),
  );
  return (
    <>
      {inputs.regions
        .filter((r) => !member || r.name === member)
        .map((r) => (
          <section className={styles.stack} key={r.name}>
            <h3 className={panel.subheading}>
              {r.name}{' '}
              <small>
                {r.name} · {r.buses.length} 母线 / {r.branches.length} 支路
              </small>
            </h3>
            <div className={styles.stack}>
              <div className={styles.networkScroll}>
                <Topology region={r} />
              </div>
              <div>
                <h3 className={panel.subheading}>初始工况与储能</h3>
                <dl className={panel.facts}>
                  <div>
                    <dt>额定充放电功率</dt>
                    <dd>{number(r.storage_power_mw)} MW</dd>
                  </div>
                  <div>
                    <dt>充 / 放电效率</dt>
                    <dd>
                      {number(r.eta_charge, 2)} / {number(r.eta_discharge, 2)}
                    </dd>
                  </div>
                </dl>
                <p>储能功率正值为放电、负值为充电。</p>
              </div>
            </div>
            <EvidenceTable label="连续时段输入（区域合计）">
              <caption>连续时段输入（区域合计）</caption>
              <thead>
                <tr>
                  <th>原始时段</th>
                  <th>负荷 P / MW</th>
                  <th>负荷 Q / Mvar</th>
                  <th>风电可用 / MW</th>
                  <th>光伏可用 / MW</th>
                  <th>电价 / 元·MWh⁻¹</th>
                </tr>
              </thead>
              <tbody>
                {inputs.price_cny_per_mwh.map((price, i) => (
                  <tr key={i}>
                    <td>
                      {i * inputs.interval_minutes}—
                      {(i + 1) * inputs.interval_minutes} min
                    </td>
                    <td>{number(sum(r.load_p_mw, i))}</td>
                    <td>{number(sum(r.load_q_mvar, i))}</td>
                    <td>{number(sum(r.wind_available_mw, i))}</td>
                    <td>{number(sum(r.pv_available_mw, i))}</td>
                    <td>{number(price, 2)}</td>
                  </tr>
                ))}
              </tbody>
            </EvidenceTable>
            <section aria-label="母线、支路与设备初值">
              <div className={panel.assumptions}>
                <EvidenceTable label="时段母线输入">
                  <thead>
                    <tr>
                      <th>母线</th>
                      <th>负荷 P（MW）</th>
                      <th>负荷 Q（Mvar）</th>
                      <th>风电（MW）</th>
                      <th>光伏（MW）</th>
                    </tr>
                  </thead>
                  <tbody>
                    {r.buses.map((b, i) => (
                      <tr key={b}>
                        <td>
                          N{i} · {b}
                        </td>
                        {[
                          r.load_p_mw,
                          r.load_q_mvar,
                          r.wind_available_mw,
                          r.pv_available_mw,
                        ].map((d, k) => (
                          <td key={k}>{number(d[b]?.[period])}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </EvidenceTable>
                <EvidenceTable label="网络支路参数">
                  <thead>
                    <tr>
                      <th>支路</th>
                      <th>起点 → 终点</th>
                      <th>R / pu</th>
                      <th>X / pu</th>
                      <th>容量 / MVA</th>
                      <th>变比</th>
                    </tr>
                  </thead>
                  <tbody>
                    {r.branches.map((b, i) => (
                      <tr key={b.name}>
                        <td>
                          B{i + 1} · {b.name}
                        </td>
                        <td>
                          {b.parent} → {b.child}
                        </td>
                        <td>{number(b.r_pu, 6)}</td>
                        <td>{number(b.x_pu, 6)}</td>
                        <td>{number(b.s_max_mva)}</td>
                        <td>{number(b.tap_ratio)}</td>
                      </tr>
                    ))}
                  </tbody>
                </EvidenceTable>
                <EvidenceTable label="设备初始状态">
                  <thead>
                    <tr>
                      <th>设备</th>
                      <th>初始 P / MW</th>
                      <th>初始 Q / Mvar</th>
                    </tr>
                  </thead>
                  <tbody>
                    {[
                      ...new Set([
                        ...Object.keys(r.initial_p_mw),
                        ...Object.keys(r.initial_q_mvar),
                      ]),
                    ].map((id) => (
                      <tr key={id}>
                        <td>{id}</td>
                        <td>{number(r.initial_p_mw[id])}</td>
                        <td>{number(r.initial_q_mvar[id])}</td>
                      </tr>
                    ))}
                  </tbody>
                </EvidenceTable>
              </div>
            </section>
          </section>
        ))}
    </>
  );
}

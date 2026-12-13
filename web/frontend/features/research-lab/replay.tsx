import { useState } from 'react';
import type {
  UnifiedDomain,
  UnifiedStep,
} from '@/shared/api/generated/single-execution';
import type { RegionDraft } from './client';
import type { SimulationResult } from '@/shared/api/simulation-client';
import { EvidenceTable } from '@/shared/ui/result-panel';
import panel from '@/shared/ui/result-panel.module.css';
import { Diagram } from './network';

export function SingleReplay({
  region,
  domain,
  step,
  edges,
}: {
  region?: RegionDraft;
  domain: UnifiedDomain;
  step: UnifiedStep;
  edges: SimulationResult['topology_edges'];
}) {
  const [selected, setSelected] = useState(
      region?.network.pcc_bus_id ?? domain.network.buses[domain.network.slack],
    ),
    [index, setIndex] = useState(0);
  const samples = step.simulation?.network ?? [],
    sample = samples[Math.min(index, samples.length - 1)];
  const bus = domain.network.buses.indexOf(selected),
    voltage = sample?.voltage_bounds_pu[bus];
  const devices = domain.devices.resources
    .map((r, i) => ({ r, i }))
    .filter(({ r }) => r.bus === selected);
  const point = step.simulation?.device.samples.find(
    (s) => s.elapsed_seconds === sample?.elapsed_seconds,
  );
  const incoming = domain.network.branches.findIndex((b) => b.child === bus),
    branch = domain.network.branches[incoming];
  const parent = branch ? domain.network.buses[branch.parent] : undefined;
  const id = edges.find(
    (edge) => edge.source === parent && edge.target === selected,
  )?.id;
  return (
    <>
      <h3>{region ? '算例接线与周期内采样' : '周期内采样'}</h3>
      {region && <Diagram region={region} selected={selected} />}
      <div className={panel.fields}>
        <label>
          母线
          <select
            value={selected}
            onChange={(e) => setSelected(e.target.value)}
          >
            {domain.network.buses.map((b) => (
              <option key={b}>{b}</option>
            ))}
          </select>
        </label>
        {samples.length > 0 && (
          <label>
            周期内时刻
            <select
              value={Math.min(index, samples.length - 1)}
              onChange={(e) => setIndex(Number(e.target.value))}
            >
              {samples.map((s, i) => (
                <option value={i} key={i}>
                  {s.elapsed_seconds} 秒
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <p>
        {selected} · 电压{' '}
        {voltage
          ? '[' +
            voltage.low.toFixed(6) +
            ', ' +
            voltage.high.toFixed(6) +
            '] pu'
          : '未知'}{' '}
        · 样本 {sample?.status ?? '未记录'} {sample?.reason}
      </p>
      {branch && (
        <p>
          上游支路 {id ?? parent + ' → ' + selected} · 视在功率上界{' '}
          {sample?.branch_mva_upper[incoming]?.toFixed(5) ?? '未知'} MVA / 容量{' '}
          {branch.rating_mva} MVA
        </p>
      )}
      {devices.length > 0 && (
        <EvidenceTable label="所选母线设备采样">
          <thead>
            <tr>
              <th>设备</th>
              <th>命令 MW / Mvar</th>
              <th>模拟响应 MW / Mvar</th>
            </tr>
          </thead>
          <tbody>
            {devices.map(({ r, i }) => (
              <tr key={r.resource_id}>
                <th>{r.resource_id}</th>
                <td>
                  {step.command.p_mw[i]} / {step.command.q_mvar[i]}
                </td>
                <td>
                  {point?.state.p_mw[i] ?? '未知'} /{' '}
                  {point?.state.q_mvar[i] ?? '未知'}
                </td>
              </tr>
            ))}
          </tbody>
        </EvidenceTable>
      )}
    </>
  );
}

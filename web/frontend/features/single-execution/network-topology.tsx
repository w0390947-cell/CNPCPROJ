'use client';

import type { DeviceState } from '@/shared/lib/device-energy';
import { useMemo, useState, type ReactNode } from 'react';
import type {
  ACBoxCertificate,
  TubeResource,
  UnifiedExecution,
} from '../../shared/api/generated/single-execution';
import type { TopologyEdge } from '../../shared/api/generated/topology';
import { SingleLineCanvas } from '../../shared/ui/single-line-diagram';
import {
  branchKey as branchElementId,
  busKey as busElementId,
} from '../../shared/ui/single-line-model';
import { executionDiagram } from './network-diagram';
import { interval, kindLabels, value } from './presentation';
import styles from './network-topology.module.css';

type NetworkTopologyProps = {
  network: UnifiedExecution['domain']['network'];
  resources: UnifiedExecution['domain']['devices']['resources'];
  state: DeviceState;
  loadBuses?: ReadonlySet<string>;
  voltage?: ACBoxCertificate['voltage_bounds'] | null;
  branchCurrent?: ACBoxCertificate['branch_current_pu_bounds'];
  branchCurrentLabel?: string;
  directions?: ReadonlyMap<string, 1 | -1>;
  referenceBranches?: readonly (Pick<TopologyEdge, 'id' | 'branch_kind'> & {
    capacity_mva?: TopologyEdge['capacity_mva'];
  })[];
  animated?: boolean;
  visible?: boolean;
  embedded?: boolean;
  label?: string;
  showSelectionControls?: boolean;
};

const deviceSymbols = {
  wind: (
    <>
      <path d="M7 7.4v5.3m-2.4 0h4.8M7.3 5l.8-3.7M6 6.7l-3.6 2.3M8.1 6.7l3.8 1.5" />
      <circle cx={7} cy={6.2} r={1.2} />
    </>
  ),
  pv: <path d="M3.3 3.2h7.4l2 6.7H1.3zM2.3 6.6h9.4M7 3.2v9.5m-2.6 0h5.2" />,
  storage: (
    <>
      <rect x={1.2} y={3.5} width={10.2} height={7} rx={1.1} />
      <path d="M11.4 5.4h1.4v3.2h-1.4M6.6 4.9 4.9 7.2h2.2L6 9.1" />
    </>
  ),
  svg: (
    <>
      <rect x={0.8} y={2.3} width={12.4} height={9.4} rx={1.8} />
      <path d="M2.6 5.5h3.2m-1.6-1.6v3.2M2.6 9.4h3.2M9.4 8.4l2.2 2" />
      <circle cx={9.5} cy={6.9} r={2} />
    </>
  ),
  load: <path d="M7 1.3v4M1.5 5.3h11L7 12.8z" />,
} satisfies Record<TubeResource['kind'] | 'load', ReactNode>;

const branchTypes = { line: '线路', transformer: '变压器' };

export function NetworkTopology({
  network,
  resources,
  state,
  loadBuses,
  voltage,
  branchCurrent,
  branchCurrentLabel = '周期末电流',
  directions,
  referenceBranches,
  animated = false,
  visible = true,
  embedded = false,
  label = '实时网络节点与接线',
  showSelectionControls = true,
}: NetworkTopologyProps) {
  const model = useMemo(
    () => executionDiagram(network, referenceBranches),
    [network, referenceBranches],
  );
  const { ports } = model;
  const [selected, setSelected] = useState('');
  const selectedElement = showSelectionControls
    ? model.doc.getElement(selected)
    : undefined;
  const branchLabels = showSelectionControls
    ? network.branches.map(({ parent, child }, index) => {
        const endpoints = `${network.buses[parent]} — ${network.buses[child]}`;
        const reference = referenceBranches?.[index];
        return reference ? `${reference.id} · ${endpoints}` : endpoints;
      })
    : [];
  const readings = network.buses.map(() => ({
    p: 0,
    q: 0,
    devices: new Set<(typeof resources)[number]['kind']>(),
  }));
  const busIndices = new Map(network.buses.map((id, index) => [id, index]));
  resources.forEach((resource, index) => {
    const bus = busIndices.get(resource.bus);
    if (bus === undefined) return;
    readings[bus].p += state.p_mw[index];
    readings[bus].q += state.q_mvar[index];
    readings[bus].devices.add(resource.kind);
  });

  return (
    <section
      className={
        embedded ? `${styles.network} ${styles.embedded}` : styles.network
      }
      aria-label={label}
    >
      <SingleLineCanvas
        model={model}
        label="电气单线图"
        heading={embedded ? undefined : <h3>网络节点状态</h3>}
        visible={visible}
        selected={selected}
        onSelect={setSelected}
        directions={directions}
        animateFlow={animated}
      >
        <g className={styles.annotations}>
          {network.buses.map((bus, index) => {
            const { x, y } = ports[index];
            const { p, q, devices } = readings[index];
            const symbols = [
              ...devices,
              ...(loadBuses?.has(bus) ? ['load' as const] : []),
            ];
            const active = animated && (Math.abs(p) > 0 || Math.abs(q) > 0);
            return (
              <g
                key={bus}
                data-bus={bus}
                transform={`translate(${x + 9},${y})`}
              >
                <title>{bus}</title>
                <text y={16}>
                  P {value(p, 3)} MW · Q {value(q, 3)} Mvar
                </text>
                <text y={32}>
                  V{' '}
                  {voltage?.[index]
                    ? `${interval(voltage[index], 3)} pu`
                    : '未记录'}
                </text>
                {symbols.map((kind, position) => (
                  <g
                    key={kind}
                    transform={`translate(${(position % 4) * 40},${36 + Math.floor(position / 4) * 18})`}
                  >
                    <g
                      aria-hidden="true"
                      data-device-symbol={kind === 'load' ? undefined : kind}
                      data-load-symbol={kind === 'load' || undefined}
                      fill="none"
                      stroke="currentColor"
                      strokeWidth={1.1}
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    >
                      {deviceSymbols[kind]}
                    </g>
                    <text className={styles.device} x={16} y={11}>
                      {kind === 'load' ? '负荷' : kindLabels[kind]}
                    </text>
                  </g>
                ))}
                {active && (
                  <circle className={styles.activity} cx={138} cy={-12} r={3} />
                )}
              </g>
            );
          })}
        </g>
      </SingleLineCanvas>
      {showSelectionControls && (
        <div className={styles.evidence}>
          <label>
            查看网络元件
            <select
              value={selectedElement?.id ?? ''}
              onChange={(event) => setSelected(event.target.value)}
            >
              <option value="">选择母线或支路</option>
              <optgroup label="母线">
                {network.buses.map((bus, index) => (
                  <option key={bus} value={busElementId(index)}>
                    {bus}
                    {index === network.slack ? ' · PCC' : ''}
                  </option>
                ))}
              </optgroup>
              <optgroup label="支路">
                {branchLabels.map((branch, index) => (
                  <option
                    key={branchElementId(index)}
                    value={branchElementId(index)}
                  >
                    {branch}
                  </option>
                ))}
              </optgroup>
            </select>
          </label>
          {network.buses.map((bus, index) => {
            if (selectedElement?.id !== busElementId(index)) return null;
            const { p, q, devices } = readings[index];
            return (
              <p key={bus} data-topology-value={bus}>
                {bus} · 设备有功 {value(p, 3)} MW · 无功 {value(q, 3)} Mvar ·
                电压 {interval(voltage?.[index], 3)} pu
                {devices.size > 0 &&
                  ` · 接入 ${[...devices].map((kind) => kindLabels[kind]).join('、')}`}
              </p>
            );
          })}
          {network.branches.map((branch, index) => {
            if (selectedElement?.id !== branchElementId(index)) return null;
            const reference = referenceBranches?.[index];
            const kind = reference?.branch_kind
              ? branchTypes[reference.branch_kind]
              : '支路类型未记录';
            const referenceCapacity = reference?.capacity_mva;
            const differingCapacity =
              referenceCapacity != null &&
              referenceCapacity !== branch.rating_mva;
            return (
              <p
                key={branchElementId(index)}
                data-topology-value={branchElementId(index)}
              >
                {branchLabels[index]}
                {reference && ` · ${kind}`} ·{' '}
                {differingCapacity ? '执行容量' : '容量'}{' '}
                {value(branch.rating_mva, 3)} MVA
                {differingCapacity &&
                  ` · 参考接线容量 ${value(referenceCapacity, 3)} MVA`}{' '}
                · {branchCurrentLabel} {interval(branchCurrent?.[index], 3)} pu
              </p>
            );
          })}
        </div>
      )}
      <p>
        节点 P/Q 为接入设备出力合计，电压为后台区间。
        {directions
          ? '箭头标示可确认的支路送端有功方向。'
          : '支路按接线绘制，当前结果未提供支路有功方向。'}
      </p>
    </section>
  );
}

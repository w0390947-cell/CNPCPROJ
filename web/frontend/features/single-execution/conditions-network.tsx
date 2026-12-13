'use client';

import { storageEnergy } from '@/shared/lib/device-energy';
import { useMemo, useState, type ReactNode } from 'react';
import type { SimulationResult } from '@/shared/api/simulation-client';
import type { LiveInitial } from '@/shared/api/simulation-live';
import styles from '@/shared/ui/result-panel.module.css';
import { NetworkTopology } from './network-topology';
import networkStyles from './network-topology.module.css';
import { matchReferenceWiring } from './reference-wiring';
import { value } from './presentation';
import {
  branchPowerDirection,
  InitialNetworkDetails,
  type InitialConditions,
} from './initial-network-details';

export function ConditionsNetwork({
  current,
  evidence,
  loadBuses,
  preview = false,
  result,
  referenceDiagram,
}: {
  current?: Pick<
    LiveInitial,
    'network' | 'devices' | 'initial' | 'initialization'
  >;
  evidence?: InitialConditions;
  loadBuses?: ReadonlySet<string>;
  preview?: boolean;
  result?: SimulationResult | null;
  referenceDiagram: ReactNode;
}) {
  const [view, setView] = useState<'execution' | 'reference'>('execution');
  const network = current?.network;
  const nodes = result?.topology_nodes;
  const edges = result?.topology_edges;
  const hasReference = Boolean(nodes?.length || edges?.length);
  const match = useMemo(
    () =>
      network && hasReference
        ? matchReferenceWiring(network, nodes ?? [], edges ?? [])
        : undefined,
    [network, nodes, edges, hasReference],
  );
  const difference =
    match && 'difference' in match ? match.difference : undefined;
  const referenceBranches =
    evidence?.branches ??
    (match && 'branches' in match ? match.branches : undefined);
  const recordedBranches = evidence?.branches;
  const sendingPower = evidence?.branch_sending_p_mw_bounds;
  const directions = useMemo(() => {
    if (!recordedBranches || sendingPower == null) return undefined;
    const byBranch = new Map<string, 1 | -1>();
    recordedBranches.forEach(({ id }, i) => {
      const direction = branchPowerDirection(sendingPower[i]);
      if (direction !== undefined) byBranch.set(id, direction);
    });
    return byBranch;
  }, [recordedBranches, sendingPower]);
  const showExecution = current && !(difference && view === 'reference');

  return (
    <section
      className={`${styles.subsection} ${networkStyles.conditions}`}
      aria-label="网络接线与声明初态"
    >
      {difference && (
        <>
          <p>{difference} 可分别查看参考接线和执行初态。</p>
          <label>
            查看接线来源
            <select
              value={view}
              onChange={(event) =>
                setView(
                  event.currentTarget.value === 'reference'
                    ? 'reference'
                    : 'execution',
                )
              }
            >
              <option value="execution">执行接线与声明初态</option>
              <option value="reference">参考计划接线</option>
            </select>
          </label>
        </>
      )}
      {showExecution ? (
        <>
          {preview && (
            <p>
              第 0 周期 · 算例初态预览
              {evidence?.start && (
                <>
                  {' '}
                  ·{' '}
                  <time dateTime={evidence.start}>
                    {evidence.start.replace('T', ' ')}
                  </time>
                </>
              )}
              {!evidence?.startup && current.initialization && ' · 使用记录的设备初态'}
              {` · 储能初始电量 ${value(storageEnergy(current.initial))} MWh`}
            </p>
          )}
          {evidence?.startup && <p>
            {current.initialization === 'mixed_state' ? '已固定实测或指定分量，其余由仿真计算'
              : current.initialization === 'declared_actual_state' ? '采用实测或指定的初始状态' : '仿真计算的初始状态'}
            {' · '}{evidence.startup.certified ? '启动校核通过' : '启动校核未通过 · ' + evidence.startup.reason}
          </p>}
          {result && !hasReference && <p>本次结果未记录参考计划接线。</p>}
          <NetworkTopology
            network={current.network}
            resources={current.devices.resources}
            state={current.initial}
            loadBuses={loadBuses}
            voltage={evidence?.metrics?.voltage_bounds}
            directions={directions}
            referenceBranches={referenceBranches}
            label="单微网共同条件网络"
            showSelectionControls={false}
            embedded
          />
          <InitialNetworkDetails current={current} evidence={evidence} />
        </>
      ) : (
        <>
          {!current && result && <p>本次结果未记录执行接线与声明初态。</p>}
          {referenceDiagram}
        </>
      )}
    </section>
  );
}

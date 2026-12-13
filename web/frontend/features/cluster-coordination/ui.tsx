'use client';

import { EvidenceSection } from './evidence-section';
import { useMemo, useState } from 'react';
import { number } from './run-model';
import { EvidenceTable, panelClassName } from '../../shared/ui/result-panel';
import panel from '../../shared/ui/result-panel.module.css';
import { Play, Zap } from 'lucide-react';
import type {
  ADMMHistoryPoint,
  ClusterTimeSeriesPoint,
} from '@/shared/api/generated/coordination';
import { REGION_DEFINITIONS } from '@/shared/lib/region-presentation';
import type { ClusterExecution } from '@/shared/api/generated/cluster-execution';
import type { SimulationResult } from '@/shared/api/simulation-client';
import { ClusterMemberOverview } from './member-overview';
import { recordedClusterMembers } from './recorded-members';
import { CoordinationRegionCard } from './region-card';
import { CoordinationTopologyRegion } from './topology-region';
import { ExecutionEvidence } from './execution-panel';
import {
  convergenceLabel,
  planTimeLabel,
  powerLabel,
  type CoordinationMode,
} from './presentation';
import styles from './style.module.css';

export function ClusterCoordinationPanel({
  mode,
  onModeChange,
  collapsible = false,
  record,
  planPoint,
  result,
  busy,
  converged,
  canReplay = false,
  onReplay,
  playing = false,
  execution,
}: {
  mode: CoordinationMode;
  collapsible?: boolean;
  onModeChange?: (mode: CoordinationMode) => void;
  record?: ADMMHistoryPoint;
  planPoint?: ClusterTimeSeriesPoint;
  result: SimulationResult | null;
  busy: boolean;
  converged: boolean | null;
  canReplay?: boolean;
  onReplay?: () => void;
  playing?: boolean;
  execution?: ClusterExecution | null;
}) {
  const [observedHour, setObservedHour] = useState<number | null>(null);
  const hasResult = result != null;
  const process = mode === 'process';
  const title = process ? '成员 ADMM 协调' : '跨区域微电网集群';
  const jointPlan = execution?.algorithm_version === 'fleet-joint-interval-v1';
  const jointWindows = execution?.rolling_updates?.length ?? 0;
  const trace = record?.coordination;
  const times = trace?.time_hours ?? [];
  const slot = Math.max(
    0,
    times.findIndex((hour) => hour === observedHour),
  );
  const hour = process ? times[slot] : planPoint?.time_hour;
  const emptyLabel = !hasResult && !planPoint
    ? busy
      ? '计算中'
      : '运行后显示'
    : process && !record
      ? jointPlan ? '联合计划按滚动窗口记录' : '迭代记录缺失'
      : process && !trace
        ? '本次结果未记录逐轮功率'
        : null;
  const recordedRegions = useMemo(
    () => recordedClusterMembers(result),
    [result],
  );
  const regionIds =
    onModeChange && !hasResult
      ? REGION_DEFINITIONS.map((region) => region.id)
      : recordedRegions.length || !planPoint ? recordedRegions : Object.keys(planPoint.regional_import_mw);
  const count = regionIds.length;
  const ratio =
    planPoint && planPoint.import_limit_mw > 0
      ? (planPoint.aggregate_import_mw / planPoint.import_limit_mw) * 100
      : null;

  return (
    <section
      className={onModeChange ? `panel topology-panel ${styles.panel}` : panelClassName}
      aria-label={title}
    >
      <div className={`panel-title ${styles.heading}`}>
        <h3 className={onModeChange ? undefined : panel.title}>{title}</h3>
        <em>
          {busy
            ? hasResult
              ? '计算中 · 当前显示上次结果'
              : '正在计算协调结果'
            : hasResult
              ? convergenceLabel(converged)
              : '等待运行集群协调'}
        </em>
      </div>
      {(onModeChange || process) && (
        <div className={styles.toolbar}>
          {onModeChange && (
            <fieldset className={styles.modes} aria-label="集群展示模式">
              <button
                type="button"
                aria-pressed={process}
                disabled={busy}
                onClick={() => onModeChange('process')}
              >
                协调过程
              </button>
              <button
                type="button"
                aria-pressed={!process}
                disabled={busy}
                onClick={() => onModeChange('plan')}
              >
                最终计划
              </button>
            </fieldset>
          )}
          {process && (times.length > 0 || !onModeChange) && (
            <label className={styles.timePicker}>
              观察计划时刻
              <select
                aria-label="观察计划时刻"
                value={times[slot] ?? ''}
                disabled={!times.length}
                onChange={(event) =>
                  setObservedHour(Number(event.target.value))
                }
              >
                {!times.length && <option value="">—</option>}
                {times.map((time) => (
                  <option key={time} value={time}>
                    {planTimeLabel(time)}
                  </option>
                ))}
              </select>
            </label>
          )}
          <button
            type="button"
            className={styles.replay}
            disabled={!canReplay || busy}
            onClick={onReplay}
          >
            <Play size={14} />
            回放协调过程
          </button>
        </div>
      )}
      {execution && <ExecutionEvidence execution={execution} collapsible={collapsible} />}
      {onModeChange ? (
        <div className={styles.canvasScroll}>
          <div className={`topology-canvas ${styles.canvas}`}>
            <div className="grid-source">
              <Zap size={25} />
              <span>上级电网 / 协调层</span>
              <b>
                {process
                  ? 'ADMM 共识'
                  : planPoint
                    ? powerLabel(planPoint.aggregate_import_mw, 'MW')
                    : '运行后显示'}
              </b>
            </div>
            <div className="trunk trunk-main" aria-hidden="true" />
            <div className="trunk trunk-left" aria-hidden="true" />
            <div className="trunk trunk-right" aria-hidden="true" />
            {regionIds.map((id, index) => (
              <CoordinationTopologyRegion
                key={id}
                regionId={id}
                index={index}
                trace={trace?.regions.find((region) => region.region === id)}
                slot={slot}
                process={process}
                finalPower={planPoint?.regional_import_mw[id]}
                emptyLabel={emptyLabel}
              />
            ))}
            {playing && (
              <>
                <div className="flow-pulse pulse-1" aria-hidden="true" />
                <div className="flow-pulse pulse-2" aria-hidden="true" />
                <div className="flow-pulse pulse-3" aria-hidden="true" />
              </>
            )}
          </div>
        </div>
      ) : (
        <ClusterMemberOverview
          result={result}
          regionIds={regionIds}
          process={process}
          trace={trace}
          slot={slot}
          planPoint={planPoint}
        />
      )}
      {emptyLabel && hasResult && (
        <p className={styles.notice}>
          {emptyLabel}。已保存的 PCC 参考见本页参考计划。
        </p>
      )}
      <div className={styles.capacity}>
        <span>
          {process ? (jointPlan ? '联合规划窗口' : '当前有效区域信息') : 'PCC 受电 / 本场景通道上限'}
        </span>
        <strong>
          {!hasResult && !planPoint
            ? '运行后显示'
            : process
              ? jointPlan
                ? `${jointWindows} 个`
                : record
                ? count
                  ? `${record.fresh_region_count} / ${count}`
                  : `${record.fresh_region_count} 个 · 成员总数未记录`
                : '迭代记录缺失'
              : planPoint
                ? `${powerLabel(planPoint.aggregate_import_mw, 'MW')} / ${powerLabel(planPoint.import_limit_mw, 'MW')}`
                : '计划数据缺失'}
        </strong>
        {!process && ratio != null && (
          <progress
            aria-label="PCC 通道占用"
            max={100}
            value={Math.min(100, Math.max(0, ratio))}
          />
        )}
      </div>
      <EvidenceSection
        className={styles.details}
        label="协调详情"
        collapsible={collapsible}
        title={hour == null ? '协调详情' : `协调详情 · 计划时刻 ${planTimeLabel(hour)}`}
      >
        <p className={styles.note}>
          {process
            ? record
              ? `第 ${record.iteration} 轮 · ${trace ? (trace.global_updated ? '已更新协调参考' : '等待有效区域响应，参考保持') : '原生迭代记录'}`
              : '协调结果将在运行后显示'
            : '成员 PCC 参考计划'}
        </p>
        <div className={styles.regions}>
          {regionIds.map((id) => (
            <CoordinationRegionCard
              collapsible={collapsible}
              key={id}
              regionId={id}
              trace={trace?.regions.find((region) => region.region === id)}
              slot={slot}
              process={process}
              finalPower={planPoint?.regional_import_mw[id]}
              emptyLabel={emptyLabel}
            />
          ))}
        </div>
      </EvidenceSection>
      {process && !onModeChange && result && result.admm_history.length > 0 && (
        <EvidenceSection className={panel.subsection} title="逐轮 ADMM 残差与阈值" collapsible>
          <div className={panel.assumptions}>
            <EvidenceTable label="逐轮 ADMM 残差与阈值">
              <thead>
                <tr>
                  <th>迭代</th>
                  <th>原始残差 / 阈值</th>
                  <th>对偶残差 / 阈值</th>
                </tr>
              </thead>
              <tbody>
                {result.admm_history.map((h) => (
                  <tr
                    key={h.iteration}
                    id={`cluster-iteration-${h.iteration}`}
                    tabIndex={-1}
                  >
                    <td>{h.iteration}</td>
                    <td>
                      {number(h.primal_residual, 6)} /{' '}
                      {number(h.primal_tolerance, 6)}
                    </td>
                    <td>
                      {number(h.dual_residual, 6)} /{' '}
                      {number(h.dual_tolerance, 6)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </EvidenceTable>
          </div>
        </EvidenceSection>
      )}
      <p className={styles.note}>
        {process
          ? '回放按协调轮次推进，观察时刻用于选取每轮计划中的同一时段。'
          : '按原始计划时刻回放。'}{' '}
        PCC 正值为受电；协调参考不代表设备执行实绩。
      </p>
    </section>
  );
}

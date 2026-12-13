'use client';

import { useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react';
import type { SimulationResult } from '@/shared/api/simulation-client';
import { numberLabel, profileFrames } from '@/lib/simulation-presentation';
import { PlanMetrics, ResultPanel } from '@/shared/ui/result-panel';
import { RunReferencePlan } from '@/shared/ui/run-result-layout';
import { TimelinePlayback } from '@/shared/ui/timeline-playback';
import styles from '@/shared/ui/execution-workspace.module.css';
import { CommunicationRecord } from './communication-record';
import { CoordinationChart } from './coordination-chart';
import { ClusterCoordinationPanel } from './ui';

const subscribeHydration = () => () => {};
const clientMounted = () => true;
const serverMounted = () => false;

function convergence(result: SimulationResult | null) {
  return (
    result?.validation_items.find(({ code }) => code === 'ADMM_CONVERGENCE')?.passed ??
    result?.coordination_snapshot?.converged ??
    null
  );
}

export function ClusterReferencePlan({
  result,
  busy,
  periodIndex,
  reference,
  emptyLabel,
  archivedPoint,
}: {
  result: SimulationResult | null;
  busy: boolean;
  periodIndex: number;
  reference?: SimulationResult['cluster_timeseries'];
  emptyLabel: string;
  archivedPoint?: ReactNode;
}) {
  const mounted = useSyncExternalStore(subscribeHydration, clientMounted, serverMounted);
  const series = result?.cluster_timeseries ?? reference;
  const points = useMemo(
    () => series ? profileFrames({ cluster_timeseries: series, timeseries: [] }) : [],
    [series],
  );
  const point = points[periodIndex];
  return (
    <>
      <RunReferencePlan
        metrics={[
          {
            label: '集群总负荷',
            value: numberLabel(point?.load),
            unit: 'MW',
            note: '各成员计划合计',
          },
          {
            label: '新能源出力',
            value: numberLabel(point?.renewable),
            unit: 'MW',
            note: '风电与光伏合计',
          },
          {
            label: '集群受电',
            value: numberLabel(point?.import),
            unit: 'MW',
            note: '正值表示从上级电网受电',
          },
        ]}
        chart={
          <CoordinationChart
            chartData={points}
            result={result}
            isIterationView={false}
            mounted={mounted}
            empty={<strong>{result ? '本次结果未记录计划曲线' : emptyLabel}</strong>}
            layout="reference"
            selectedTime={point?.time}
          />
        }
        period={point?.time}
        hasPoints={points.length > 0}
        details={archivedPoint}
      />
      <ClusterCoordinationPanel
        mode="plan"
        planPoint={series?.[periodIndex]}
        result={result}
        busy={busy}
        converged={convergence(result)}
      />
    </>
  );
}

export function ClusterCoordinationEvidence({
  result,
  busy,
  cursor,
  onPositionChange,
  playing,
  onPlayingChange,
  emptyLabel,
}: {
  result: SimulationResult | null;
  busy: boolean;
  cursor: number | null;
  onPositionChange: (index: number) => void;
  playing: boolean;
  onPlayingChange: (playing: boolean) => void;
  emptyLabel: string;
}) {
  const mounted = useSyncExternalStore(subscribeHydration, clientMounted, serverMounted);
  const [speed, setSpeed] = useState(1);
  const rounds = result?.admm_history;
  const playbackData = useMemo(
    () => rounds?.map(({ iteration }) => ({ time: `第 ${iteration} 轮` })) ?? [],
    [rounds],
  );
  const last = Math.max(0, playbackData.length - 1);
  const index = Math.min(cursor ?? last, last);
  const round = rounds?.[index];
  const series = result?.cluster_timeseries;
  const metrics = useMemo(
    () => series?.length ? ([
      { label: '计划峰值负荷', key: 'aggregate_load_mw', note: '各成员计划合计' },
      { label: '计划峰值新能源', key: 'aggregate_renewable_mw', note: '风电与光伏合计' },
      { label: '计划峰值受电', key: 'aggregate_import_mw', note: '正值表示从上级电网受电' },
    ] as const).map(({ label, key, note }) => ({
      label,
      value: numberLabel(Math.max(...series.map((point) => point[key]))),
      unit: 'MW',
      note,
    })) : [],
    [series],
  );
  const advancing = playing && index < last;
  useEffect(() => {
    if (!advancing) return;
    const timer = window.setTimeout(() => onPositionChange(index + 1), 1000 / speed);
    return () => window.clearTimeout(timer);
  }, [advancing, index, onPositionChange, speed]);

  return (
    <section className={styles.stack} aria-label="ADMM 协调证据">
      <ResultPanel title="协调指标" label="集群协调指标">
        <PlanMetrics metrics={[...metrics, {
          label: '协调记录',
          value: rounds?.length ? String(rounds.length) : '—',
          unit: '条',
          note: '已记录的 ADMM 轮次',
        }]} />
      </ResultPanel>
      <CoordinationChart
        chartData={[]}
        result={result}
        iterationRecord={round}
        isIterationView
        mounted={mounted}
        empty={<strong>{result ? '本次结果未记录收敛轨迹' : emptyLabel}</strong>}
        layout="embedded"
      >
        <TimelinePlayback
          label="协调过程回放"
          positionLabel="协调迭代回放位置"
          nextLabel="下一轮记录"
          basis="原生迭代 · 不插值"
          playbackData={playbackData}
          cursor={index}
          busy={busy}
          playing={playing}
          speed={speed}
          onSpeedChange={setSpeed}
          onPositionChange={onPositionChange}
          onPlayingChange={onPlayingChange}
          inline
        />
      </CoordinationChart>
      <ClusterCoordinationPanel
        mode="process"
        record={round}
        result={result}
        busy={busy}
        converged={convergence(result)}
        canReplay={playbackData.length > 1}
        onReplay={() => {
          onPositionChange(0);
          onPlayingChange(true);
        }}
      />
      {result && <CommunicationRecord result={result} index={index} />}
    </section>
  );
}

'use client';

import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { JobStatus, SimulationResult } from '@/shared/api/simulation-client';
import type {
  LiveInitial as Initial,
  LiveCycle as Cycle,
} from '../../shared/api/simulation-live';
import { getSimulationLive } from '@/shared/api/simulation-client';
import { referencePeriod } from '@/lib/simulation-presentation';
import { clock, displayExecution } from './presentation';
import { MonitoringPanels } from './monitoring';
import { ResultPanel } from '../../shared/ui/result-panel';
import { SingleExecutionDetails } from './demo';
import { PlanningWindow, recordedPlanningWindows } from './planning';
import type { RollingPlanningWindow } from '../../shared/api/generated/single-execution';
import { SingleProcessPlayback } from './process-playback';
import { LocalOperationResult } from '@/shared/ui/local-operation-result';
import { ExecutionBillPanel } from '../../shared/ui/execution-bill';
import { DailyPowerFactorPanel } from '../../shared/ui/daily-power-factor';
import { ExecutionNetworkPanel } from '../../shared/ui/execution-network-summary';
import { RunCommandReceipts } from '../../shared/ui/run-command-receipts';
import {
  RunProcessSection,
  RunResultLayout,
  type RunChapter,
  type RunEvidencePanels,
} from '@/shared/ui/run-result-layout';
import { SingleInitialNetwork, type InitialPreviewState } from './example';
import { SingleInputCurves } from './input-curves';
import type { InputContext } from '@/shared/ui/input-curves';
import { codedRegionText } from '../../shared/lib/coded-region-display';

type LiveState = {
  id: string;
  initial?: Initial;
  cycles: Cycle[];
  planningWindows?: RollingPlanningWindow[];
  message: string;
  error: string;
};

export type SingleRunState =
  | 'ready'
  | 'running'
  | 'success'
  | 'error'
  | 'cancelled';

/** Adapt completed evidence to the same view model as committed live events. */
export function completedExecution(
  id: string,
  result: SimulationResult,
): LiveState | null {
  const u = result.single_execution?.unified;
  if (!u) return null;
  const initial: Initial = {
    input_record: result.single_execution?.input_record,
    input_forecast: result.single_execution?.input_forecast,
    initialization: result.single_execution?.initialization,
    resource_labels: result.single_execution?.resource_labels,
    profile_assumptions: result.single_execution?.profile_assumptions,
    storage_terminal_targets_mwh:
      result.single_execution?.storage_terminal_targets_mwh,
    initial_network: result.single_execution?.initial_network,
    domain: u.domain,
    update_steps: u.update_steps,
    configured_horizon_minutes: result.single_execution?.policy?.horizon_minutes,
    kind: 'initial',
    sequence: 0,
    total: u.requested_steps,
    initial: u.initial,
    devices: u.domain.devices,
    network: u.domain.network,
    energy_task: u.domain.energy_task,
    p_band_mw: u.domain.p_band_mw,
    q_band_mvar: u.domain.q_band_mvar,
  };
  const cycles: Cycle[] = (u.steps ?? []).map((row, i) => ({
    kind: 'cycle',
    sequence: i + 1,
    minute: row.step + 1,
    row,
    voltage: row.simulation?.external
      ? row.simulation.network.at(-1)?.voltage_bounds_pu ?? null
      : row.cycle_evidence?.endpoint_network.voltage_bounds ?? null,
    network_certified: row.simulation?.external
      ? !row.simulation.failure
      : row.cycle_evidence?.endpoint_network.certified ?? null,
    tracking_until:
      u.plans?.[row.plan_index]?.tracking?.guaranteed_until_step ?? null,
    message: '设备执行与反馈',
  }));
  return { id, initial, cycles, message: '计算完成', error: '' };
}

export function useLiveExecution(status: JobStatus | null, stop: boolean) {
  const [state, setState] = useState<LiveState | null>(null);
  const terminal = useRef(false);
  const jobState = status?.state;
  useEffect(() => {
    terminal.current = !!jobState && !['queued', 'running'].includes(jobState);
  }, [jobState]);
  const id = status?.simulation_id;
  useEffect(() => {
    if (!id || stop) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    let cursor = 0;
    let stream: string | null = null;
    let current: LiveState = {
      id,
      cycles: [],
      message: '等待执行数据',
      error: '',
    };
    async function poll() {
      try {
        const batch = await getSimulationLive(id!, cursor, stream);
        if (!alive) return;
        const sameStream = batch.stream === stream;
        const changed =
          !sameStream || batch.events.length > 0 || current.error !== '';
        const next: LiveState = sameStream
          ? { ...current }
          : { id: id!, cycles: [], message: '等待执行数据', error: '' };
        let nextCursor = sameStream ? cursor : 0;
        const newCycles: Cycle[] = [];
        for (const event of batch.events) {
          if (event.sequence !== nextCursor + 1)
            throw new Error('实时记录序号不连续');
          if (event.kind === 'initial') next.initial = event;
          else if (event.kind === 'cycle') {
            if (
              !next.initial ||
              event.minute !== next.cycles.length + newCycles.length + 1 ||
              event.row.after.p_mw.length !==
                next.initial.devices.resources.length
            )
              throw new Error('实时执行记录不连续');
            newCycles.push(event);
            next.message = event.message;
          } else if (event.kind === 'planning_window') {
            const start = event.window.start_minute;
            next.planningWindows = [...(next.planningWindows ?? []).filter(w => w.start_minute !== start), event.window];
          } else if (event.kind === 'phase') next.message = event.message;
          nextCursor = event.sequence;
        }
        if (newCycles.length) next.cycles = [...next.cycles, ...newCycles];
        next.error = '';
        current = next;
        cursor = nextCursor;
        stream = batch.stream;
        if (changed) setState(current);
        if (batch.more || !terminal.current)
          timer = setTimeout(poll, batch.more ? 0 : 400);
      } catch {
        if (!alive) return;
        setState({
          ...current,
          error: '实时连接中断，正在尝试恢复；已收到的数据保留',
        });
        if (!terminal.current) timer = setTimeout(poll, 1500);
      }
    }
    void poll();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [id, stop]);
  return state?.id === id ? state : null;
}

export type SingleRunSections = {
  history: ReactNode;
  algorithmFlow?: ReactNode;
  renderConditions: (initial?: Initial) => ReactNode;
  initialPreview?: InitialPreviewState;
  loadBuses?: ReadonlySet<string>;
  describeInputs: (initial?: Initial) => InputContext;
  review?: (
    minute: number,
    onSelect: (minute: number) => void,
  ) => ReactNode;
  referencePlan: (index: number) => ReactNode;
  topology: ReactNode;
  evidence: RunEvidencePanels;
};

export function LiveExecution({
  data,
  status,
  sections,
  result,
  runState,
}: {
  data: LiveState | null;
  status: JobStatus | null;
  sections: SingleRunSections;
  result?: SimulationResult | null;
  runState: SingleRunState;
}) {
  const initial = data?.initial;
  const startLoads =
    initial?.initial_network?.observation.loads ??
    data?.cycles[0]?.row.observed?.loads;
  const loadBuses = useMemo(() => {
    if (sections.loadBuses) return sections.loadBuses;
    const buses = new Set<string>();
    const forecast = initial?.input_forecast;
    for (const { bus_id, values } of [
      ...(forecast?.load_p ?? []),
      ...(forecast?.load_q ?? []),
    ]) {
      if (values.some((n) => n !== 0)) buses.add(bus_id);
    }
    for (const { bus, p_mw, q_mvar } of startLoads ?? []) {
      if ([p_mw.low, p_mw.high, q_mvar.low, q_mvar.high].some((n) => n !== 0))
        buses.add(bus);
    }
    return buses;
  }, [sections.loadBuses, initial?.input_forecast, startLoads]);
  const { describeInputs } = sections;
  const inputContext = useMemo(
    () => describeInputs(initial),
    [describeInputs, initial],
  );
  const cycles = data?.cycles ?? [];
  const rawExecution = result?.single_execution?.unified ?? undefined;
  const terminalTolerance = result?.validation_items?.find((item) => item.code === 'SINGLE_HARD_TASK')?.limit;
  const execution = useMemo(
    () => rawExecution && displayExecution(rawExecution),
    [rawExecution],
  );
  const [selected, setSelected] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(250);
  const [view, setView] = useState<RunChapter>(
    status && ['queued', 'running'].includes(status.state)
      ? 'process'
      : 'conditions',
  );
  const executionVisible = view === 'process';
  const minute = selected ?? cycles.length;
  const period = referencePeriod(result?.timeseries ?? [], result?.metadata.dt_hours ?? 0, minute);
  const windows = useMemo(() => recordedPlanningWindows(execution, data?.planningWindows), [execution, data?.planningWindows]);
  const lastWindow = windows.at(-1);
  const end = Math.max(cycles.length, period.end, lastWindow ? lastWindow.start + 1 : 0);
  const cursor = Math.min(minute, cycles.length);
  const waitingForCycle = minute > cycles.length || (!initial && period.end > 0);
  const intervalStart = !execution && selected == null && lastWindow?.start === minute ? minute : Math.max(0, minute - 1);
  const updateMinutes = execution?.update_steps ?? initial?.update_steps ?? result?.single_execution?.policy?.update_minutes;
  const planningWindow = windows.findLast(
    (candidate) => candidate.start <= intervalStart && (
      updateMinutes == null
        ? intervalStart === candidate.start || minute <= cycles.length
        : intervalStart < (Math.floor(candidate.start / updateMinutes) + 1) * updateMinutes
    ),
  );
  const watching = runState === 'running';
  const running =
    watching && !!status && ['queued', 'running'].includes(status.state);
  const stopped =
    status && ['failed', 'cancelled', 'interrupted'].includes(status.state);
  const emptyLabel = result
    ? '本次结果未记录此项数据。'
    : watching && !stopped
      ? '等待完整结果。'
      : status || runState === 'error' || runState === 'cancelled'
        ? '当前无完整结果。'
        : '尚未运行仿真。';
  const missingDetails =
    watching && !stopped
      ? '规划、目标接纳及网络校核等完整证据将在结果生成后显示。'
      : emptyLabel;
  let runNotice: string | undefined;
  if (!result && stopped) {
    runNotice = initial ? '计算已停止，保留已收到的执行记录。' : '计算已停止。';
  } else if (!result && watching) {
    const currentStage = data?.cycles.length
      ? data.message
      : status?.stage_label || data?.message;
    runNotice =
      status?.state === 'succeeded'
        ? '执行已结束，正在读取完整结果。'
        : currentStage || emptyLabel;
  }
  const playbackActive =
    executionVisible && playing && selected != null && selected < end;
  useEffect(() => {
    if (!playbackActive) return;
    const timer = window.setInterval(
      () => setSelected((minute) => Math.min(end, (minute ?? 0) + 1)),
      speed,
    );
    return () => window.clearInterval(timer);
  }, [playbackActive, selected, end, speed]);
  const animated = (running && selected == null) || playbackActive;
  function locate(minute: number) {
    setPlaying(false);
    setSelected(Math.max(0, Math.min(end, Math.round(minute))));
  }
  function selectView(nextView: RunChapter) {
    if (nextView !== 'process') {
      setPlaying(false);
    }
    setView(nextView);
  }
  const inputPlayback = {
    context: inputContext,
    emptyLabel,
    minute: cursor,
    completed: cycles.length,
    rows: cycles.map((c) => c.row),
    onSelect: locate,
  };
  const response = (
    <RunProcessSection headingId="single-execution-heading" title="实际执行">
      <MonitoringPanels
        initial={initial}
        loadBuses={loadBuses}
        cycles={cycles}
        cursor={cursor}
        visible={!waitingForCycle}
        animated={executionVisible && animated}
        emptyLabel={emptyLabel}
        storageEnergyEvents={result?.storage_energy_event_results}
        terminalTolerance={typeof terminalTolerance === 'number' ? terminalTolerance : undefined}
        branchCurrent={
          execution?.steps[cursor - 1]?.cycle_evidence?.endpoint_network
            .branch_current_pu_bounds
        }
        onSelect={locate}
      />
      <RunCommandReceipts
        events={initial?.domain?.device_command_events}
        receipts={waitingForCycle ? undefined : cycles[cursor - 1]?.row.device_command_receipts}
        minute={minute}
        completed={cycles.length}
        onSelect={locate}
      />
      {waitingForCycle ? (
        <ResultPanel title="当前执行周期" id="single-device-response">
          <p>所选分钟尚无执行记录。</p>
        </ResultPanel>
      ) : execution ? (
        <SingleExecutionDetails
          execution={execution}
          playback={{ minute: cursor, onSelect: locate }}
          review={sections.review?.(cursor, locate)}
        />
      ) : (
        <ResultPanel title="详细执行证据">
          <p>{missingDetails}</p>
        </ResultPanel>
      )}
    </RunProcessSection>
  );
  if (result?.local_operation) return <LocalOperationResult key={status?.simulation_id ?? result.metadata.generated_at}
    result={result} evidence={result.local_operation} history={sections.history} network={sections.topology}
    view={view} selectView={selectView} />;
  return (
    <RunResultLayout
      scope="单微网"
      running={running}
      notice={runNotice && codedRegionText(runNotice)}
      error={!result ? data?.error : undefined}
      history={sections.history}
      view={view}
      selectView={selectView}
      conditions={{
        settings: sections.renderConditions(initial),
        inputs: (
          <SingleInputCurves
            domain={initial?.domain}
            total={initial?.total ?? 0}
            forecast={initial?.input_forecast}
            region={result?.metadata.region}
            {...inputPlayback}
          />
        ),
        network: (
          <SingleInitialNetwork
            result={result}
            current={initial}
            firstCycle={cycles[0]}
            preview={sections.initialPreview}
            loadBuses={loadBuses}
            hasRun={Boolean(
              status || result || initial || runState !== 'ready',
            )}
            topology={sections.topology}
          />
        ),
      }}
      process={{
        playback: (
          <SingleProcessPlayback
            windows={windows}
            windowStart={planningWindow?.start}
            position={
              waitingForCycle
                ? `${period.time || clock(minute)} · 第 ${minute} 分钟尚无执行记录 · 已完成 ${cycles.length} 周期`
                : initial && (end > 0 || !result)
                  ? `当前位置 ${period.time || clock(cursor)} · ${cursor} / ${initial.total} 周期 · 已完成 ${cycles.length} / ${initial.total} 周期`
                  : '暂无可回放周期'
            }
            selected={selected}
            completed={cycles.length}
            end={end}
            playing={playbackActive}
            speed={speed}
            onSelect={locate}
            onPlayingChange={setPlaying}
            onFollow={() => {
              setPlaying(false);
              setSelected(null);
            }}
            onSpeedChange={setSpeed}
          />
        ),
        response,
        planning: (
          <RunProcessSection headingId="single-planning-heading" title="参考与滚动计划">
            {sections.referencePlan(period.index)}
            <PlanningWindow
              u={execution}
              window={planningWindow}
              totalMinutes={execution?.requested_steps ?? initial?.total ?? end}
              updateMinutes={updateMinutes}
              onSelect={locate}
              emptyLabel={missingDetails}
            />
            {sections.algorithmFlow && (
              <ResultPanel title="算法模块与数据交接">
                {sections.algorithmFlow}
              </ResultPanel>
            )}
          </RunProcessSection>
        ),
      }}
      evidence={{ ...sections.evidence, verdict: <>{sections.evidence.verdict}
        {result && <ExecutionNetworkPanel assessment={result.execution_network} />}
        {result && (result.daily_power_factor || result.metadata.profile_kind === 'frozen_inventory_profile') &&
          <DailyPowerFactorPanel assessment={result.daily_power_factor} />}
        {result && <ExecutionBillPanel key={status?.simulation_id ?? result.metadata.generated_at} result={result} />}
      </> }}
    />
  );
}

'use client';

import { useEffect, useMemo, useState, type ReactNode } from 'react';
import type { JobStatus, SimulationResult } from '@/shared/api/simulation-client';
import { referencePeriod } from '@/lib/simulation-presentation';
import type { Patent2Inputs } from '@/shared/api/generated/patent2';
import type { ClusterRegionDomain } from '@/shared/api/generated/cluster-live';
import { codedRegionText } from '../../shared/lib/coded-region-display';
import { clusterInputRegions } from '../../shared/lib/input-series';
import { InputCurves, type InputContext } from '../../shared/ui/input-curves';
import {
  Devices,
  Evidence,
  ExecutionCoverage,
  ExecutionStages,
  Reserve,
  Rolling,
} from './run-execution';
import {
  RunProcessSection,
  RunResultLayout,
  type RunChapter,
} from '@/shared/ui/run-result-layout';
import { RunExecutionPlayback } from '@/shared/ui/run-execution-playback';
import { LocalOperationResult } from '@/shared/ui/local-operation-result';
import { RunCommandReceipts } from '../../shared/ui/run-command-receipts';
import { ComputationQualityDetails } from '@/features/computation-quality';
import { ClusterExecutionPanel } from './execution-panel';
import { ClusterCoordinationEvidence, ClusterReferencePlan } from './planning-playback';
import { ClusterConditionsNetwork } from './conditions-network';
import { ClusterNetworkObjectives } from './network-objectives';
import { recordedClusterMembers } from './recorded-members';
import {
  clusterCheckLocation,
  describeStorageEnergyCheck,
  type ClusterCheck,
  type CheckLocation,
} from './check-location';
import type { DescribeRunCheck } from '../../shared/ui/run-verdict';
import { DynamicTrackingDetails } from './dynamic-tracking';
import { ReserveDetails } from './reserve-details';
import { ReserveDeliveryRecord } from './reserve-delivery-record';
import { Inputs } from './run-inputs';
import { useClusterLive, type LiveState } from './run-live';
import {
  archivedInputs,
  executionView,
  keyMinutes,
  sourceLabels,
} from './run-model';
import type { DisplayInputs, ExecutionView } from './run-model';
import styles from '../../shared/ui/execution-workspace.module.css';
import { panelClassName, ResultPanel } from '../../shared/ui/result-panel';
import panel from '../../shared/ui/result-panel.module.css';
import controls from '../../shared/ui/execution-controls.module.css';

type CompletedRun = {
  simulationId: string;
  result: SimulationResult;
};
type RunState = 'ready' | 'running' | 'success' | 'error' | 'cancelled';

type WorkspaceControls = {
  networkOverview?: ReactNode;
  jointPlanning?: boolean;
  archivedPoint?: (elapsed: number) => ReactNode;
  history: ReactNode;
  algorithmFlow?: ReactNode;
  loadBusesByMember?: ReadonlyMap<string, ReadonlySet<string>>;
  renderConditions: (
    inputs: DisplayInputs | null,
    execution?: ExecutionView,
    snapshot?: Patent2Inputs,
  ) => ReactNode;
  describeInputs: (
    inputs: DisplayInputs | null,
    member?: string,
    domain?: ClusterRegionDomain,
    execution?: ExecutionView,
  ) => InputContext;
  report?: ReactNode;
  recordedExecution?: SimulationResult['cluster_execution'];
  renderVerdict: (
    locationLink: (item: ClusterCheck) => ReactNode,
    describeCheck?: DescribeRunCheck,
  ) => ReactNode;
};

export function ClusterRunWorkspace({
  status,
  completed,
  runState,
  ...controls
}: WorkspaceControls & {
  status: JobStatus | null;
  completed?: CompletedRun;
  runState: RunState;
}) {
  const result = completed?.result;
  const final = useMemo(
    () =>
      result?.cluster_execution
        ? executionView(result.cluster_execution)
        : undefined,
    [result],
  );
  const stop =
    Boolean(result) ||
    (runState === 'error' &&
      (status?.state === 'queued' || status?.state === 'running'));
  const live = useClusterLive(status, stop);
  const id = status?.simulation_id ?? completed?.simulationId;
  return (
    <ClusterRunView
      {...controls}
      key={id}
      id={id}
      job={status}
      runState={runState}
      result={result}
      execution={final ?? live?.view}
      live={live}
    />
  );
}

function EvidencePlaceholder({
  id,
  title,
  message,
}: {
  id?: string;
  title: string;
  message: string;
}) {
  return (
    <ResultPanel id={id} title={title}>
      <p className={styles.muted}>{message}</p>
    </ResultPanel>
  );
}

function ClusterRunView({
  id,
  job,
  runState,
  result,
  execution,
  live,
  networkOverview,
  jointPlanning = false,
  archivedPoint,
  history,
  algorithmFlow,
  loadBusesByMember,
  renderConditions,
  describeInputs,
  report,
  recordedExecution,
  renderVerdict,
}: WorkspaceControls & {
  id?: string;
  job: JobStatus | null;
  runState: RunState;
  result?: SimulationResult;
  execution?: ExecutionView;
  live: LiveState | null;
}) {
  const busy = runState === 'running';
  const active = job?.state === 'queued' || job?.state === 'running';
  const stopped =
    job?.state === 'failed' ||
    job?.state === 'cancelled' ||
    job?.state === 'interrupted';
  const idle = !id && runState === 'ready';
  const pending = busy && !stopped;
  const emptyLabel = idle
    ? '尚未运行仿真。'
    : result
      ? '本次结果未记录此项数据。'
      : pending
        ? job?.stage_label || '正在准备本次集群仿真。'
        : '当前无可查看的执行记录。';
  const [tab, setTab] = useState<RunChapter>(active ? 'process' : 'conditions');
  const [roundIndex, setRoundIndex] = useState<number | null>(null);
  const [selected, setSelected] = useState<number | null>(active ? null : 0);
  const [memberSelection, setMemberSelection] = useState<{
    member?: string;
    storageId?: string;
  }>({});
  const [playback, setPlayback] = useState<'execution' | 'coordination' | null>(null);
  const setPlaying = (playing: boolean) =>
    setPlayback((current) =>
      playing ? 'execution' : current === 'execution' ? null : current,
    );
  const setCoordinationPlaying = (playing: boolean) =>
    setPlayback((current) =>
      playing ? 'coordination' : current === 'coordination' ? null : current,
    );
  const joint = execution?.algorithm_version
    ? execution.algorithm_version === 'fleet-joint-interval-v1'
    : jointPlanning;
  const [speed, setSpeed] = useState(600);
  const example = result?.patent2_evidence?.inputs ?? live?.example;
  const inputs = useMemo(
    () =>
      result?.cluster_inputs ??
      live?.inputs ??
      (example
        ? archivedInputs(
            example,
            result ? result.metadata.dt_hours * 60 : undefined,
          )
        : null),
    [result, live?.inputs, example],
  );
  const regions = useMemo(
    () => clusterInputRegions(inputs, execution),
    [inputs, execution],
  );
  const memberNames = regions.length
    ? regions.map(({ name }) => name)
    : recordedClusterMembers(result ?? null);
  const member = memberSelection.member;
  const viewedMember = member && memberNames.includes(member) ? member : memberNames[0];
  const memberInputs = inputs?.regions.find(
    ({ name }) => name === viewedMember,
  );
  const loadBuses =
    loadBusesByMember?.get(viewedMember ?? '') ??
    new Set(
      [
        ...Object.entries(memberInputs?.load_p_mw ?? {}),
        ...Object.entries(memberInputs?.load_q_mvar ?? {}),
      ]
        .filter(([, samples]) => samples.some((value) => value !== 0))
        .map(([bus]) => bus),
    );
  const memberDomain = execution?.safety?.domain.regions.find(
    (region) => region.region === viewedMember,
  );
  const inputContext = describeInputs(
    inputs,
    viewedMember,
    memberDomain,
    execution,
  );
  const end = execution?.safety?.steps?.length ?? 0;
  const total =
    inputs?.duration_minutes ??
    (live?.total || undefined) ??
    (result
      ? Math.round(result.metadata.steps * result.metadata.dt_hours * 60)
      : undefined);
  const elapsed = selected ?? end;
  const reference = result ? undefined : live?.reference;
  const points = result?.cluster_timeseries.length ? result.cluster_timeseries : result?.timeseries ?? reference?.points ?? [];
  const period = referencePeriod(points, result?.metadata.dt_hours ?? (reference?.interval_minutes ?? 0) / 60, elapsed);
  const lastWindow = execution?.rolling_updates?.at(-1);
  const playbackEnd = Math.max(end, period.end, lastWindow ? lastWindow.start_minute + 1 : 0);
  const minute = Math.min(elapsed, end);
  const waitingForMinute = elapsed > end || (!execution?.safety && playbackEnd > 0);
  const playingNow =
    tab === 'process' &&
    playback === 'execution' &&
    selected != null &&
    selected < playbackEnd;
  let runNotice: string | undefined;
  if (!result && stopped) {
    runNotice = execution?.safety
      ? '计算已停止，保留已收到的执行记录。'
      : '计算已停止，暂无分钟记录。';
  } else if (!result && pending) {
    runNotice =
      job?.state === 'succeeded'
        ? '执行已结束，正在读取完整结果。'
        : job?.stage_label ||
          (execution?.safety ? '随任务更新已提交的分钟记录。' : emptyLabel);
  }
  useEffect(() => {
    if (!playingNow) return;
    const timer = setTimeout(() => setSelected(elapsed + 1), speed);
    return () => clearTimeout(timer);
  }, [playingNow, elapsed, speed]);
  function select(next: number) {
    setSelected(Math.max(0, Math.min(playbackEnd, Math.round(next))));
    setPlaying(false);
  }
  function selectWindow(firstMinute: number) {
    setSelected(firstMinute);
    setPlaying(false);
  }
  function selectTab(next: RunChapter) {
    if (next !== 'process') setPlayback(null);
    setTab(next);
  }
  function selectMember(member: string, storageId?: string) {
    setMemberSelection({ member, storageId });
  }
  function inspect(location: CheckLocation) {
    selectTab('process');
    setPlayback(null);
    if (location.view === 'coordination') {
      const index = result?.admm_history.findIndex(
        ({ iteration }) => iteration === location.round,
      );
      if (index != null && index >= 0) setRoundIndex(index);
    }
    if (location.member) selectMember(location.member, location.storageId);
    if (location.selectWindow && location.replayMinute != null) {
      selectWindow(location.replayMinute);
    } else if (
      location.replayMinute != null &&
      execution?.safety?.steps?.[location.replayMinute - 1]?.minute ===
        location.replayMinute - 1
    )
      select(location.replayMinute);
    window.setTimeout(() => {
      const element = document.getElementById(location.target);
      if (!element) return;
      for (
        let details = element.closest('details');
        details;
        details = details.parentElement?.closest('details') ?? null
      ) {
        details.open = true;
      }
      element.focus({ preventScroll: true });
      element.scrollIntoView?.({ block: 'center' });
    }, 0);
  }
  const memberPicker = (
    <label className={controls.controls}>
      查看成员{' '}
      <select
        aria-label="查看集群执行成员"
        disabled={!memberNames.length}
        value={viewedMember ?? ''}
        onChange={(event) => selectMember(event.target.value)}
      >
        {!memberNames.length && <option value="">—</option>}
        {memberNames.map((name) => (
          <option key={name}>{name}</option>
        ))}
      </select>
    </label>
  );
  const playbackPanel = (
    <RunExecutionPlayback
      position={
        waitingForMinute
          ? `${period.time && period.time + ' · '}第 ${elapsed} 分钟尚无执行记录 · 已完成 ${end} min`
          : end > 0
            ? `${period.time && period.time + ' · '}${minute} min 完成节点 · 已完成 ${end}${total == null ? '' : ` / ${total}`} min`
            : '暂无可回放分钟'
      }
      selected={selected}
      completed={end}
      end={playbackEnd}
      playing={playingNow}
      speed={speed}
      onSelect={select}
      onPlayingChange={setPlaying}
      onFollow={() => {
        setPlaying(false);
        setSelected(null);
      }}
      onSpeedChange={setSpeed}
      tools={memberPicker}
    >
      {execution && end > 0 && (
        <>
          <div className={controls.controls} aria-label="集群执行关键节点">
            {keyMinutes(execution).map((point) => (
              <button
                type="button"
                key={point}
                aria-pressed={minute === point}
                onClick={() => select(point)}
              >
                {point} min
              </button>
            ))}
          </div>
          <div className={styles.timeline} aria-label="实际动作来源">
            {(execution.safety?.steps ?? []).map((row) => (
              <button
                type="button"
                key={row.minute}
                data-kind={row.source}
                aria-pressed={minute === row.minute + 1}
                aria-label={`${row.minute}到${row.minute + 1}分钟：${sourceLabels[row.source]}`}
                onClick={() => select(row.minute + 1)}
              />
            ))}
          </div>
        </>
      )}
    </RunExecutionPlayback>
  );
  const tasks = (
    <>
      {execution ? (
        <Reserve
          execution={execution}
          final={!!result}
          minute={minute}
          onSelect={select}
        />
      ) : (
        <EvidencePlaceholder title="双向备用" message={emptyLabel} />
      )}
      {result?.cluster_execution && (
        <ReserveDetails execution={result.cluster_execution} />
      )}
    </>
  );
  if (result?.local_operation) return <LocalOperationResult key={id} result={result} evidence={result.local_operation}
    history={history} network={networkOverview} view={tab} selectView={selectTab} />;
  return (
    <RunResultLayout
      scope="集群"
      running={active}
      notice={runNotice && codedRegionText(runNotice)}
      error={!result && live?.error ? codedRegionText(live.error) : undefined}
      history={history}
      view={tab}
      selectView={selectTab}
      conditions={{
        settings: renderConditions(inputs, execution, example),
        tools: memberPicker,
        inputs: (
          <InputCurves
            panelClassName={panelClassName}
            titleClassName={panel.title}
            context={inputContext}
            emptyLabel={emptyLabel}
            regions={regions.filter(({ name }) => name === viewedMember)}
            minute={minute}
            completed={end}
            onSelect={select}
          />
        ),
        network:
          inputs && memberInputs ? (
            <Inputs inputs={inputs} minute={minute} member={viewedMember} />
          ) : (
            <ClusterConditionsNetwork
              result={result ?? null}
              member={viewedMember}
              emptyLabel={emptyLabel}
            />
          ),
        additional: (
          <ResultPanel title="集群网络与成员" label="集群网络与成员">
            {networkOverview ?? (
              <p>
                {memberNames.length
                  ? memberNames.join('、')
                  : '未记录集群成员及接线。'}
              </p>
            )}
          </ResultPanel>
        ),
      }}
      process={{
        playback: playbackPanel,
        planning: (
          <RunProcessSection headingId="cluster-planning-heading" title="参考与滚动计划">
            <ClusterReferencePlan
              result={result ?? null}
              busy={busy}
              periodIndex={period.index}
              reference={reference?.points}
              emptyLabel={emptyLabel}
              archivedPoint={archivedPoint?.(elapsed)}
            />
            <Rolling
              joint={joint}
              execution={execution}
              minute={elapsed}
              onSelect={selectWindow}
              emptyLabel={emptyLabel}
            />
            {algorithmFlow && (
              <ResultPanel title="算法模块与数据交接">
                {algorithmFlow}
              </ResultPanel>
            )}
            {!joint && (
              <ClusterCoordinationEvidence
                result={result ?? null}
                busy={busy}
                cursor={roundIndex}
                onPositionChange={setRoundIndex}
                playing={playback === 'coordination'}
                onPlayingChange={setCoordinationPlaying}
                emptyLabel={emptyLabel}
              />
            )}
          </RunProcessSection>
        ),
        response: (
          <RunProcessSection headingId="cluster-execution-heading" title="实际执行">
            {execution?.safety && !waitingForMinute ? (
              <Devices
                execution={execution}
                minute={minute}
                loadBuses={loadBuses}
                onSelect={select}
                member={viewedMember}
                storage={{
                  id: member === viewedMember ? memberSelection.storageId : undefined,
                  onSelect: (storageId) => setMemberSelection({ member: viewedMember, storageId }),
                  events: result?.storage_energy_event_results,
                }}
                animated={
                  tab === 'process' &&
                  (playingNow || (busy && active && selected === null))
                }
                onInspectMember={(name) => {
                  select(minute);
                  if (name !== viewedMember) selectMember(name);
                  window.setTimeout(() => {
                    document.getElementById('cluster-member-devices')?.focus();
                  }, 0);
                }}
              />
            ) : (
              <>
                <EvidencePlaceholder
                  title="成员 PCC 对照"
                  message={waitingForMinute ? '所选分钟尚无执行记录。' : emptyLabel}
                />
                <EvidencePlaceholder
                  id="cluster-device-response"
                  title="分钟执行：指令 → 设备响应 → 电量积分"
                  message={waitingForMinute ? '所选分钟尚无执行记录。' : emptyLabel}
                />
              </>
            )}
            <RunCommandReceipts
              events={execution?.safety?.domain.device_command_events}
              receipts={waitingForMinute ? undefined : execution?.safety?.steps?.[minute - 1]?.device_command_receipts}
              minute={elapsed}
              completed={end}
              onSelect={select}
            />
            {recordedExecution && (
              <>
                <ReserveDeliveryRecord
                  execution={recordedExecution}
                  minute={elapsed}
                  onSelect={select}
                />
                <ExecutionStages stages={recordedExecution.stages} />
              </>
            )}
            {result?.cluster_objectives && <ClusterNetworkObjectives report={result.cluster_objectives} />}
            {result?.cluster_execution && (
              <DynamicTrackingDetails
                regions={
                  result.cluster_execution.stages.find(
                    (stage) => stage.stage === 'minute',
                  )?.regions ?? []
                }
                policy={result.cluster_execution.policy.dynamic_tracking}
              />
            )}
          </RunProcessSection>
        ),
      }}
      tasks={tasks}
      evidence={{
        scope: (
          <>
            {result?.cluster_validation?.scope === 'reference_only' && (
              <p className={styles.notice}>
                已校核集中式参考与协调计划。分布式执行未校核。
              </p>
            )}
            {result?.cluster_execution && (
              <p className={styles.notice}>
                校核范围：协调计划、日内与分钟级执行
              </p>
            )}
            {result &&
              !result.cluster_validation &&
              !result.cluster_execution && (
                <p className={styles.notice}>
                  历史结果未记录集群校核范围，不能确认执行安全
                </p>
              )}
          </>
        ),
        verdict: renderVerdict(
          (item) => {
            const location = result && clusterCheckLocation(item, result);
            return location && (
              <button type="button" onClick={() => inspect(location)}>
                查看{location.description}
              </button>
            );
          },
          (item) => result && describeStorageEnergyCheck(item, result),
        ),
        quality: (
          <ComputationQualityDetails
            mode="cluster"
            quality={result?.computation_quality}
            execution={result?.cluster_execution}
            emptyLabel={emptyLabel}
          />
        ),
        details: (
          <>
            <Evidence
              result={result}
              emptyLabel={pending && !result ? '等待完整结果。' : emptyLabel}
            />
            <ClusterExecutionPanel
              execution={result?.cluster_execution}
              hasResult={Boolean(result)}
              emptyLabel={emptyLabel}
            />
            {result && <ExecutionCoverage result={result} total={total} />}
          </>
        ),
        report,
      }}
    />
  );
}

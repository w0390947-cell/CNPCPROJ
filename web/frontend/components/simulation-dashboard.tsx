'use client';
import Link from 'next/link';
import { AlgorithmFlow } from '@/features/algorithm-flow';
import { codedRegionDisplay, codedRegionText } from '../shared/lib/coded-region-display';
import { download } from '../shared/lib/download';
import { summarizeLocalOperation } from '../shared/lib/local-operation-summary';
import {
  SingleExecutionPanel,
  SingleReferencePlan,
  SingleRunEvidence,
} from '@/features/single-execution';
import {
  AlertTriangle,
  FlaskConical,
  LoaderCircle,
  Settings2,
  Square,
} from 'lucide-react';
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import { useRouter } from 'next/navigation';
import { SingleMicrogridTopology } from '@/features/network-topology';
import { ActivePowerChart } from '@/features/active-power-chart';
import workspace from '@/shared/ui/scientific-workspace.module.css';
import { ComputationQualityDetails } from '@/features/computation-quality';
import { RunVerdict, type DescribeRunCheck } from '@/shared/ui/run-verdict';
import {
  compactRunStatus,
  jobProgressPresentation,
  RunStatus,
  type RunState,
} from '@/features/simulation-progress';
import { Button } from '@/components/ui/button';
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from '@/components/ui/sheet';
import {
  ClusterRunWorkspace,
  ClusterStartupDetails,
} from '@/features/cluster-coordination';
import {
  cancelSimulation,
  SimulationCancelledError,
  getHealth,
  getSimulation,
  getSimulationResult,
  waitForSimulationStatus,
  type JobStatus,
  type ResearchResultSelection,
  type ScenarioType,
  type SimulationResult,
} from '@/shared/api/simulation-client';
import {
  referencePeriod,
} from '@/lib/simulation-presentation';
import {
  PlatformHeader,
  PlatformNavigation,
} from '@/shared/ui/platform-chrome';
import { simulationPages } from '@/shared/lib/simulation-pages';
import {
  RecordedPlanPoint,
  InventoryClusterOverview,
  RunConditions,
  caseLoadBuses,
  runInputContext,
  ResearchRunReport,
  ResearchRunSetup,
  RunEvidenceNotice,
  RunHistory,
  SingleCycleReview,
  useResearchRun,
  useRunEvidence,
  useRunHistory,
} from '@/features/research-lab';
type ViewKey = 'overview' | ScenarioType;
type CompletedSimulation = {
  simulationId: string;
  result: SimulationResult;
};
async function readCompletedSimulation(
  id: string,
  scenario: ScenarioType,
  signal: AbortSignal,
  selection?: ResearchResultSelection,
) {
  const result = await getSimulationResult(id, signal, selection);
  signal.throwIfAborted();
  if (result.metadata.scenario_type !== scenario)
    throw new Error('此任务不属于当前场景，请使用原场景页面打开。');
  return result;
}
const subscribeHydration = () => () => {};
const clientMounted = () => true;
const serverMounted = () => false;
// SPA 内只记住结果引用；刷新由 URL 中的 simulation ID 恢复，不缓存或伪造结果。
const knownSimulationIds: Partial<Record<ScenarioType, string>> = {};
const viewConfig: Record<
  ViewKey,
  {
    title: string;
    scenario: ScenarioType;
    action: string;
  }
> = {
  overview: {
    title: '集群协调',
    scenario: 'cluster_coordination',
    action: '运行集群仿真',
  },
  single_microgrid: {
    title: '单微网源网荷储优化',
    scenario: 'single_microgrid',
    action: '运行',
  },
  cluster_coordination: {
    title: '集群协调',
    scenario: 'cluster_coordination',
    action: '运行',
  },
};

export default function SimulationDashboard({
  initialView = 'cluster_coordination',
}: {
  initialView?: ViewKey;
}) {
  const router = useRouter();
  const mounted = useSyncExternalStore(
    subscribeHydration,
    clientMounted,
    serverMounted,
  );
  const [serviceStatus, setServiceStatus] = useState<
    'checking' | 'online' | 'offline'
  >('checking');
  const selectedView =
    initialView === 'overview' ? 'cluster_coordination' : initialView;
  const research = useResearchRun(selectedView);
  const { selected: selectedCase, submit: submitResearch } = research;
  const [completedSimulations, setCompletedSimulations] = useState<
    Partial<Record<ScenarioType, CompletedSimulation>>
  >({});
  const [runState, setRunState] = useState<RunState>('ready');
  const [resultReadAttempt, setResultReadAttempt] = useState(0);
  const submittedSelection = useRef<{ id: string; selection: ResearchResultSelection } | undefined>(undefined);
  const [runMessage, setRunMessage] = useState('');
  const [jobStatus, setJobStatus] = useState<JobStatus | null>(null);
  const [isCancelling, setIsCancelling] = useState(false);
  const [cancelError, setCancelError] = useState('');
  const activeSimulationId = useRef<string | null>(null);
  const runLock = useRef(false);
  const subscription = useRef<AbortController | null>(null);
  const [validationFilter, setValidationFilter] = useState<'all' | 'failed'>(
    'all',
  );
  const activeView = viewConfig[selectedView];
  const completedSimulation = completedSimulations[activeView.scenario];
  const singlePage = selectedView === 'single_microgrid';
  const clusterPage = selectedView === 'cluster_coordination';
  const canStartRun = serviceStatus === 'online' && Boolean(submitResearch);
  const showingPrevious = completedSimulation && (
    jobStatus ? completedSimulation.simulationId !== jobStatus.simulation_id :
      runState === 'running' || runState === 'error' || runState === 'cancelled'
  );
  const currentRecord = showingPrevious ? undefined : completedSimulation;
  const displayRecord = useMemo(() => {
    if (!currentRecord) return currentRecord;
    const profile = currentRecord.result.metadata.profile_kind;
    // The result endpoint admits these inventory records only on the local editor surface.
    if (profile === 'frozen_inventory_profile' || profile === 'archived_interval_dispatch' || profile === 'fleet_joint_interval' || profile === 'local-pv-v1')
      return currentRecord;
    return { ...currentRecord, result: codedRegionDisplay(currentRecord.result) };
  }, [currentRecord]);
  const simulation = displayRecord?.result ?? null;
  const resultPlaceholder = simulation
    ? '本次结果未记录此项数据。'
    : runState === 'running'
      ? jobStatus?.local_operation_incomplete ? '正在读取已保存的运行记录。' : '等待完整结果。'
      : runState === 'ready'
        ? '尚未运行仿真。'
        : '当前无完整结果。';
  const isResearchResult = simulation?.metadata.profile_kind === 'research_forecast_hold' || simulation?.metadata.profile_kind === 'frozen_inventory_profile' || simulation?.metadata.profile_kind === 'local-pv-v1';
  const history = useRunHistory(selectedView, jobStatus);
  const selectedRunId = jobStatus?.simulation_id ?? currentRecord?.simulationId;
  const algorithmFlow = (
    <AlgorithmFlow
      key={selectedRunId ?? selectedView}
      id={selectedRunId}
      scenario={selectedView}
      live={runState === 'running' && (jobStatus?.state === 'queued' || jobStatus?.state === 'running')}
      online={serviceStatus === 'online'}
      legacy={simulation?.metadata.formulation === 'legacy_milp'}
    />
  );
  const researchRunId = jobStatus?.result_kind !== 'hourly_dispatch' && simulation?.metadata.profile_kind !== 'archived_interval_dispatch' && (isResearchResult || history.entries?.some(
    (entry) => entry.simulation_id === selectedRunId && entry.research,
  )) ? selectedRunId : undefined;
  const researchRecord = useRunEvidence(
    researchRunId, selectedView, jobStatus, currentRecord?.result,
  );
  const verifiedRun = researchRecord.evidence;
  const runInput = verifiedRun?.input;
  const runCase = runInput && runInput.research_version !== 3 && runInput.research_version !== 4
    ? runInput.case : undefined;
  const loadBusesByRegion = useMemo(() => caseLoadBuses(runCase), [runCase]);
  const recordedResult = verifiedRun?.result;
  function exportResult() {
    if (!currentRecord) return;
    void download(
      `oilfield-${activeView.scenario}-${currentRecord.simulationId}.json`,
      JSON.stringify(currentRecord.result, null, 2),
    );
  }
  const runSimulation = useCallback(
    async (
      submit: () => Promise<JobStatus>,
      selection: ResearchResultSelection,
    ) => {
      if (runLock.current || activeSimulationId.current) return null;
      runLock.current = true;
      const controller = new AbortController();
      subscription.current = controller;
      setRunState('running');
      setCancelError('');
      setRunMessage('正在创建独立仿真任务…');
      setJobStatus(null);
      setValidationFilter('all');
      let completed = false;
      try {
        const scenario = activeView.scenario;
        const created = await submit();
        controller.signal.throwIfAborted();
        activeSimulationId.current = created.simulation_id;
        submittedSelection.current = { id: created.simulation_id, selection };
        setJobStatus(created);
        const sessionUrl = new URL(window.location.href);
        sessionUrl.searchParams.set('simulation', created.simulation_id);
        window.history.replaceState(null, '', sessionUrl);
        const onStatus = (status: JobStatus) => {
          if (controller.signal.aborted || status.simulation_id !== created.simulation_id) return;
          setJobStatus(status);
          setRunMessage(status.stage_label ?? '正在运行仿真任务…');
        };
        await waitForSimulationStatus(
          created,
          onStatus,
          350,
          controller.signal,
        );
        completed = true;
        const result = await readCompletedSimulation(created.simulation_id, scenario, controller.signal, selection);
        setCompletedSimulations((existing) => ({
          ...existing,
          [scenario]: { simulationId: created.simulation_id, result },
        }));
        knownSimulationIds[scenario] = created.simulation_id;
        setRunState('success');
        return result;
      } catch (error) {
        if (controller.signal.aborted) return null;
        if (error instanceof SimulationCancelledError) {
          setRunState('cancelled');
          setRunMessage('仿真已安全取消');
        } else {
          setRunState('error');
          setRunMessage(error instanceof Error ? error.message : completed ? '读取仿真结果失败' : '仿真失败');
        }
        return null;
      } finally {
        runLock.current = false;
        activeSimulationId.current = null;
        setIsCancelling(false);
      }
    },
    [activeView.scenario],
  );
  const runSelected = useCallback(() => {
    if (!selectedCase || !submitResearch) return Promise.resolve(null);
    return runSimulation(submitResearch, {
      caseId: selectedCase.case_id,
      revision: selectedCase.input_sha256,
    });
  }, [runSimulation, selectedCase, submitResearch]);
  async function cancelRun() {
    const simulationId = activeSimulationId.current;
    if (!simulationId || isCancelling) return;
    setIsCancelling(true);
    setCancelError('');
    setRunMessage('正在取消独立仿真进程…');
    try {
      const status = await cancelSimulation(simulationId);
      setJobStatus((current) => current?.simulation_id === simulationId ? status : current);
    } catch (error) {
      if (activeSimulationId.current !== simulationId) return;
      const message = error instanceof Error ? error.message : '取消仿真失败';
      setRunMessage(message);
      setCancelError(message);
      setIsCancelling(false);
    }
  }
  useEffect(() => {
    let alive = true;
    const check = () =>
      getHealth().then(
        (health) => {
          if (alive)
            setServiceStatus(health.status === 'ok' ? 'online' : 'offline');
        },
        () => {
          if (alive) setServiceStatus('offline');
        },
      );
    void check();
    const interval = window.setInterval(check, 15000);
    return () => {
      alive = false;
      window.clearInterval(interval);
      subscription.current?.abort();
    };
  }, []);
  useEffect(() => {
    const simulationId = new URL(window.location.href).searchParams.get(
      'simulation',
    );
    if (!simulationId) return;
    const scenario = viewConfig[initialView].scenario;
    let alive = true;
    const controller = new AbortController();
    async function hydrateSession() {
      subscription.current = controller;
      setRunState('running');
      setRunMessage('正在恢复仿真会话…');
      activeSimulationId.current = simulationId;
      let completed = false;
      try {
        const status = await getSimulation(simulationId!);
        if (!alive) return;
        if (status.simulation_id !== simulationId)
          throw new Error('读取的任务状态与本次仿真不一致。');
        setJobStatus(status);
        if (status.state !== 'succeeded')
          await waitForSimulationStatus(
                status,
                (update) => {
                  if (!alive || update.simulation_id !== simulationId) return;
                  setJobStatus(update);
                  setRunMessage(update.stage_label ?? '正在恢复仿真会话…');
                },
                350,
                controller.signal,
              );
        completed = true;
        const context = submittedSelection.current;
        const result = await readCompletedSimulation(
          simulationId!, scenario, controller.signal,
          context?.id === simulationId ? context.selection : undefined,
        );
        if (!alive) return;
        setCompletedSimulations((existing) => ({
          ...existing,
          [scenario]: { simulationId: simulationId!, result },
        }));
        knownSimulationIds[scenario] = simulationId!;
        setRunState('success');
        if (result.local_operation)
          setRunMessage(result.local_operation.failure ?? summarizeLocalOperation(result.local_operation).headline);
        else
          setRunMessage(`任务已完成 · ${result.executive_summary.headline}`);
      } catch (error) {
        if (!alive) return;
        setRunState(
          error instanceof SimulationCancelledError ? 'cancelled' : 'error',
        );
        setRunMessage(
          error instanceof Error ? error.message : completed ? '读取仿真结果失败' : '恢复仿真会话失败',
        );
      } finally {
        if (activeSimulationId.current === simulationId)
          activeSimulationId.current = null;
      }
    }
    void Promise.resolve().then(() => {
      if (!alive) return;
      void hydrateSession();
    });
    return () => {
      alive = false;
      controller.abort();
    };
  }, [initialView, resultReadAttempt]);
  useEffect(() => {
    type ToolContext = {
      registerTool?: (
        tool: object,
        options?: {
          signal?: AbortSignal;
        },
      ) => void | Promise<void>;
    };
    const context = (
      document as Document & {
        modelContext?: ToolContext;
      }
    ).modelContext;
    if (!context?.registerTool) return;
    const lifecycle = new AbortController();
    void Promise.resolve(
      context.registerTool(
        {
          name: 'run_quick_simulation',
          title: '运行当前场景仿真',
          description: `真实运行“${activeView.title}”场景，并将求解结果更新到当前驾驶舱。`,
          inputSchema: {
            type: 'object',
            properties: {},
            additionalProperties: false,
          },
          annotations: { readOnlyHint: false, untrustedContentHint: false },
          execute: async () => {
            const result = await runSelected();
            if (!result) return { completed: false };
            if (result.local_operation)
              return { completed: !result.local_operation.failure };
            return {
              completed: true,
              passed: result.executive_summary.overall_passed,
              points: result.timeseries.length,
            };
          },
        },
        { signal: lifecycle.signal },
      ),
    ).catch(() => undefined);
    return () => lifecycle.abort();
  }, [activeView.title, runSelected]);
  const jobProgress = jobProgressPresentation(
    jobStatus,
    runState === 'running' && serviceStatus === 'online' && !isCancelling,
  );
  const terminalError =
    !simulation &&
    jobStatus &&
    ['failed', 'cancelled', 'interrupted'].includes(jobStatus.state)
      ? jobStatus.error_message
      : undefined;
  const runError =
    (runState === 'error' ? runMessage : runState === 'running' ? cancelError : '') ||
    terminalError;
  const runHistory = (
    <RunHistory
      key={selectedView}
      scenario={selectedView}
      selectedId={selectedRunId}
      incompleteId={simulation?.local_operation?.failure ? selectedRunId : undefined}
      entries={history.entries}
      error={history.error}
    />
  );
  const runConditionsState =
    !selectedRunId && !simulation && runState === 'ready'
      ? 'idle'
      : !simulation &&
          runState === 'running' &&
          jobStatus?.state !== 'failed' &&
          jobStatus?.state !== 'cancelled' &&
          jobStatus?.state !== 'interrupted'
        ? 'pending'
        : 'settled';
  const runConditionsProps = {
    id: selectedRunId,
    name: jobStatus?.name ?? simulation?.request.name,
    result: simulation,
    state: runConditionsState,
    record: researchRunId ? researchRecord : undefined,
  } as const;
  const researchReport = researchRunId && (
    verifiedRun
      ? verifiedRun.status.state !== 'succeeded' || verifiedRun.result || runState !== 'running'
        ? <ResearchRunReport key={researchRunId} evidence={verifiedRun} />
        : <output>{verifiedRun.status.local_operation_incomplete
          ? '仿真未完成，正在读取已保存的运行记录。'
          : '任务已完成，正在读取完整结果。'}</output>
      : <RunEvidenceNotice error={researchRecord.error} retry={researchRecord.retry} />
  );
  const historyMenu = (
    <>
      {showingPrevious && completedSimulation && (
        <Link
          href={`${simulationPages[selectedView].href}?simulation=${encodeURIComponent(completedSimulation.simulationId)}`}
          target="_blank"
          rel="noopener"
          prefetch={false}
        >
          {completedSimulation.result.local_operation?.failure ? '查看上一次运行结果' : '查看上一次完成的结果'}
        </Link>
      )}
      {runHistory}
    </>
  );
  const renderResearchVerdict = (
    renderLocation?: (item: SimulationResult['validation_items'][number]) => ReactNode,
    describeCheck?: DescribeRunCheck,
  ) => (
    <RunVerdict
      result={simulation}
      emptyLabel={resultPlaceholder}
      failedOnly={validationFilter === 'failed'}
      onToggleFilter={() => setValidationFilter((filter) => filter === 'all' ? 'failed' : 'all')}
      onExport={exportResult}
      anchorPrefix={clusterPage ? 'cluster' : 'single'}
      renderLocation={renderLocation}
      describeCheck={describeCheck}
    />
  );
  return (
    <main className={`control-room ${workspace.scope} ${workspace.palette} ${!simulation ? 'awaiting-result' : ''}`}>
      <a className="skip-link" href="#simulation-workspace">
        跳到仿真工作区
      </a>
      <PlatformHeader
        statusContent={
          <RunStatus
            {...compactRunStatus(
              serviceStatus, runState, jobStatus?.state, isCancelling,
              Boolean(simulation?.local_operation?.failure),
            )}
            windowProgress={jobProgress.windowProgress}
          />
        }
        status={serviceStatus}
        statusLabel={
          serviceStatus === 'online'
            ? '求解服务在线'
            : serviceStatus === 'offline'
              ? '求解服务离线'
              : '正在检查服务'
        }
      />

      <PlatformNavigation
        activeItem={selectedView}
        isItemDisabled={(item) =>
          runState === 'running' && item.id !== 'research' && item.id !== 'settings'
        }
        onNavigate={(item) => {
          if (item.id === selectedView) return;
          if (item.id === 'research' || item.id === 'settings') {
            router.push(item.href);
            return;
          }
          setRunState('ready');
          setJobStatus(null);
          const sessionId = knownSimulationIds[item.id];
          router.push(
            `${item.href}${sessionId ? `?simulation=${encodeURIComponent(sessionId)}` : ''}`,
          );
        }}
      />

      <section
        aria-label={activeView.title}
        className="workspace"
        id="simulation-workspace"
        tabIndex={-1}
      >
        <header className={workspace.toolbar}>
          <div className="run-actions">
            <Sheet>
              <SheetTrigger
                render={
                  <Button
                    className="config-button"
                    disabled={runState === 'running'}
                    variant="outline"
                  />
                }
              >
                <Settings2 />
                算例与仿真参数
              </SheetTrigger>
              <SheetContent className={`simulation-config-sheet ${workspace.palette}`}>
                <SheetHeader>
                  <SheetTitle>仿真运行配置</SheetTitle>
                  <SheetDescription>
                    参数用于下一次仿真；修改参数不会改变已生成的结果。
                  </SheetDescription>
                </SheetHeader>
                <div className="config-body">
                  <ResearchRunSetup setup={research} />
                </div>
                <SheetFooter>
                  <SheetClose
                    render={<Button className="run-button" />}
                    disabled={runState === 'running' || !canStartRun}
                    onClick={() => {
                      void runSelected();
                    }}
                  >
                    <FlaskConical />
                    {activeView.action}
                  </SheetClose>
                </SheetFooter>
              </SheetContent>
            </Sheet>
            {runState === 'running' && (
              <Button
                className="run-button cancel-button"
                disabled={!jobStatus || isCancelling}
                onClick={cancelRun}
              >
                {isCancelling ? <LoaderCircle className="spin" /> : <Square />}
                {isCancelling ? '正在取消' : '取消仿真'}
              </Button>
            )}
          </div>
        </header>

        {runError && (
          <div className="context-strip run-error" role="alert">
            <AlertTriangle size={17} aria-hidden="true" />
            <span>{codedRegionText(runError)}</span>
            {runState === 'error' && jobStatus?.state === 'succeeded' && (
              <Button variant="ghost" size="sm" onClick={() => setResultReadAttempt((attempt) => attempt + 1)}>
                重新读取结果
              </Button>
            )}
          </div>
        )}

        {clusterPage && (
          <ClusterRunWorkspace
            status={jobStatus}
            completed={displayRecord}
            runState={runState}
            jointPlanning={runInput?.research_version === 4}
            networkOverview={runInput?.research_version === 4
              ? <InventoryClusterOverview catalog={runInput.case.network} />
              : !displayRecord && !jobStatus && research.initialPreview && <>
                <label>启动预览区域 <select value={research.previewRegion} onChange={e => research.selectPreviewMember(e.target.value)}>
                  {research.selected?.regions.map(name => <option key={name}>{name}</option>)}
                </select></label>
                {research.initialPreview.data?.initial_network.startup
                  ? <ClusterStartupDetails name={research.initialPreview.data.region}
                      devices={research.initialPreview.data.devices} initial={research.initialPreview.data.initial}
                      startup={research.initialPreview.data.initial_network.startup} />
                  : <p>{research.initialPreview.error ?? '正在计算集群联合起点…'}</p>}
              </>}
            archivedPoint={(elapsed) => recordedResult && <RecordedPlanPoint point={
              recordedResult.timeseries[referencePeriod(recordedResult.timeseries, recordedResult.metadata.dt_hours, elapsed).index]
            } />}
            history={historyMenu}
            algorithmFlow={algorithmFlow}
            loadBusesByMember={loadBusesByRegion}
            renderVerdict={renderResearchVerdict}
            renderConditions={(inputs, execution, snapshot) => (
              <RunConditions
                {...runConditionsProps}
                scenario="cluster_coordination"
                clusterInputs={inputs}
                clusterExecution={execution}
                snapshot={snapshot}
              />
            )}
            describeInputs={(inputs, member, domain, execution) =>
              runInputContext({
                scenario: 'cluster_coordination',
                result: simulation,
                frozen: verifiedRun?.input,
                clusterInputs: inputs,
                clusterExecution: execution,
                member,
                memberDomain: domain,
              })
            }
            report={researchReport}
            recordedExecution={recordedResult?.cluster_execution}

          />
        )}
        {singlePage && (
          <SingleRunEvidence
            status={jobStatus}
            completed={displayRecord}
            runState={runState}
            sections={{
              history: historyMenu,
              algorithmFlow,
              initialPreview: research.initialPreview,
              loadBuses: loadBusesByRegion.get(
                verifiedRun?.input.request.region ?? '',
              ),
              renderConditions: (initial) => (
                <RunConditions
                  {...runConditionsProps}
                  scenario="single_microgrid"
                  initial={initial}
                />
              ),
              describeInputs: (initial) => runInputContext({
                scenario: 'single_microgrid',
                result: simulation,
                frozen: verifiedRun?.input,
                initial,
              }),
              review: recordedResult
                ? (minute, onSelect) => (
                    <SingleCycleReview
                      result={recordedResult}
                      input={verifiedRun.input}
                      minute={minute}
                      onSelect={onSelect}
                    />
                  )
                : undefined,
              topology: (
                <SingleMicrogridTopology
                  result={simulation}
                  showSelectionControls={false}
                />
              ),
              referencePlan: (index) => (
                <SingleReferencePlan
                  point={simulation?.timeseries[index]}
                  hasPoints={Boolean(simulation?.timeseries.length)}
                  chart={
                    <ActivePowerChart
                      points={simulation?.timeseries ?? []}
                      selectedIndex={index}
                      mounted={mounted}
                      running={runState === 'running'}
                      emptyLabel={resultPlaceholder}
                    />
                  }
                  details={recordedResult && <RecordedPlanPoint point={recordedResult.timeseries[index]} />}
                />
              ),
              evidence: {
                verdict: renderResearchVerdict(),
                quality: <ComputationQualityDetails
                  mode="single"
                  quality={simulation?.computation_quality}
                  emptyLabel={resultPlaceholder}
                  historical={simulation?.metadata.profile_kind === 'frozen_inventory_profile' &&
                    simulation.request.solver.quality_policy == null ? {
                      budgetSeconds: simulation.request.solver.time_limit_seconds,
                      optimized: simulation.solver?.optimized,
                    } : undefined}
                />,
                details: <SingleExecutionPanel
                  execution={simulation?.single_execution}
                  emptyLabel={resultPlaceholder}
                />,
                report: researchReport,
              },
            }}
          />
        )}
      </section>
    </main>
  );
}

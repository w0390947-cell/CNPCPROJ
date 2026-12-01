'use client';

import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from 'react';
import type { SavedCase, SingleInitialPreview } from '@/shared/api/generated/research-case';
import { researchApi, type RunOptions } from './client';
import {
  describeModelSettings,
  disturbanceSettings,
  preferencesSnapshot,
  readPreferences,
  subscribeToPreferences,
  type ModelPreferences,
} from '@/shared/lib/simulation-preferences';
import {
  RunOptionsForm,
  defaultRunFormOptions,
  type RunFormOptions,
} from './run-options';
import { caseLoadBuses } from './run-input-context';
import type { ResearchScenario } from './navigation';
import css from './style.module.css';

type ConfiguredRun = { key: string; run: RunFormOptions };
type InitialPreview = { data?: SingleInitialPreview; error?: string };
const caseChangeEvent = 'research-case-change';

function subscribeToCaseLocation(listener: () => void) {
  window.addEventListener('popstate', listener);
  window.addEventListener(caseChangeEvent, listener);
  return () => {
    window.removeEventListener('popstate', listener);
    window.removeEventListener(caseChangeEvent, listener);
  };
}

const readLocation = () => window.location.search;
const serverLocation = () => '';

function buildRunOptions(
  run: RunFormOptions,
  settings: ModelPreferences,
  local: boolean,
): RunOptions {
  return {
    ...run,
    storage_enabled: true,
    sample_step_seconds: settings.sample_step_seconds,
    solver: local ? run.solver : run.scenario_type === 'single_microgrid'
      ? { ...run.solver, quality_policy: 'quality-first-v1', single_solve_seconds: settings.single_solve_seconds }
      : { ...run.solver, time_limit_seconds: settings.time_limit_seconds },
    disturbance: disturbanceSettings(settings),
    ...(!local && run.scenario_type === 'cluster_coordination' && {
      regional_plan_workers: settings.regional_plan_workers,
      admm_max_iterations: settings.admm_max_iterations,
    }),
  };
}

export function useResearchRun(scenario?: ResearchScenario) {
  const preferences = useSyncExternalStore(
    subscribeToPreferences,
    preferencesSnapshot,
    serverLocation,
  );
  const search = useSyncExternalStore(
    subscribeToCaseLocation,
    readLocation,
    serverLocation,
  );
  const query = new URLSearchParams(scenario ? search : '');
  const caseId = query.get('case') ?? '';
  const selectionKey = `${scenario}:${caseId}`;
  const [catalog, setCatalog] = useState<{
    scenario: ResearchScenario;
    cases: SavedCase[];
    error?: string;
  }>();
  const [configured, setConfigured] = useState<ConfiguredRun>();

  useEffect(() => {
    if (!scenario) return;
    let active = true;
    void researchApi.cases(scenario === 'cluster_coordination').then(
      ({ cases }) => {
        if (active) setCatalog({ scenario, cases });
      },
      (error: unknown) => {
        if (active) setCatalog((previous) => ({
          scenario,
          cases: previous?.scenario === scenario ? previous.cases : [],
          error: String(error),
        }));
      },
    );
    return () => {
      active = false;
    };
  }, [scenario]);

  const cases = catalog?.scenario === scenario ? (catalog?.cases ?? []) : [];
  const selected = cases.find(
    (item) => item.case_id === caseId || item.input_sha256 === caseId,
  );
  const defaults = useMemo(
    () =>
      scenario && selected
        ? defaultRunFormOptions(selected, scenario)
        : undefined,
    [scenario, selected],
  );

  function select(caseId: string) {
    setConfigured(undefined);
    const url = new URL(window.location.href);
    url.searchParams.delete('parent');
    if (caseId) url.searchParams.set('case', caseId);
    else url.searchParams.delete('case');
    window.history.replaceState(null, '', url);
    window.dispatchEvent(new window.Event(caseChangeEvent));
  }

  function setRun(run: RunFormOptions) {
    setConfigured({ key: selectionKey, run });
  }

  const current =
    selected && (configured?.key === selectionKey ? configured.run : defaults);
  const local = Boolean(selected?.operating_rules);
  const appliedRun = useMemo(
    () => current && buildRunOptions(current, readPreferences(preferences), local),
    [current, preferences, local],
  );
  const previewCaseId = selected?.case_id;
  const previewRevision = selected?.input_sha256;
  const [previewMember, selectPreviewMember] = useState('');
  const previewRegion = scenario === 'cluster_coordination' && selected?.regions.includes(previewMember)
    ? previewMember : appliedRun?.region;
  const [previewLoads, setPreviewLoads] = useState<{
    revision: string;
    buses: ReturnType<typeof caseLoadBuses>;
  }>();
  useEffect(() => {
    if (!previewRevision || selected?.fixed_profile) return;
    const controller = new AbortController();
    researchApi.case(previewRevision, controller.signal).then(
      (draft) => {
        if (!controller.signal.aborted)
          setPreviewLoads({
            revision: previewRevision,
            buses: caseLoadBuses(draft),
          });
      },
      () => {
        if (!controller.signal.aborted) setPreviewLoads(undefined);
      },
    );
    return () => controller.abort();
  }, [previewRevision, selected?.fixed_profile]);
  const previewBody = useMemo(() => {
    if (!previewCaseId || !appliedRun) return undefined;
    const { target, ...request } = appliedRun;
    return JSON.stringify({ request: { ...request, region: previewRegion }, pcc_target: target, expected_revision: previewRevision });
  }, [previewCaseId, previewRevision, appliedRun, previewRegion]);
  const previewKey = previewBody && `${previewCaseId}:${previewRevision}:${previewBody}`;
  const [previewResult, setPreviewResult] = useState<InitialPreview & { key: string }>();
  useEffect(() => {
    if (!previewCaseId || !previewRevision || !previewBody || !previewKey) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void researchApi.singleInitialPreview(
        previewCaseId, previewRevision, previewBody, controller.signal,
      ).then((data) => {
        if (controller.signal.aborted) return;
        setPreviewResult(data.revision === previewRevision
          ? { key: previewKey, data }
          : { key: previewKey, error: '预览与所选算例版本不一致。' });
      }, (error: unknown) => {
        if (!controller.signal.aborted)
          setPreviewResult({ key: previewKey, error: error instanceof Error ? error.message : String(error) });
      });
    }, 180);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [previewCaseId, previewRevision, previewBody, previewKey]);
  const loading = Boolean(scenario && catalog?.scenario !== scenario);
  const submit = useCallback(() => {
    if (!selected || !current) throw Error('请先选择算例并完成仿真配置');
    return researchApi.run(
      selected.case_id,
      buildRunOptions(current, readPreferences(), local),
      selected.input_sha256,
    );
  }, [selected, current, local]);
  return {
    caseId,
    selected,
    cases,
    current,
    modelSummary: appliedRun && (local
      ? `按站内现行规则调节设备，每 ${appliedRun.sample_step_seconds} 秒计算一次运行状态。`
      : describeModelSettings(appliedRun)),
    previewRegion, selectPreviewMember,
    initialPreview: previewKey
      ? previewResult?.key === previewKey
        ? {
            ...previewResult,
            loadBuses:
              previewResult.data &&
              previewLoads?.revision === previewResult.data.revision
                ? previewLoads.buses.get(previewResult.data.region)
                : undefined,
          }
        : ({} as InitialPreview)
      : undefined,
    select,
    setRun,
    loading,
    catalogError: !loading ? catalog?.error : undefined,
    submit: current ? submit : undefined,
  };
}

export function ResearchRunSetup({
  setup,
}: {
  setup: ReturnType<typeof useResearchRun>;
}) {
  const { selected, current, caseId } = setup;
  return (
    <section className={`${css.lab} ${css.runSetup}`} aria-label="仿真算例">
      <label>
        选择仿真算例
        <select
          aria-label="选择仿真算例"
          value={selected?.case_id ?? caseId}
          onChange={(event) => setup.select(event.target.value)}
        >
          <option value="">请选择算例</option>
          {caseId && !selected && (
            <option value={caseId}>所选算例 {caseId.slice(0, 12)}</option>
          )}
          {setup.cases.map((entry) => (
            <option key={entry.case_id} value={entry.case_id}>
              {entry.title} ·{' '}
              {entry.regions.length === 1
                ? entry.regions[0]
                : `${entry.regions.length} 个区域`}{' '}
              {setup.cases.some(
                (other) => other !== entry && other.title === entry.title,
              ) && `· 编号 ${entry.case_id.slice(0, 12)}`}
            </option>
          ))}
        </select>
      </label>
      {setup.loading ? (
        <output>正在读取算例目录</output>
      ) : setup.catalogError ? (
        <p role="alert">{setup.catalogError}</p>
      ) : caseId && !selected ? (
        <p role="alert">所选算例不在当前算例目录中。</p>
      ) : (
        !setup.cases.length && <p>可在「编辑研发算例」中保存算例。</p>
      )}
      {selected && (
        <>
          <p>
            {selected.regions.join('、')} · {selected.intervals} 个{' '}
            {selected.interval_minutes} 分钟时段 · {selected.start}
          </p>
          {setup.modelSummary && (
            <section>
              <h3>本次采用的模型配置</h3>
              <p>{setup.modelSummary}</p>
              <small>{selected.operating_rules ? '调控规则随算例保存，采样步长和背景扰动取自当前设置。' : '默认值来自当前浏览器的“设置”。'}</small>
            </section>
          )}
          {current && (
            <RunOptionsForm
              selectedCase={selected}
              run={current}
              setRun={setup.setRun}
            />
          )}
        </>
      )}
    </section>
  );
}

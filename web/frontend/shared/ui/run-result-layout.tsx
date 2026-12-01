import type { ReactNode } from 'react';
import workspace from '@/shared/ui/scientific-workspace.module.css';
import controls from '@/shared/ui/execution-controls.module.css';
import exampleStyles from '@/shared/ui/execution-workspace.module.css';
import { PlanMetrics, ResultPanel, type PlanMetric } from './result-panel';
import styles from './run-result-layout.module.css';

const chaptersList = [
  ['conditions', '共同条件'],
  ['process', '仿真过程'],
  ['tasks', '专项任务'],
  ['evidence', '证据与结论'],
] as const;

export type RunChapter = (typeof chaptersList)[number][0];

type RunProcessPanels = {
  playback: ReactNode;
  response: ReactNode;
  planning: ReactNode;
};

export type RunEvidencePanels = {
  scope?: ReactNode;
  verdict: ReactNode;
  quality: ReactNode;
  details?: ReactNode;
  report?: ReactNode;
};

export function RunProcessSection({
  headingId,
  title,
  children,
}: {
  headingId: string;
  title: string;
  children: ReactNode;
}) {
  return (
    <section className={exampleStyles.stack} aria-labelledby={headingId}>
      <h2 id={headingId} className={styles.groupHeading}>{title}</h2>
      {children}
    </section>
  );
}

export function RunReferencePlan({
  metrics,
  chart,
  period,
  hasPoints,
  details,
}: {
  metrics: readonly PlanMetric[];
  chart: ReactNode;
  period?: string;
  hasPoints: boolean;
  details?: ReactNode;
}) {
  return (
    <ResultPanel title="参考计划" label="参考计划">
      {period ? (
        <p>当前参考计划时段 · {period} 起</p>
      ) : (
        hasPoints && <p>所选分钟缺少参考计划记录。</p>
      )}
      <PlanMetrics metrics={metrics} />
      {chart}
      {details}
    </ResultPanel>
  );
}

export function RunResultLayout({
  scope,
  running,
  notice,
  error,
  history,
  view,
  selectView,
  conditions,
  process,
  tasks,
  evidence,
}: {
  scope: string;
  running: boolean;
  notice?: string;
  error?: string;
  history: ReactNode;
  view: RunChapter;
  selectView: (view: RunChapter) => void;
  conditions: {
    settings: ReactNode;
    tools?: ReactNode;
    inputs: ReactNode;
    network: ReactNode;
    additional?: ReactNode;
  };
  process: RunProcessPanels;
  tasks?: ReactNode;
  evidence: RunEvidencePanels;
}) {
  const availableChapters = tasks == null
    ? chaptersList.filter(([chapter]) => chapter !== 'tasks')
    : chaptersList;
  const chapters: Record<RunChapter, ReactNode> = {
    conditions: (
      <>
        {conditions.settings}
        {conditions.tools}
        {conditions.inputs}
        <ResultPanel
          title="网络、设备权限与声明初态"
          id="simulation-network-inputs"
        >
          {conditions.network}
        </ResultPanel>
        {conditions.additional}
      </>
    ),
    process: (
      <>
        {process.playback}
        {process.planning}
        {process.response}
      </>
    ),
    tasks: (
      <section className={exampleStyles.stack} aria-label={scope + '专项任务'}>
        {tasks}
      </section>
    ),
    evidence: (
      <>
        {evidence.scope}
        {evidence.verdict}
        {evidence.quality}
        {evidence.details}
        {evidence.report}
      </>
    ),
  };
  return (
    <section
      className={styles.live}
      aria-label={scope + '仿真过程与结果'}
      data-running={running}
    >
      {notice && (
        <output className={exampleStyles.notice} aria-label="当前运行阶段">
          {notice}
        </output>
      )}
      {error && (
        <output className={exampleStyles.error} role="alert">
          {error}
        </output>
      )}
      <div>{history}</div>
      <nav
        className={`${workspace.tabs} ${controls.tabs}`}
        aria-label={scope + '结果视图'}
      >
        {availableChapters.map(([chapter, label]) => (
          <button
            key={chapter}
            type="button"
            aria-current={view === chapter ? 'step' : undefined}
            onClick={() => selectView(chapter)}
          >
            {label}
          </button>
        ))}
      </nav>
      {availableChapters.map(
        ([chapter, label]) =>
          (chapter !== 'tasks' || view === 'tasks') && (
            <div
              key={chapter}
              hidden={view !== chapter}
              className={styles.chapter}
              aria-label={chapter === 'process' ? scope + label : undefined}
            >
              {chapters[chapter]}
            </div>
          ),
      )}
    </section>
  );
}

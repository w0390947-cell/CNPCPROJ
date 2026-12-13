'use client';
import { useEffect, useState } from 'react';
import { getRunHistory, type JobStatus } from '@/shared/api/simulation-client';
import type { RunHistoryEntry } from '@/shared/api/generated/job-status';
import { simulationPages } from '@/shared/lib/simulation-pages';
import type { ResearchScenario } from './navigation';
import { stateNames } from './report';
import css from './style.module.css';
import history from './run-history.module.css';

const pageSize = 5;

export function useRunHistory(
  scenario: ResearchScenario | undefined,
  job: JobStatus | null,
) {
  const [history, setHistory] = useState<{
    scenario: ResearchScenario;
    entries?: RunHistoryEntry[];
    error: string;
  }>();
  useEffect(() => {
    if (!scenario) return;
    let active = true;
    getRunHistory(scenario)
      .then((rows) => {
        if (active) {
          setHistory({ scenario, entries: rows, error: '' });
        }
      })
      .catch((cause: unknown) => {
        if (active)
          setHistory((current) => ({
            scenario,
            entries:
              current?.scenario === scenario ? current.entries : undefined,
            error: String(cause),
          }));
      });
    return () => {
      active = false;
    };
  }, [scenario, job?.simulation_id, job?.state]);
  return history?.scenario === scenario && history
    ? history
    : { error: '', entries: undefined };
}

export function RunHistory({
  scenario,
  selectedId,
  incompleteId,
  entries,
  error,
}: {
  scenario: ResearchScenario;
  selectedId?: string;
  incompleteId?: string;
  entries?: RunHistoryEntry[];
  error: string;
}) {
  const [position, setPosition] = useState<{
    selectedId?: string;
    index: number;
  }>({ index: 0 });
  const selectedIndex =
    entries?.findIndex((row) => row.simulation_id === selectedId) ?? -1;
  const pageCount = Math.ceil((entries?.length ?? 0) / pageSize);
  const sameSelection = position.selectedId === selectedId;
  const page = sameSelection
    ? Math.min(position.index, Math.max(0, pageCount - 1))
    : Math.floor(Math.max(0, selectedIndex) / pageSize);

  // Locate a newly selected run once, then retain the chosen page as records refresh.
  const canPosition = sameSelection || !selectedId || selectedIndex >= 0;
  if (canPosition && (!sameSelection || position.index !== page)) {
    setPosition({ selectedId, index: page });
  }
  const visibleEntries =
    entries?.slice(page * pageSize, (page + 1) * pageSize) ?? [];
  return (
    <section
      className={`${css.lab} ${css.panel} ${history.panel}`}
      id="run-history"
      aria-labelledby="run-history-title"
    >
      <h2 id="run-history-title">运行记录</h2>
      {error && <p role="alert">{error}</p>}
      {!entries && !error && <output>正在读取运行记录…</output>}
      {entries?.length === 0 && !error && (
        <p className={history.empty}>当前保存期内尚无本场景运行记录。</p>
      )}
      {visibleEntries.length > 0 && (
        <>
          <div className={history.columns} aria-hidden="true">
            <span>任务</span>
            <span>状态</span>
            <span>创建时间</span>
          </div>
          <ul className={history.list}>
            {visibleEntries.map((row) => (
              <li key={row.simulation_id}>
                <a
                  className={history.row}
                  href={
                    simulationPages[scenario].href +
                    '?simulation=' +
                    encodeURIComponent(row.simulation_id)
                  }
                  aria-current={
                    row.simulation_id === selectedId ? 'true' : undefined
                  }
                >
                  <span className={history.identity}>
                    <strong>{row.name}</strong>
                    <code>{row.simulation_id}</code>
                  </span>
                  <span className={history.status} data-state={
                    row.local_operation_incomplete || row.simulation_id === incompleteId ? 'incomplete' : row.state
                  }>
                    {row.local_operation_incomplete || row.simulation_id === incompleteId
                      ? '未完成'
                      : stateNames[row.state]}
                  </span>
                  <time dateTime={row.created_at}>
                    {new Date(row.created_at).toLocaleString('zh-CN')}
                  </time>
                </a>
              </li>
            ))}
          </ul>
        </>
      )}
      {pageCount > 0 && (
        <div className={history.actions}>
          <nav className={history.pagination} aria-label="运行记录分页">
            <button
              type="button"
              disabled={page === 0}
              onClick={() => setPosition({ selectedId, index: page - 1 })}
            >
              上一页
            </button>
            <span className={history.pageStatus} aria-live="polite">
              第 {page + 1} / {pageCount} 页
            </span>
            <button
              type="button"
              disabled={page + 1 >= pageCount}
              onClick={() => setPosition({ selectedId, index: page + 1 })}
            >
              下一页
            </button>
          </nav>
        </div>
      )}
    </section>
  );
}

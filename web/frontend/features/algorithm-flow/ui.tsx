'use client';

import { lazy, Suspense, useEffect, useMemo, useState } from 'react';
import { codedRegionText } from '@/shared/lib/coded-region-display';
import { panelClassName } from '@/shared/ui/result-panel';
import panel from '@/shared/ui/result-panel.module.css';
import {
  dataLabels,
  formatElapsed,
  nodeLabels,
  traceAt,
  visibleTrace,
  type FlowScenario,
  type NodeId,
  type TraceEvent,
} from './model';
import { useAlgorithmTrace } from './use-trace';
import styles from './style.module.css';

const AlgorithmGraph = lazy(() => import('./graph'));

function eventText(event: TraceEvent) {
  const context = [
    event.minute == null ? '' : `仿真第 ${event.minute} 分钟`,
    event.region ? codedRegionText(event.region) : '',
  ]
    .filter(Boolean)
    .join(' · ');
  const description =
    event.kind === 'transfer'
      ? `${nodeLabels[event.source]} → ${nodeLabels[event.target]} · ${dataLabels[event.data]}`
      : `${nodeLabels[event.node]} · ${event.kind === 'start' ? '开始' : event.outcome === 'error' ? '异常退出' : '返回'}`;
  return context ? `${description} · ${context}` : description;
}

function TraceViewer({
  scenario,
  legacy,
  live,
  ready,
  stale,
  events: recordedEvents,
}: {
  scenario: FlowScenario;
  legacy: boolean;
  live: boolean;
  ready: boolean;
  stale: boolean;
  events: readonly TraceEvent[];
}) {
  const events = useMemo(() => visibleTrace(recordedEvents), [recordedEvents]);
  const [selected, setSelected] = useState<number | null>(null);
  const [rate, setRate] = useState(1);
  const [replay, setReplay] = useState<{ origin: number; rate: number } | null>(
    null,
  );
  const cursor = Math.min(selected ?? events.length, events.length);
  const current = events[cursor - 1];
  const observation = useMemo(() => traceAt(events, cursor), [events, cursor]);
  const observedNodes = useMemo(() => {
    const nodes = new Set<NodeId>();
    for (const event of events) {
      if (event.kind === 'transfer') {
        nodes.add(event.source);
        nodes.add(event.target);
      } else nodes.add(event.node);
    }
    return nodes;
  }, [events]);
  useEffect(() => {
    if (!replay || !ready || live) return;
    const start = performance.now();
    const origin = events[replay.origin - 1]?.elapsed_ms ?? 0;
    const speed = replay.rate;
    let position = replay.origin;
    let frame: number;
    function tick(now: number) {
      const end = origin + (now - start) * speed;
      let count = position;
      while (count < events.length && events[count].elapsed_ms <= end) count++;
      if (count !== position) {
        position = count;
        setSelected(count);
      }
      if (count >= events.length) setReplay(null);
      else frame = requestAnimationFrame(tick);
    }
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [events, live, ready, replay]);

  function seek(position: number) {
    setReplay(null);
    setSelected(position);
  }
  const following = live && selected == null;
  const lastRecords = events.slice(Math.max(0, cursor - 4), cursor).reverse();
  return (
    <>
      <Suspense fallback={<output>正在加载流程图…</output>}>
        <AlgorithmGraph
          scenario={scenario}
          states={observation.states}
          observed={observedNodes}
          transfer={observation.transfer}
          animate={ready && ((following && !stale) || Boolean(replay && !live))}
          inactive={cursor === events.length && (!live || !ready || stale)}
          legacy={legacy}
        />
      </Suspense>
      {events.length > 0 && (
        <>
          <div className={styles.navigation} aria-label="算法事件回放控制">
            <div className={styles.actions}>
              {live ? (
                <button type="button" disabled={following} onClick={seekLive}>
                  跟随实时
                </button>
              ) : (
                <button
                  type="button"
                  className={styles.primary}
                  disabled={!ready}
                  onClick={() => {
                    if (replay) {
                      setReplay(null);
                      return;
                    }
                    const origin = cursor === events.length ? 0 : cursor;
                    setSelected(origin);
                    setReplay({ origin, rate });
                  }}
                >
                  {replay ? '暂停事件回放' : '播放事件记录'}
                </button>
              )}
              <button
                type="button"
                disabled={cursor === 0}
                onClick={() => seek(cursor - 1)}
              >
                上一事件
              </button>
              <button
                type="button"
                disabled={cursor === events.length}
                onClick={() => seek(cursor + 1)}
              >
                下一事件
              </button>
              {!live && (
                <label>
                  回放速度
                  <select
                    value={rate}
                    onChange={(event) => setRate(Number(event.target.value))}
                    disabled={Boolean(replay)}
                  >
                    <option value={1}>1×</option>
                    <option value={4}>4×</option>
                    <option value={16}>16×</option>
                  </select>
                </label>
              )}
            </div>
            <output className={styles.position} aria-label="算法事件位置">
              {following ? '实时 · ' : ''}事件 {cursor} / {events.length} ·
              记录时间 {formatElapsed(current?.elapsed_ms ?? 0)}
            </output>
            <input
              type="range"
              min={0}
              max={events.length}
              value={cursor}
              aria-label="选择算法事件"
              aria-valuetext={current ? eventText(current) : '第一条记录之前'}
              onInput={(event) => seek(Number(event.currentTarget.value))}
            />
          </div>
          {lastRecords.length > 0 && (
            <ul className={styles.events} aria-label="最近算法事件">
              {lastRecords.map((event) => (
                <li key={event.sequence}>
                  <span className={styles.timestamp}>
                    {formatElapsed(event.elapsed_ms)}
                  </span>
                  <span>{eventText(event)}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </>
  );
  function seekLive() {
    setReplay(null);
    setSelected(null);
  }
}

const emptyEvents: readonly TraceEvent[] = [];

export function AlgorithmFlow({
  id,
  scenario,
  live,
  online,
  legacy = false,
}: {
  id?: string;
  scenario: FlowScenario;
  live: boolean;
  online: boolean;
  legacy?: boolean;
}) {
  const { state, retry } = useAlgorithmTrace(id, live);
  const events = state?.batch?.events ?? emptyEvents;
  return (
    <section className={panelClassName} aria-label="算法流程">
      <h2 className={panel.title}>算法流程</h2>
      {!id && <p>运行仿真后可查看模块活动与数据交接。</p>}
      {id && !state?.ready && !state?.error && (
        <output aria-label="算法记录读取状态">正在读取过程记录…</output>
      )}
      {state?.error && (
        <p role="alert">
          {state.error}{' '}
          <button type="button" onClick={retry}>
            重新读取
          </button>
        </p>
      )}
      {id && state?.ready && events.length === 0 && (
        <p>{live ? '等待任务上报模块事件。' : '此任务未保存算法过程事件。'}</p>
      )}
      {events.length > 0 && (
        <p className={styles.hint}>
          {live && (!online || state?.error)
            ? '显示最后收到的过程记录。'
            : '高亮连线表示最近记录的数据交接。'}
        </p>
      )}
      <TraceViewer
        key={state?.batch?.stream ?? id ?? 'idle'}
        scenario={scenario}
        legacy={legacy}
        live={live}
        ready={Boolean(state?.ready)}
        stale={!online || Boolean(state?.error)}
        events={events}
      />
    </section>
  );
}

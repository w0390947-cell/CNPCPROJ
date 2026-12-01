import type {
  AlgorithmTraceBatch,
  TraceStart,
  TraceTransfer,
} from '../../shared/api/generated/algorithm-trace';

export type TraceEvent = AlgorithmTraceBatch['events'][number];
export type NodeId = TraceStart['node'];
export type FlowScenario = 'single_microgrid' | 'cluster_coordination';
export type NodeState = {
  running: number;
  result?: 'returned' | 'error' | 'received';
};

export const nodeLabels: Record<Exclude<NodeId, 'baseline'>, string> & Partial<Record<'baseline', string>> = {
  inputs: '算例准备',
  reference: '参考计划',
  misocp: 'MISOCP 建模',
  milp: 'MILP 建模',
  scip: 'SCIP 求解器',
  highs: 'HiGHS 求解器',
  admm: 'ADMM 协调',
  regional: '成员设备计划',
  ac_check: '独立 AC 校核',
  ac_recovery: '精确 AC 恢复',
  execution: '执行编排',
  rolling: '滚动规划',
  targets: 'P/Q 目标接纳',
  devices: '设备执行',
  feedback: '周期反馈',
  publish: '结果整理',
};

export function visibleTrace(events: readonly TraceEvent[]) {
  let comparing = false;
  return events.filter((event) => {
    if (event.kind === 'transfer') {
      return !comparing && event.source !== 'baseline' && event.target !== 'baseline';
    }
    if (event.node === 'baseline') {
      comparing = event.kind === 'start';
      return false;
    }
    return !comparing;
  });
}

export const dataLabels: Record<TraceTransfer['data'], string> = {
  case_inputs: '算例输入与约束',
  model_inputs: '建模输入与约束',
  optimization_model: '优化模型',
  solver_status: '求解状态',
  candidate_plan: '候选计划',
  reference_calibration: '参考方案校准参数',
  reference_plan: '协调或参考计划',
  initial_state: '初始状态',
  cycle_feedback: '周期状态与响应',
  pq_candidate: 'P/Q 候选目标',
  target_policy: '采用的控制策略',
  retained_policy: '保留的控制策略',
  regional_requests: '成员 P/Q 参考与计划请求',
  regional_plans: '成员计划与校核记录',
  execution_inputs: '周期观测与当前策略',
  committed_evidence: '仿真结果与证据',
};

export function mergeTrace(
  previous: AlgorithmTraceBatch | null,
  page: AlgorithmTraceBatch,
) {
  const same = previous?.stream === page.stream;
  const cursor = same ? (previous?.cursor ?? 0) : 0;
  let elapsed = same ? (previous?.events.at(-1)?.elapsed_ms ?? 0) : 0;
  if (page.cursor !== cursor + page.events.length)
    throw new Error('过程记录游标不连续');
  for (const [index, event] of page.events.entries()) {
    if (
      event.version !== 'algorithm-trace-v1' ||
      event.sequence !== cursor + index + 1 ||
      event.elapsed_ms < elapsed
    )
      throw new Error('过程记录的版本、顺序或时间不一致');
    elapsed = event.elapsed_ms;
  }
  return {
    ...page,
    events:
      same && previous ? [...previous.events, ...page.events] : page.events,
  };
}

export function traceAt(events: readonly TraceEvent[], cursor: number) {
  const states = new Map<NodeId, NodeState>();
  const active = new Map<number, NodeId>();
  let transfer: TraceTransfer | undefined;
  for (let index = 0; index < cursor; index++) {
    const event = events[index];
    if (event.kind === 'transfer') {
      transfer = event;
      for (const node of [event.source, event.target]) {
        if (!states.has(node))
          states.set(node, { running: 0, result: 'received' });
      }
    } else if (event.kind === 'start') {
      active.set(event.operation_id, event.node);
      const state = states.get(event.node);
      states.set(event.node, { ...state, running: (state?.running ?? 0) + 1 });
    } else if (active.get(event.operation_id) === event.node) {
      active.delete(event.operation_id);
      states.set(event.node, {
        running: (states.get(event.node)?.running ?? 1) - 1,
        result: event.outcome,
      });
    }
  }
  return { states, transfer };
}

export function formatElapsed(ms: number) {
  const seconds = Math.floor(ms / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  const remainder = (seconds % 60).toString().padStart(2, '0');
  const milli = (ms % 1000).toString().padStart(3, '0');
  const clock = hours
    ? `${hours}:${minutes.toString().padStart(2, '0')}:${remainder}`
    : `${minutes}:${remainder}`;
  return `${clock}.${milli}`;
}

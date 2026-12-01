import type { JobStatus } from '../../shared/api/generated/job-status';

export type RunState = 'ready' | 'running' | 'success' | 'error' | 'cancelled';
type ServiceStatus = 'checking' | 'offline' | 'online';

const compactStatuses = {
  checking: { label: '连接服务中', tone: 'warning' },
  offline: { label: '服务离线', tone: 'warning' },
  ready: { label: '待运行', tone: 'idle' },
  preparing: { label: '正在准备', tone: 'active' },
  queued: { label: '排队中', tone: 'active' },
  running: { label: '运行中', tone: 'active' },
  loading: { label: '载入结果中', tone: 'active' },
  cancelling: { label: '正在取消', tone: 'active' },
  success: { label: '已完成', tone: 'success' },
  incomplete: { label: '未完成', tone: 'warning' },
  cancelled: { label: '已取消', tone: 'idle' },
  interrupted: { label: '已中断', tone: 'warning' },
  error: { label: '运行失败', tone: 'error' },
  resultError: { label: '计算已完成，结果读取失败', tone: 'error' },
} as const;

export function compactRunStatus(
  service: ServiceStatus,
  run: RunState,
  job: JobStatus['state'] | undefined,
  cancelling: boolean,
  localOperationIncomplete = false,
) {
  if (service !== 'online') return compactStatuses[service];
  if (run === 'ready') return compactStatuses.ready;
  if (run === 'success') return localOperationIncomplete ? compactStatuses.incomplete : compactStatuses.success;
  if (job === 'interrupted') return compactStatuses.interrupted;
  if (run === 'cancelled' || job === 'cancelled')
    return compactStatuses.cancelled;
  if (run === 'error' && job === 'succeeded') return compactStatuses.resultError;
  if (run === 'error' || job === 'failed') return compactStatuses.error;
  if (cancelling) return compactStatuses.cancelling;
  if (job === 'succeeded') return compactStatuses.loading;
  return compactStatuses[job ?? 'preparing'];
}

const minuteLabel = (minute: number) =>
  `${Math.floor(minute / 60)
    .toString()
    .padStart(2, '0')}:${(minute % 60).toString().padStart(2, '0')}`;

type WindowProgress = {
  completed: string;
  window: string;
  period: string;
  action?: string;
};

/** Stage/work fraction only: never an elapsed-time fraction or a safety verdict. */
export function jobProgressPresentation(
  status: JobStatus | null,
  observing = true,
) {
  const rolling = status?.rolling;
  const active = observing && status?.state === 'running';
  const totalStages = status?.total_stages ?? 6;
  const sequence = status?.stage_sequence ?? 1;
  const withinStage =
    sequence === totalStages - 2 && rolling
      ? rolling.completed_windows / rolling.total_windows
      : 0;
  const finished = status?.state === 'succeeded' && status.result_available;
  // A stage notification means the stage started. Only published complete runs reach 100.
  const fraction =
    status?.state === 'queued' ? 0 : (sequence - 1 + withinStage) / totalStages;
  const percent = finished && !status?.local_operation_incomplete
    ? 100
    : Math.min(99.9, Math.max(0, Math.round(fraction * 1000) / 10));
  const stateLabel =
    status?.state === 'succeeded'
      ? finished
        ? status?.local_operation_incomplete
          ? '仿真未完成'
          : '任务已完成'
        : '结果待确认'
      : status?.state === 'failed'
        ? '任务失败'
        : status?.state === 'cancelled'
          ? '任务已取消'
          : status?.state === 'interrupted'
            ? '任务已中断'
            : status?.state === 'queued'
              ? '排队中'
              : active
                ? '运行中'
                : '状态待确认';
  let windowProgress: WindowProgress | undefined;
  if (rolling) {
    const current =
      active && status?.stage === 'validating' && rolling.phase !== 'stopped';
    const action =
      rolling.phase === 'preparing'
        ? '协调与设备计划'
        : rolling.phase === 'executing'
          ? '设备执行与反馈'
          : rolling.phase === 'completed'
            ? '执行与反馈已完成'
            : '滚动计算已中止';
    windowProgress = {
      completed: `${rolling.completed_windows}/${rolling.total_windows} 个窗口`,
      window: `${current ? '当前' : '最后记录'}窗口 ${rolling.current_window}/${rolling.total_windows}`,
      period: `仿真 ${minuteLabel(rolling.start_minute)}–${minuteLabel(rolling.end_minute)}`,
      action: current || rolling.phase === 'stopped' ? action : undefined,
    };
  }
  const detail = windowProgress
    ? [
        windowProgress.window,
        windowProgress.period,
        `已完成 ${windowProgress.completed}`,
        windowProgress.action,
      ]
        .filter(Boolean)
        .join(' · ')
    : null;
  return { percent, stateLabel, detail, windowProgress };
}

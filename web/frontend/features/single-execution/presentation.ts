import type { DeviceState } from '@/shared/lib/device-energy';
import type {
  HardTaskAssessment, UnifiedExecution, UnifiedStep, UnifiedPlanCertificate, SingleEconomicProposal, TargetAdmission,
} from '../../shared/api/generated/single-execution';

export type ExecutionPoint = {
  minute: number;
  state: DeviceState;
  row?: UnifiedStep;
  p: number | null;
  q: number | null;
  targetP: number | null;
  targetQ: number | null;
  pError: number | null;
  qError: number | null;
};
export const value = (n: number | null | undefined, digits = 6) =>
  n == null || !Number.isFinite(n) ? '未记录' : n.toFixed(digits);
export const interval = (v?: { low: number; high: number } | null, digits = 6) =>
  v ? `[${value(v.low, digits)}, ${value(v.high, digits)}]` : '未记录';
export const clock = (minute: number) =>
  `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`;
export const executionColors = [
    'var(--plot-blue, #5fd6ff)',
    'var(--plot-orange, #ffd27b)',
    'var(--plot-green, #70e0b7)',
    'var(--plot-purple, #b29bff)',
  ] as const;
export const hardTaskGuaranteeLabels: Record<HardTaskAssessment['guarantee'], string> = {
  not_required: '不适用',
  unproven: '硬任务未获保证',
  maintained: '持续保持',
  assumption_violated: '声明条件已失效',
};

export const hardTaskOutcomeLabels: Record<HardTaskAssessment['outcome'], string> = {
  not_required: '不适用',
  pending: '尚未到期',
  met: '原期限任务已完成',
  missed: '原期限任务未完成',
};

export const kindLabels = { wind: '风电', pv: '光伏', storage: 'PCS', svg: 'SVG' };
export type DisplayExecution = UnifiedExecution & {
  steps: UnifiedStep[]; plans: UnifiedPlanCertificate[];
  economic_proposals: SingleEconomicProposal[]; target_admissions: TargetAdmission[];
};
export function displayExecution(u: UnifiedExecution): DisplayExecution {
  return { ...u, steps: u.steps ?? [], plans: u.plans ?? [], economic_proposals: u.economic_proposals ?? [], target_admissions: u.target_admissions ?? [] };
}

export function executionPoints(u: UnifiedExecution): ExecutionPoint[] {
  return [{ minute: 0, state: u.initial, p: null, q: null, targetP: null, targetQ: null, pError: null, qError: null },
    ...(u.steps ?? []).map((row) => ({
      minute: row.step + 1,
      state: row.after,
      row,
      p: row.pcc_p_mw ? (row.pcc_p_mw.low + row.pcc_p_mw.high) / 2 : null,
      q: row.pcc_q_mvar ? (row.pcc_q_mvar.low + row.pcc_q_mvar.high) / 2 : null,
      targetP: row.tracking_committed === false ? null : row.requested_p_mw,
      targetQ: row.tracking_committed === false ? null : row.requested_q_mvar,
      pError: row.tracking_committed !== false && row.pcc_p_mw ? Math.max(Math.abs(row.pcc_p_mw.low - row.requested_p_mw), Math.abs(row.pcc_p_mw.high - row.requested_p_mw)) : null,
      qError: row.tracking_committed !== false && row.pcc_q_mvar ? Math.max(Math.abs(row.pcc_q_mvar.low - row.requested_q_mvar), Math.abs(row.pcc_q_mvar.high - row.requested_q_mvar)) : null,
    }))];
}

export function trackingPhase(u: UnifiedExecution, row?: UnifiedStep) {
  if (!row) return '初始状态';
  const t = u.plans?.[row.plan_index]?.tracking;
  if (!t || row.tracking_committed === false) return '未设置跟踪承诺';
  if (row.step + 1 < row.deadline_step) return '响应过渡期';
  if (row.step + 1 > t.guaranteed_until_step) return '保证终点后记录';
  return row.tracking_certified ? '到期评价通过' : '到期评价未通过';
}

export function trackingStatistics(u: UnifiedExecution) {
  const rows = executionPoints(u).filter((p) => p.row && p.row.tracking_committed !== false && p.minute >= p.row.deadline_step);
  return {
    count: rows.length,
    passed: rows.filter((p) => p.row!.tracking_certified).length,
    maxP: rows.length && rows.every((p) => p.pError != null) ? Math.max(...rows.map((p) => p.pError!)) : null,
    maxQ: rows.length && rows.every((p) => p.qError != null) ? Math.max(...rows.map((p) => p.qError!)) : null,
  };
}

export function sumKind(u: UnifiedExecution, state: DeviceState, kind: string, axis: 'p_mw' | 'q_mvar' = 'p_mw') {
  return u.domain.devices.resources.reduce((sum, r, i) => sum + (r.kind === kind ? state[axis][i] : 0), 0);
}

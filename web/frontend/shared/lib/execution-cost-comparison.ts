import type { SimulationResult } from '@/shared/api/simulation-client';
import type { ExecutionBill } from '../api/generated/economics';
import Decimal from 'decimal.js-light';

const targetPercent = 10;

function complete(bill: ExecutionBill) {
  return (
    Number.isInteger(bill.requested_minutes) &&
    bill.requested_minutes > 0 &&
    bill.completed_minutes === bill.requested_minutes &&
    bill.metered_minutes === bill.requested_minutes
  );
}

export function fullPeriodImport(bill: ExecutionBill) {
  const energy = bill.metered_charges?.purchased_mwh;
  if (
    !complete(bill) ||
    typeof energy !== 'number' ||
    !Number.isFinite(energy) ||
    energy < 0
  )
    return null;
  // An older export can establish its full-period total from the same meter records.
  return bill.full_period_purchased_mwh === undefined ||
    bill.full_period_purchased_mwh === energy
    ? energy
    : null;
}

function fullPeriodCost(bill: ExecutionBill) {
  const charges = bill.metered_charges;
  return charges &&
    Number.isFinite(charges.purchase_cost_cny) &&
    Number.isFinite(charges.throughput_cost_cny) &&
    Number.isFinite(bill.full_period_cost_cny) &&
    bill.full_period_cost_cny ===
      charges.purchase_cost_cny + charges.throughput_cost_cny
    ? bill.full_period_cost_cny
    : null;
}

function reduction(local: number | null, optimized: number | null) {
  const difference =
    local !== null && optimized !== null
      ? new Decimal(local).minus(optimized)
      : null;
  return {
    local,
    optimized,
    reduction: difference?.toNumber() ?? null,
    reduction_percent:
      difference && local !== null && local > 0
        ? difference.times(100).div(local).toNumber()
        : null,
  };
}

/** Match frozen inputs before comparing either sampled safety or complete-period economics. */
export function compareExecutionResults(
  current: SimulationResult,
  other: unknown,
) {
  const right = other as Partial<SimulationResult> | null;
  if (
    current.metadata.scenario_type !== 'single_microgrid' ||
    right?.metadata?.scenario_type !== 'single_microgrid' ||
    current.metadata.region !== right.metadata.region ||
    Boolean(current.local_operation) === Boolean(right.local_operation)
  ) {
    return '请选择同一区域另一种运行方式的单微网结果。';
  }
  const a = current.execution_bill,
    b = right.execution_bill;
  if (
    !a ||
    !b ||
    a.version !== 'single-execution-bill-v1' ||
    a.version !== b.version ||
    !a.comparison_input_sha256 ||
    a.comparison_input_sha256 !== b.comparison_input_sha256 ||
    a.requested_minutes !== b.requested_minutes ||
    current.request.sample_step_seconds !== right.request?.sample_step_seconds ||
    current.request.storage_enabled !== right.request?.storage_enabled
  ) {
    return '两次任务缺少一致的算例输入、时段或采样设置，无法比较。';
  }
  const [local, optimized] = current.local_operation ? [a, b] : [b, a];
  const [localRun, optimizedRun] = current.local_operation
    ? [current, right]
    : [right, current];
  const runs = [
    [localRun, local],
    [optimizedRun, optimized],
  ] as const;
  if (
    runs.some(
      ([run, bill]) =>
        run.execution_network &&
        (run.execution_network.requested_minutes !== bill.requested_minutes ||
          run.execution_network.completed_minutes !== bill.completed_minutes ||
          run.execution_network.sample_seconds !==
            run.request?.sample_step_seconds),
    )
  ) {
    return '执行安全记录与对应账单的执行时段不一致，无法比较。';
  }
  const executionNetwork = {
    local: localRun.execution_network ?? null,
    optimized: optimizedRun.execution_network ?? null,
  };
  const comparison = {
    region: current.metadata.region,
    minutes: a.requested_minutes,
    comparison_input_sha256: a.comparison_input_sha256,
    execution_network:
      executionNetwork.local || executionNetwork.optimized
        ? executionNetwork
        : null,
  };
  if (!complete(a) || !complete(b)) {
    return {
      ...comparison,
      economics: null,
      economics_issue:
        '有任务未完成或缺少计量分钟，全时段受电量降幅和费用节省率均无法判定。',
    };
  }
  const energy = reduction(
    fullPeriodImport(local),
    fullPeriodImport(optimized),
  );
  // Compare the recorded decimal MWh directly, before dividing or formatting the percentage.
  const met =
    energy.local !== null && energy.local > 0 && energy.optimized !== null
      ? new Decimal(energy.optimized)
          .times(100)
          .lte(new Decimal(energy.local).times(100 - targetPercent))
      : null;
  return {
    ...comparison,
    economics: {
      pcc_import_mwh: energy,
      pcc_import_target_percent: targetPercent,
      pcc_import_target_met: met,
      execution_cost_cny: reduction(
        fullPeriodCost(local),
        fullPeriodCost(optimized),
      ),
    },
    economics_issue: null,
  };
}

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { compareExecutionResults as comparePairedResults } from './execution-cost-comparison.ts';

function compareExecutionResults(current, other) {
  const pair = comparePairedResults(current, other);
  return typeof pair === 'string'
    ? pair
    : (pair.economics ?? pair.economics_issue);
}

function result(local, mwh, cost) {
  return {
    metadata: { scenario_type: 'single_microgrid', region: 'A' },
    request: { storage_enabled: true, sample_step_seconds: 10 },
    local_operation: local ? {} : null,
    executive_summary: { reference_plan_cost_cny: 1, overall_passed: false },
    execution_bill: {
      version: 'single-execution-bill-v1',
      comparison_input_sha256: 'a'.repeat(64),
      requested_minutes: 60,
      completed_minutes: 60,
      metered_minutes: 60,
      full_period_cost_cny: cost,
      full_period_purchased_mwh: mwh,
      metered_charges: {
        purchased_mwh: mwh,
        purchase_cost_cny: cost,
        throughput_cost_cny: 0,
      },
    },
  };
}

test('PCC import alone determines the inclusive target in either order', () => {
  const opt = result(false, 90, 94),
    local = result(true, 100, 100);
  const pair = compareExecutionResults(opt, local);
  assert.deepEqual(compareExecutionResults(local, opt), pair);
  assert.equal(pair.pcc_import_target_met, true);
  assert.deepEqual(pair.pcc_import_mwh, {
    local: 100,
    optimized: 90,
    reduction: 10,
    reduction_percent: 10,
  });
  assert.deepEqual(pair.execution_cost_cny, {
    local: 100,
    optimized: 94,
    reduction: 6,
    reduction_percent: 6,
  });
  const missed = compareExecutionResults(result(false, 110, 80), local);
  assert.equal(missed.pcc_import_target_met, false);
  assert.equal(missed.pcc_import_mwh.reduction_percent, -10);
  assert.equal(missed.execution_cost_cny.reduction_percent, 20);
});

test('threshold uses the recorded decimal energies before display rounding', () => {
  const local = result(true, 0.3, 10);
  for (const [mwh, met] of [
    [0.27, true],
    [0.2700000000000001, false],
    [0.26999999999999996, true],
  ]) {
    assert.equal(
      compareExecutionResults(result(false, mwh, 12), local)
        .pcc_import_target_met,
      met,
    );
  }
});

test('zero denominators affect only their own metric', () => {
  let pair = compareExecutionResults(
    result(true, 0, 100),
    result(false, 2, 110),
  );
  assert.equal(pair.pcc_import_target_met, null);
  assert.equal(pair.pcc_import_mwh.reduction, -2);
  assert.equal(pair.pcc_import_mwh.reduction_percent, null);
  assert.equal(pair.execution_cost_cny.reduction_percent, -10);
  pair = compareExecutionResults(result(true, 100, 0), result(false, 0, 10));
  assert.equal(pair.execution_cost_cny.reduction_percent, null);
  assert.equal(pair.pcc_import_mwh.reduction_percent, 100);
  assert.equal(pair.pcc_import_target_met, true);
});

test('older completed bills use archived import and incomplete evidence stays unknown', () => {
  const opt = result(false, 90, 94),
    local = result(true, 100, 100);
  delete local.execution_bill.full_period_purchased_mwh;
  assert.equal(compareExecutionResults(opt, local).pcc_import_target_met, true);
  for (const patch of [
    { full_period_purchased_mwh: null },
    { full_period_purchased_mwh: 1 },
  ]) {
    const pair = compareExecutionResults(opt, {
      ...local,
      execution_bill: { ...local.execution_bill, ...patch },
    });
    assert.equal(pair.pcc_import_target_met, null);
    assert.equal(pair.execution_cost_cny.reduction_percent, 6);
  }
  local.execution_bill.full_period_cost_cny = null;
  const pair = compareExecutionResults(opt, local);
  assert.equal(pair.pcc_import_target_met, true);
  assert.equal(pair.execution_cost_cny.reduction_percent, null);
});

test('partial execution and unmatched runs cannot establish full-period improvement', () => {
  const opt = result(false, 90, 94),
    local = result(true, 100, 100);
  for (const patch of [
    { completed_minutes: 59 },
    { metered_minutes: 59 },
    { comparison_input_sha256: 'b'.repeat(64) },
    { requested_minutes: 30 },
  ]) {
    assert.equal(
      typeof compareExecutionResults(opt, {
        ...local,
        execution_bill: { ...local.execution_bill, ...patch },
      }),
      'string',
    );
  }
  for (const other of [null, {}, opt, { ...local, execution_bill: null }])
    assert.equal(typeof compareExecutionResults(opt, other), 'string');
});

test('paired safety remains available for an interrupted run', () => {
  const opt = result(false, 90, 94),
    local = result(true, 100, 100);
  opt.execution_bill.completed_minutes =
    opt.execution_bill.metered_minutes = 13;
  opt.execution_network = {
    requested_minutes: 60,
    completed_minutes: 13,
    sample_seconds: 10,
  };
  local.execution_network = {
    requested_minutes: 60,
    completed_minutes: 60,
    sample_seconds: 10,
  };
  const pair = comparePairedResults(opt, local);
  assert.equal(pair.economics, null);
  assert.equal(pair.execution_network.optimized.completed_minutes, 13);
  assert.equal(pair.execution_network.local.completed_minutes, 60);
  assert.deepEqual(pair, comparePairedResults(local, opt));
  assert.equal(
    typeof comparePairedResults(opt, {
      ...local,
      execution_network: { ...local.execution_network, sample_seconds: 5 },
    }),
    'string',
  );
});

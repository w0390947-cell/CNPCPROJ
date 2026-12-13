/** Real React DOM lifecycle tests in jsdom; widgets and network are ports.
 * Charts are ports by default; the power-chart test uses real Recharts at a fixed size.
 * This exercises actual dashboard hooks, effects, batching and DOM clicks.
 * It is not browser layout or network E2E coverage.
 */
import assert from 'node:assert/strict';
import * as sldCore from '@sld-kit/core';
import * as sldReact from '@sld-kit/react';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import ts from 'typescript';

const frontend = fileURLToPath(new URL('../../', import.meta.url));
const require = createRequire(import.meta.url);
// JSON export normalizes IEEE negative zero; compare transport semantics.
const first = JSON.parse(
  JSON.stringify(
    JSON.parse(
      fs.readFileSync(
        new URL('../fixtures/synthetic-single-result.json', import.meta.url),
        'utf8',
      ),
    ),
  ),
);
const second = structuredClone(first);
second.metadata.generated_at = '2026-09-19T00:00:00+00:00';

const exportLabel = '导出本次结果 JSON';

function resultExport(document) {
  return [...document.querySelectorAll('button')].find(
    (button) => button.textContent.trim() === exportLabel,
  );
}

function previousRunLink(document, id) {
  return [...document.querySelectorAll('a')].find(
    (link) =>
      link.textContent.trim() === '查看上一次完成的结果' &&
      link.getAttribute('href')?.endsWith(id),
  );
}

function caseVersion(revision, regions) {
  return {
    revision,
    title: regions.join('、') + ' 算例',
    regions,
    start: '2026-11-24T00:00:00+08:00',
    intervals: 96,
    interval_minutes: 15,
  };
}

test('single execution separates retained target feedback from failed economic planning', async () => {
  const result = structuredClone(first);
  const u = result.single_execution.unified;
  u.target_admissions[1].origin = 'retained';
  u.economic_proposals[1].command = null;
  u.economic_proposals[1].result.status = 'violated';
  for (const row of u.steps.slice(15)) row.disposition = 'retained_feedback';
  const app = await mountDashboard({ hydrate: true, result });
  try {
    const panel = app.document.querySelector('[aria-label="单微电网执行反馈"]');
    assert.ok(panel);
    assert.match(panel.textContent, /原目标续接认证 1 个/);
    assert.match(panel.textContent, /原目标反馈续接 15 次/);
    assert.match(panel.textContent, /其中 1 次未取得可执行方案/);
    assert.match(panel.textContent, /原目标续接不计作经济规划成功/);
    const admissions = [...panel.querySelectorAll('h3')].find(
      heading => heading.textContent === '目标接纳与保证时段',
    ).parentElement;
    const sources = [...admissions.querySelectorAll('table tbody tr')].map(
      (row) => row.children[1].textContent,
    );
    assert.deepEqual(sources, ['内部规划', '原目标续接']);
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

function coreCaseFixture() {
  // A shortened synthetic result exercises presentation only; no numerical claims.
  const result = structuredClone(first);
  result.metadata.steps = 8;
  result.metadata.dt_hours = 3;
  result.request.steps = 8;
  result.request.events = [];
  result.single_execution.total_minutes = 1440;
  result.single_execution.status = 'unknown';
  result.single_execution.unified.requested_steps = 1440;
  result.single_execution.unified.status = 'unproven';
  result.single_execution.unified.hard_task.guarantee = 'unproven';
  result.single_execution.unified.hard_task.outcome = 'pending';
  result.single_execution.unified.domain.research.forecast_interpolation =
    'linear';
  result.single_execution.unified.domain.energy_task.deadline_step = 1440;
  return result;
}

function dailyLineAssessment(minutes) {
  return {
    threshold: 0.9,
    pcc_warning_minutes: minutes,
    rows: [
      {
        day: '2026-10-01',
        line: { branch_id: 'tie', label: '考核联络线', station_bus: 'load' },
        energized: true, metered_minutes: minutes,
        import_mwh: 0.02, export_mwh: 0,
        reactive_import_mvarh: 0.01, reactive_export_mvarh: 0,
        minimum_power_factor: 0.89, average_power_factor: null,
        warning_minutes: minutes, status: 'incomplete',
      },
    ],
  };
}

for (const [view, incomplete, breach] of [
  ['single_microgrid', false, true],
  ['cluster_coordination', false, true],
  ['single_microgrid', true, true],
  ['cluster_coordination', true, true],
  ['single_microgrid', false, false],
]) {
  test(view + ' replays local operating data as ' + (incomplete ? 'incomplete' : 'completed') + (breach ? ' with violations' : ' without violations'), async () => {
    const result = view === 'single_microgrid' ? structuredClone(first) : clusterFixture();
    result.metadata.profile_kind = 'local-pv-v1';
    result.single_execution = null;
    result.cluster_execution = null;
    result.timeseries = [];
    const row = {
      decision: { action: 'curtail', risk_mw: 0.1, safety_mw: 0.2, restore_mw: 0.3, before_import_mw: 0.01, cap_mw: 0.8 },
      load_mw: 2, pcc_mw: 1, wind_mw: 0, svg_mvar: 0, pv_available_mw: 1, pv_used_mw: 0.8,
      min_voltage_pu: 1, max_voltage_pu: 1, max_loading_pu: 0.2, min_pf: breach ? 0.89 : 0.96,
      violations: breach ? ['功率因数'] : [],
      device_p_mw: { pv: 0.8 }, device_q_mvar: { pv: 0 }, storage_mwh: {},
      purchased_mwh: 0.02, purchase_cost_cny: 12, throughput_cost_cny: 0,
    };
    if (view === 'single_microgrid') {
      row.storage_target_mw = { pcs: -0.5 };
      row.device_p_mw.pcs = -0.25;
      row.device_q_mvar.pcs = 0;
      row.storage_mwh.pcs = 1.2;
    }
    row.svg_power_factor = {
      svg_1: {
        target: 0.95, meter: 'T1', meter_source: 'transformer',
        meter_p_mw: 4, meter_q_mvar: 2, power_factor: 0.8944,
        output_mvar: 5, status: 'limited',
      },
    };
    result.executive_summary.headline = incomplete ? '现行运行未完成' : '现行运行已完成';
    result.validation_items = [];
    result.local_operation = {
      start: '2026-10-01T08:00:00+08:00', assumptions: { A: {} },
      sample_seconds: 10, requested_minutes: incomplete ? 15 : 1,
      regions: { A: [row] }, peak_import_mw: 1, minimum_pf: row.min_pf,
      joint_violation_minutes: view === 'cluster_coordination' ? [0] : [],
      failure: incomplete ? 'A 第 1 分钟无法取得运行点' : null,
      limits_by_region: { A: {
        min_import_mw: 0, max_import_mw: 4,
        min_voltage_pu: 0.95, max_voltage_pu: 1.05,
        min_power_factor: view === 'single_microgrid' && breach ? 0.9 : 0.95,
      } },
      ...(view === 'cluster_coordination' && {
        cluster_pcc_limits: { max_import_mw: 6, min_power_factor: 0.95 },
      }),
    };
    if (view === 'single_microgrid') {
      if (breach) result.daily_power_factor = dailyLineAssessment(1);
      result.execution_bill = {
        version: 'single-execution-bill-v1', requested_minutes: incomplete ? 15 : 1,
        completed_minutes: 1, metered_minutes: 1,
        metered_charges: { purchased_mwh: 0.02, purchase_cost_cny: 12, throughput_cost_cny: 0 },
        full_period_cost_cny: incomplete ? null : 12,
      };
    }
    const app = await mountDashboard({ view, hydrate: true, result });
    try {
      await app.clickButton('仿真过程');
      const panel = [...app.document.querySelectorAll('h2')].find(h => h.textContent === '光伏调控判断').parentElement;
      assert.equal(panel.closest('[hidden]'), null);
      assert.match(panel.textContent, /已限发/);
      assert.equal(app.document.querySelector('.topbar output[aria-label=仿真状态]').textContent,
        incomplete ? '未完成' : '已完成');
      const svgPanel = [...app.document.querySelectorAll('details')].find(
        details => details.querySelector('summary')?.textContent === 'SVG 低压侧功率因数',
      );
      assert.match(svgPanel.textContent, /主变低压侧 T1/);
      assert.match(svgPanel.textContent, /0\.8944/);
      assert.match(svgPanel.textContent, /0\.95/);
      assert.doesNotMatch(svgPanel.textContent, /出力到限|未达标/);
      const observed = [...app.document.querySelectorAll('h2')].find(h => h.textContent === '实际运行量').parentElement;
      assert.match(observed.textContent, /电压目标范围 0\.95–1\.05 pu/);
      assert.ok(observed.textContent.includes('最低并网点功率因数 ' + row.min_pf));
      assert.doesNotMatch(observed.textContent, /越限|均在限值内/);
      const table = [...app.document.querySelectorAll('details')].find(
        details => details.querySelector('summary')?.textContent === '逐台设备功率与分钟末电量',
      ).querySelector('table');
      assert.equal(table.textContent.includes('储能计划 MW'), view === 'single_microgrid');
      if (view === 'single_microgrid') {
        const battery = [...table.rows].find(tr => tr.cells[0].textContent === 'pcs');
        assert.deepEqual([...battery.cells].map(cell => cell.textContent), ['pcs', '-0.5', '-0.25', '0', '1.2']);
      }
      await app.clickButton('证据与结论');
      const verdict = [...app.document.querySelectorAll('h2')].find(h => h.textContent === '现行运行结果').parentElement;
      assert.equal(verdict.closest('[hidden]'), null);
      if (view === 'single_microgrid') {
        const bill = app.document.querySelector('[aria-label="PCC 受电量与执行费用"]');
        assert.match(bill.textContent, incomplete ? /全时段 PCC 受电量 —/ : /全时段 PCC 受电量 0\.02 MWh/);
        assert.match(bill.textContent, /购电费 12\.00 元/);
        assert.match(bill.textContent, incomplete ? /全时段实际费用 —/ : /全时段实际费用 12\.00 元/);
      } else {
        assert.match(verdict.textContent, /购电费用 12 元/);
      }
      const headline = verdict.querySelector('strong').textContent;
      assert.equal(headline, (incomplete ? '现行运行未完成' : '现行运行已完成') + (breach ? '，存在越限' : ''));
      assert.match(verdict.textContent, incomplete ? /已完成 1 \/ 15 分钟/ : /已完成 1 \/ 1 分钟/);
      assert.equal(verdict.textContent.includes('第 1 分钟无法取得运行点'), incomplete);
      const summary = verdict.querySelector('table[aria-label="运行越限汇总"]');
      if (breach) {
        assert.match(verdict.textContent, /共 1 个分钟存在越限/);
        assert.deepEqual([...summary.tBodies[0].rows[0].cells].map(cell => cell.textContent),
          ['A', '功率因数', '1', '2026-10-01 08:00']);
      } else {
        assert.equal(summary, null);
        assert.match(verdict.textContent, /已记录分钟内未发现越限/);
      }
      if (view === 'cluster_coordination') {
        assert.deepEqual([...summary.tBodies[0].rows[1].cells].map(cell => cell.textContent),
          ['集群总并网点', '集群并网点受电或功率因数', '1', '2026-10-01 08:00']);
        assert.match(verdict.textContent, /集群受电上限 6 MW/);
      } else {
        const thresholdLabel = breach ? '逐点告警线' : '功率因数下限';
        assert.ok(verdict.textContent.includes('最低并网点功率因数 ' + row.min_pf + ' · ' + thresholdLabel + (breach ? ' 0.9' : ' 0.95')));
        if (breach) {
          const daily = app.document.querySelector('[aria-label="逐线日平均功率因数"]');
          assert.match(daily.textContent, /考核联络线/);
          assert.match(daily.textContent, /日计量不完整/);
        }
      }
    } finally {
      await app.close();
    }
  });
}

function savedCaseFixture() {
  const result = coreCaseFixture();
  const execution = result.single_execution;
  execution.completed_minutes = execution.unified.steps.length;
  execution.total_minutes = execution.unified.requested_steps = execution.completed_minutes;
  return result;
}

test('partial optimized run exports the reference estimate and only the metered charges', async () => {
  const result = savedCaseFixture();
  const completed = result.single_execution.completed_minutes;
  result.single_execution.total_minutes = result.single_execution.unified.requested_steps = completed + 1;
  result.executive_summary.reference_plan_cost_cny = 6789;
  result.daily_power_factor = dailyLineAssessment(completed);
  result.request.sample_step_seconds = 10;
  const firstReverse = { minute: 0, sample_second: 20, component: 'PCC', value: -0.02, limit: 0 };
  const stop = { stage: 'execution', at: { minute: completed, reason: '模拟停止' } };
  const kinds = ['reverse_flow', 'import_below_minimum', 'import_above_maximum', 'voltage', 'branch_capacity', 'power_factor'];
  result.execution_network = {
    version: 'single-execution-network-v1', basis: 'sampled_ac_points',
    requested_minutes: completed + 1, completed_minutes: completed, sample_seconds: 10,
    checks: kinds.map(kind => ({
      kind, assessed_minutes: completed, violation_minutes: kind === 'reverse_flow' ? 1 : 0,
      first: kind === 'reverse_flow' ? firstReverse : null,
    })),
    missing_point_minutes: 1, first_missing_point: stop.at, unproven_minutes: 0, stop,
  };
  result.execution_bill = {
    version: 'single-execution-bill-v1', requested_minutes: completed + 1,
    comparison_input_sha256: 'a'.repeat(64),
    completed_minutes: completed, metered_minutes: completed,
    metered_charges: { purchased_mwh: 1, purchase_cost_cny: 79, throughput_cost_cny: 2 },
    full_period_cost_cny: null,
  };
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('证据与结论');
    const bill = app.document.querySelector('[aria-label="PCC 受电量与执行费用"]');
    assert.match(bill.textContent, /全时段 PCC 受电量 —/);
    assert.match(bill.textContent, /参考计划预计费用 6,789\.00 元/);
    assert.match(bill.textContent, /合计 81\.00 元/);
    assert.match(bill.textContent, /全时段实际费用 —/);
    const { body } = await app.exported();
    assert.deepEqual(body.execution_bill, result.execution_bill);
    assert.deepEqual(body.daily_power_factor, result.daily_power_factor);
    assert.deepEqual(body.execution_network, result.execution_network);
    const safety = app.document.querySelector('[aria-label="执行完整性与越限"]');
    assert.match(safety.textContent, /区域总 PCC 倒送确认 1 分钟/);
    assert.match(safety.textContent, /20 秒 · PCC · -0.020000000 MW/);
    assert.match(safety.textContent, /执行停止分钟执行.*模拟停止/);
    assert.match(app.document.querySelector('[aria-label="逐线日平均功率因数"]').textContent, /考核联络线/);
    const local = {
      metadata: result.metadata, request: result.request, local_operation: {},
      execution_network: {
        ...result.execution_network, completed_minutes: completed + 1,
        checks: kinds.map(kind => ({ kind, assessed_minutes: completed + 1, violation_minutes: 0 })),
        missing_point_minutes: 0, first_missing_point: null, unproven_minutes: null, stop: null,
      },
      execution_bill: {
        ...result.execution_bill, completed_minutes: completed + 1, metered_minutes: completed + 1,
        full_period_cost_cny: 81,
      },
    };
    const input = bill.querySelector('input[type=file]');
    Object.defineProperty(input, 'files', { value: [{ text: async () => JSON.stringify(local) }] });
    await act(async () => input.dispatchEvent(new app.document.defaultView.Event('change', { bubbles: true })));
    assert.match(bill.textContent, /现运行版优化版/);
    assert.match(bill.textContent, /有任务未完成或缺少计量分钟/);
    const pair = (await app.exported('导出执行安全对比')).body;
    assert.deepEqual(pair.execution_network, { local: local.execution_network, optimized: result.execution_network });
    assert.equal(pair.pcc_import_mwh, undefined);
  } finally {
    await app.close();
  }
});

test('paired result displays and exports the import verdict and independent cost savings', async () => {
  const result = savedCaseFixture();
  const minutes = result.single_execution.completed_minutes;
  result.execution_bill = {
    version: 'single-execution-bill-v1', comparison_input_sha256: 'a'.repeat(64),
    requested_minutes: minutes, completed_minutes: minutes, metered_minutes: minutes,
    metered_charges: { purchased_mwh: 90, purchase_cost_cny: 92, throughput_cost_cny: 2 },
    full_period_purchased_mwh: 90, full_period_cost_cny: 94,
  };
  const local = {
    metadata: result.metadata, request: result.request, local_operation: {},
    execution_bill: { ...result.execution_bill, full_period_purchased_mwh: 100, full_period_cost_cny: 100,
      metered_charges: { purchased_mwh: 100, purchase_cost_cny: 99, throughput_cost_cny: 1 } },
  };
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('证据与结论');
    const panel = app.document.querySelector('[aria-label="PCC 受电量与执行费用"]');
    const input = panel.querySelector('input[type=file]');
    Object.defineProperty(input, 'files', { value: [{ text: async () => JSON.stringify(local) }] });
    await act(async () => input.dispatchEvent(new app.document.defaultView.Event('change', { bubbles: true })));
    assert.match(panel.textContent, /PCC 受电量降幅目标 10% · 达标/);
    const rows = [...panel.querySelectorAll('tbody tr')].map(row => [...row.cells].map(cell => cell.textContent));
    assert.deepEqual(rows, [
      ['PCC 受电量（MWh）', '100', '90', '10', '10%'],
      ['实际运行费用（元）', '100.00', '94.00', '6.00', '6%'],
    ]);
    const {body} = await app.exported('导出双指标对比结果');
    assert.equal(body.pcc_import_target_met, true);
    assert.equal(body.pcc_import_mwh.reduction_percent, 10);
    assert.equal(body.execution_cost_cny.reduction_percent, 6);
  } finally {
    await app.close();
  }
});

function provenanceFixture() {
  const result = coreCaseFixture();
  const snapshot = '{\n  "raw_name": "山城", "value": 0\n}\n';
  result.single_execution.input_record = {
    version: 'single-input-snapshot-v1',
    recorded_at: '2026-11-06T00:00:00+00:00',
    code_snapshot_phase: 'before_run',
    code_sha256: 'a'.repeat(64),
    snapshot_scope: 'reference_and_execution',
    input_sha256: createHash('sha256').update(snapshot).digest('hex'),
    input_snapshot_json: snapshot,
    dataset_id: 'recorded-dataset', dataset_revision: 'recorded-revision',
    dataset_sha256: 'b'.repeat(64), execution_version: 'unified-single-v7',
    input_basis: 'recorded-input-basis', runtime_versions: { python: '3.13.1' },
  };
  return result;
}

function sectionValues(doc, label) {
  const panel = doc.querySelector(`[aria-label="${label}"]`);
  assert.ok(panel);
  return Object.fromEntries(
    [...panel.querySelectorAll('dt')].map((dt) => [
      dt.textContent,
      dt.nextElementSibling.textContent,
    ]),
  );
}

function provenanceValues(doc) {
  return sectionValues(doc, '仿真设置');
}

async function assertNetworkHighlight(
  diagram,
  selectors = ['.sld-busbar', '.sld-connection'],
) {
  const { MouseEvent } = diagram.ownerDocument.defaultView;
  for (const selector of selectors) {
    const element = diagram.querySelector(selector);
    assert.ok(element, selector);
    assert.notEqual(element.getAttribute('data-selected'), 'true');
    await act(async () => {
      element.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }));
    });
    assert.equal(element.getAttribute('data-selected'), 'true');
    assert.equal(diagram.querySelectorAll('[data-selected="true"]').length, 1);
  }
}

function selectedHistoryId(doc) {
  return doc.querySelector('#run-history').parentElement.dataset.selectedId;
}

test('single provenance preserves historical missing values and never fills them from preview', async () => {
  const result = coreCaseFixture();
  result.single_execution.policy.single_execution_version = null;
  const app = await mountDashboard({ hydrate: true, result });
  try {
    const values = provenanceValues(app.document);
    for (const label of ['输入来源', '边界来源', '数据集标识 / 版本']) {
      assert.equal(values[label], undefined);
    }
    assert.equal(values['输入校验摘要'], result.metadata.dataset_sha256);
    assert.equal(values['执行模型版本'], '未记录');
    assert.equal(values['结果生成时间'], result.metadata.generated_at);
    const settings = app.document.querySelector('[aria-label="仿真设置"]');
    assert.equal(settings.querySelectorAll('dl').length, 1);
    assert.doesNotMatch(settings.textContent, /预测与安全校核假设/);
    assert.equal(values['声明负荷相对误差'], '2.50%');
    assert.equal(values['风电容量扣减'], '5.00%');
    assert.equal(values['光伏容量扣减'], '15.00%');
    assert.equal(values['预测插值'], '线性');
    assert.match(values['末端安全保证条件'], /末个声明预测包络继续有效/);
    const network = app.document.querySelector('#simulation-network-inputs');
    assert.doesNotMatch(network.textContent, /模型假设|声明负荷相对误差/);
    assert.equal(settings.querySelector('button'), null);
  } finally { await app.close(); }
});

test('single provenance removes technical fields and download controls while keeping client information', async () => {
  const result = provenanceFixture();
  const original = JSON.stringify(result);
  const app = await mountDashboard({ hydrate: true, result });
  try {
    const values = provenanceValues(app.document);
    assert.equal(values['算例'], '未记录');
    assert.equal(values['求解器单次预算'], result.request.solver.time_limit_seconds + ' 秒');
    assert.match(values['求解策略'], /混合整数二阶锥优化（MISOCP）/);
    const panel = app.document.querySelector('[aria-label="仿真设置"]');
    assert.equal(panel.closest('[hidden]'), null);
    assert.equal(values['本次运行编号'], idA);
    assert.doesNotMatch(panel.textContent, /山城|源码|快照|运行环境|技术追溯详情|结果格式/);
    assert.equal(panel.querySelector('button'), null);
    assert.equal(JSON.stringify(result), original);
  } finally { await app.close(); }
});

test('single provenance distinguishes pending results and does not borrow a previous run identity', async () => {
  const result = provenanceFixture();
  const app = await mountDashboard({ hydrate: true, result });
  try {
    assert.equal(provenanceValues(app.document)['执行模型版本'], result.single_execution.policy.single_execution_version);
    await app.clickButton('运行');
    const values = provenanceValues(app.document);
    assert.equal(values['执行模型版本'], '待运行记录返回');
    assert.equal(values['数据集标识 / 版本'], undefined);
    assert.equal(values['求解策略'], '待运行记录返回');
    assert.equal(values['结果生成时间'], '待计算完成');
    assert.equal(values['预测插值'], undefined);
    await app.finish('succeeded', coreCaseFixture());
    assert.equal(provenanceValues(app.document)['结果生成时间'], result.metadata.generated_at);
  } finally { await app.close(); }
});

test('single provenance exposes committed live input record before a final result exists', async () => {
  const result = provenanceFixture();
  const u = result.single_execution.unified;
  u.domain.research.load_relative_error = 0.04;
  u.domain.research.forecast_interpolation = 'hold';
  const app = await mountDashboard({
    hydrate: true, result,
    runningStatus: { simulation_id: idA, state: 'running', stage: 'validating' },
    liveEvents: [{kind: 'initial', sequence: 1, total: 1440, initial: u.initial, domain: u.domain,
      devices: u.domain.devices, network: u.domain.network, update_steps: 15,
      input_record: result.single_execution.input_record}],
  });
  try {
    const values = provenanceValues(app.document);
    assert.equal(values['输入校验摘要'], result.single_execution.input_record.dataset_sha256);
    for (const label of ['输入来源', '边界来源', '数据集标识 / 版本']) {
      assert.equal(values[label], undefined);
    }
    assert.equal(values['执行模型版本'], 'unified-single-v7');
    assert.equal(values['结果生成时间'], '待计算完成');
    assert.equal(values['求解策略'], '待运行记录返回');
    assert.equal(values['声明负荷相对误差'], '4.00%');
    assert.equal(values['预测插值'], '保持');
  } finally { await app.close(); }
});

test('idle single provenance shows placeholders until a task exists', async () => {
  const app = await mountDashboard();
  try {
    const values = Object.values(provenanceValues(app.document));
    assert.ok(values.length > 9);
    assert.ok(values.every((value) => value === '—'));
    assert.equal(app.requests.length, 0);
  } finally { await app.close(); }
});

test('single provenance stops waiting after a failed calculation without borrowing old results', async () => {
  const app = await mountDashboard({ hydrate: true, result: provenanceFixture() });
  try {
    await app.clickButton('运行');
    await app.finish('failed');
    const values = provenanceValues(app.document);
    assert.equal(values['执行模型版本'], '未记录');
    assert.equal(values['结果生成时间'], '未生成结果');
    assert.ok(Object.values(values).every((value) => !value.includes('待运行') && !value.includes('待计算')));
  } finally { await app.close(); }
});

test('both research pages use one header status and omit the next-run and reconnection strip', async () => {
  for (const view of ['single_microgrid', 'cluster_coordination']) {
    for (const health of ['ok', 'offline']) {
      const app = await mountDashboard({ view, health });
      try {
        const header = app.document.querySelector('.topbar');
        const indicator = header.querySelector('output[aria-label="仿真状态"]');
        assert.equal(indicator.textContent, health === 'ok' ? '待运行' : '服务离线');
        assert.equal(indicator.getAttribute('aria-live'), 'polite');
        assert.equal(header.querySelector('.system-ready'), null);
        assert.equal(app.document.querySelector('.run-feedback'), null);
        assert.equal(app.document.querySelector('.context-strip'), null);
        const history = app.document.querySelector('#run-history');
        assert.ok(history);
        assert.equal(history.closest('details, [hidden]'), null);
        assert.doesNotMatch(app.document.body.textContent, /本次运行概览|查看对应记录|查看判据明细/);
      } finally {
        await app.close();
      }
    }
  }
});

test('single-grid page keeps the execution layout without inventing results', async () => {
  const app = await mountDashboard();
  try {
    assert.equal(app.document.querySelector('nav [aria-current="page"]').textContent, '单微网优化');
    assert.doesNotMatch(app.document.body.textContent, /保存记录|历史示范记录兼容性/);
    assert.equal(
      app.document.querySelector('[aria-label="打开已有单微网结果"]'),
      null,
    );
    const panel = app.document.querySelector('[aria-label="单微网仿真过程与结果"]');
    const history = panel.querySelector('#run-history');
    assert.doesNotMatch(panel.textContent, /连续时段输入与声明包络/);
    const tabs = panel.querySelector('nav[aria-label="单微网结果视图"]');
    assert.ok(history.compareDocumentPosition(tabs) & app.document.defaultView.Node.DOCUMENT_POSITION_FOLLOWING);
    assert.deepEqual([...tabs.querySelectorAll('button')].map((button) => button.textContent), [
      '共同条件', '仿真过程', '证据与结论',
    ]);
    for (const [label, title] of [
      ['共同条件', '网络、设备权限与声明初态'],
      ['仿真过程', '周期设备响应'],
      ['证据与结论', '运行结论'],
    ]) {
      await app.clickButton(label);
      const heading = [...panel.querySelectorAll('h2, h3')].find(
        (element) => !element.closest('[hidden]') && element.textContent.includes(title),
      );
      assert.ok(heading, label);
      const player = panel.querySelector('[aria-label="仿真时间回放"]');
      if (label === '仿真过程') {
        const planning = panel.querySelector('#single-planning');
        const following = app.document.defaultView.Node.DOCUMENT_POSITION_FOLLOWING;
        assert.ok(player.compareDocumentPosition(planning) & following);
        assert.ok(planning.compareDocumentPosition(heading) & following);
        assert.equal(panel.querySelector('[aria-label="参考计划"]').closest('[hidden]'), null);
        assert.equal(panel.querySelector('nav[aria-label="仿真过程视图"]'), null);
        assert.ok([...player.querySelectorAll('button, input')].every((node) => node.disabled));
        assert.match(player.textContent, /暂无可回放周期/);
      } else {
        assert.ok(player.closest('[hidden]'), label);
      }
      const inputHeadings = [...panel.querySelectorAll('h2')].filter(
        (element) =>
          !element.closest('[hidden]') &&
          element.textContent === '外部输入',
      );
      assert.equal(inputHeadings.length, label === '共同条件' ? 1 : 0, label);
      for (const [selector, chapter] of [
        ['[aria-label="仿真设置"]', '共同条件'],
        ['[aria-label="网络接线与声明初态"]', '共同条件'],
        ['[aria-label="单微网求解质量"]', '证据与结论'],
        ['[aria-label="运行结论"]', '证据与结论'],
      ]) {
        const matches = panel.querySelectorAll(selector);
        assert.equal(matches.length, 1, selector);
        assert.equal(!matches[0].closest('[hidden]'), label === chapter, selector);
      }
    }
    await app.clickButton('仿真过程');
    assert.equal(panel.querySelector('[aria-label="参考计划"]').closest('[hidden]'), null);
    assert.equal(panel.querySelector('.chart-panel').closest('[hidden]'), null);
    assert.equal(panel.querySelector('.playback-bar'), null);
    for (const label of ['仿真设置', '单微网求解质量', '单微电网执行反馈']) {
      assert.match(app.document.querySelector(`[aria-label="${label}"]`).textContent, /尚未运行仿真/);
    }
    assert.equal(app.requests.length, 0);
  } finally { await app.close(); }
});

const storageChart = '[aria-label="储能电量 / MWh，左右方向键定位周期"]';

test('single process places the historical battery curve after the power curves and shares the replay minute', async () => {
  const result = savedCaseFixture();
  const u = result.single_execution.unified;
  u.domain.energy_task.deadline_step = 20;
  u.hard_task.outcome = 'missed';
  result.validation_items = [
    { code: 'SINGLE_HARD_TASK', label: '原期限电量任务', scope: 'SC', passed: false, assessment_status: 'violated', explanation: '原期限任务未完成' },
  ];
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('仿真过程');
    await app.changeInput('[aria-label="选择仿真分钟"]', 20);
    const chart = app.document.querySelector(storageChart);
    assert.equal(chart.closest('[hidden]'), null);
    const power = app.document.querySelector('[aria-label="设备有功 / MW，左右方向键定位周期"]');
    assert.ok(power.compareDocumentPosition(chart) & app.document.defaultView.Node.DOCUMENT_POSITION_FOLLOWING);
    assert.match(chart.closest('figure').textContent, /原任务截止 T 20/);
    const table = app.document.querySelector('[aria-label="所选周期设备状态"] table');
    assert.match(table.caption.textContent, /20 min/);
    await act(async () => chart.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true })));
    assert.match(table.caption.textContent, /19 min/);
    assert.equal(app.document.querySelector('[aria-label="选择仿真分钟"]').value, '19');
    await app.clickButton('证据与结论');
    assert.match(app.document.querySelector('[aria-label="运行结论"]').textContent, /原期限电量任务/);
    assert.equal(app.requests.length, 0);
  } finally {
    await app.close();
  }
});

test('single battery curve marks recorded energy events and uses the same device selector as the power plots', async () => {
  const result = savedCaseFixture();
  const resources = result.single_execution.unified.domain.devices.resources;
  const storage = resources.find(({ kind }) => kind === 'storage');
  result.storage_energy_event_results = [
    { event_id: 'charge', region: 'SC', device_id: storage.resource_id, device_name: '试验储能',
      deadline_minute: 4, target_mwh: 1.006, tolerance_mwh: 0.001, actual_mwh: 1.0061, status: 'met' },
    { event_id: 'discharge', region: 'SC', device_id: storage.resource_id, device_name: '试验储能',
      deadline_minute: 9, target_mwh: 0.998, tolerance_mwh: 0.001, actual_mwh: 1.005, status: 'missed' },
  ];
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('仿真过程');
    const figure = app.document.querySelector(storageChart).closest('figure');
    assert.match(figure.textContent, /电量目标 4/);
    assert.match(figure.textContent, /电量目标 9/);
    assert.doesNotMatch(figure.textContent, /原任务截止/);
    assert.equal(app.document.querySelector('[aria-label="储能电量事件结果"]'), null);
    assert.equal(app.document.getElementById('single-energy-task-evidence'), null);
    const deviceSelector = '[aria-label="选择实际响应资源"]';
    await app.changeSelect(deviceSelector, resources[0].resource_id);
    assert.equal(app.document.querySelector(storageChart), null);
    await app.changeSelect(deviceSelector, storage.resource_id);
    const chart = app.document.querySelector(storageChart);
    const targetLabel = [...chart.querySelectorAll('svg text')].find((label) => label.textContent === '电量目标 9');
    assert.ok(targetLabel);
    const targetX = Number(targetLabel.parentElement.querySelector('line').getAttribute('x1'));
    chart.getBoundingClientRect = () => ({ left: 0, width: Number(chart.querySelector('svg').getAttribute('viewBox').split(' ')[2]) });
    await act(async () => chart.dispatchEvent(new window.MouseEvent('click', {
      clientX: targetX, bubbles: true, detail: 1,
    })));
    assert.equal(app.document.querySelector('[aria-label="选择仿真分钟"]').value, '9');
  } finally {
    await app.close();
  }
});

test('an empty terminal target map keeps the battery chart and shows no deadline task', async () => {
  const result = savedCaseFixture();
  result.single_execution.storage_terminal_targets_mwh = {};
  result.single_execution.unified.domain.energy_task = null;
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('仿真过程');
    const figure = app.document.querySelector(storageChart).closest('figure');
    assert.match(figure.textContent, /已记录电量.*物理下限.*物理上限/);
    assert.doesNotMatch(figure.textContent, /任务下限|任务上限|原任务截止|电量目标/);
  } finally { await app.close(); }
});

test('single process shows combined storage energy until a specific battery is selected', async () => {
  const u = savedCaseFixture().single_execution.unified;
  const resource = u.domain.devices.resources.find(({ kind }) => kind === 'storage');
  const secondId = 'storage-2';
  const second = { ...resource, resource_id: secondId };
  const state = {
    p_mw: [...u.initial.p_mw, 0],
    q_mvar: [...u.initial.q_mvar, 0],
    storage_energy_mwh: { [resource.resource_id]: 2, [secondId]: 3 },
  };
  const app = await mountDashboard({
    hydrate: true,
    runningStatus: { simulation_id: idA, state: 'running', stage: 'validating' },
    liveEvents: [{
      kind: 'initial',
      sequence: 1,
      total: 30,
      initial: state,
      devices: {
        ...u.domain.devices,
        resources: [...u.domain.devices.resources, second],
        storages: [resource, second].map(({ resource_id }) => ({
          resource_id, energy_mwh: { low: 0, high: 4 },
          eta_charge: 1, eta_discharge: 1,
        })),
      },
      network: u.domain.network,
    }],
  });
  try {
    const figure = () => app.document.querySelector(storageChart).closest('figure');
    assert.match(figure().textContent, /储能合计电量/);
    await app.changeSelect('[aria-label="选择实际响应资源"]', secondId);
    assert.match(figure().textContent, /已记录电量/);
    const table = app.document.querySelector('[aria-label="所选周期设备状态"] table');
    assert.equal(table.tBodies[0].rows.length, 1);
    assert.match(table.tBodies[0].rows[0].cells[5].textContent, /^3(\.0+)?$/);
  } finally {
    await app.close();
  }
});

test('single execution pauses manual playback outside the simulation process and keeps its position', async () => {
  const app = await mountDashboard({ hydrate: true, result: savedCaseFixture() });
  const slider = () => app.document.querySelector('[aria-label="选择仿真分钟"]');
  try {
    await app.clickButton('仿真过程');
    await app.changeInput('[aria-label="选择仿真分钟"]', 5);
    await app.clickButton('播放轨迹');
    assert.match(slider().parentElement.textContent, /暂停轨迹播放/);
    const position = slider().value;
    await app.clickButton('共同条件');
    assert.ok(slider().closest('[hidden]'));
    await new Promise((resolve) => setTimeout(resolve, 320));
    await app.clickButton('仿真过程');
    assert.equal(slider().value, position);
    assert.ok([...slider().parentElement.querySelectorAll('button')].some(
      (button) => button.textContent === '播放轨迹',
    ));
    await app.clickButton('跟随最新周期');
    assert.equal(Number(slider().value), savedCaseFixture().single_execution.unified.steps.length);
    assert.equal(app.requests.length, 0);
  } finally {
    await app.close();
  }
});

test('scheduled P/Q receipts follow the completed minute in single-grid replay', async () => {
  const result = savedCaseFixture();
  const execution = result.single_execution.unified;
  const storage = execution.domain.devices.resources.find(({ kind }) => kind === 'storage');
  const request = {
    event_type: 'device_pq_command', event_id: 'request-1', target: 'SC',
    device_id: storage.resource_id, start_minute: 2, validity_minutes: 1,
    p_mw: -0.2, q_mvar: 0,
  };
  const shortened = { ...request, event_id: 'request-2', start_minute: 4, validity_minutes: 3, p_mw: 0.3 };
  execution.domain.device_command_events = [request, shortened];
  Object.assign(execution.steps[2], {
    disposition: 'scheduled_command',
    device_command_receipts: [{
      request, accepted: true, status: 'expired', reason: '通过执行校核',
      applied_p_mw: -0.2, applied_q_mvar: 0, actual_p_mw: -0.1, actual_q_mvar: 0,
    }],
  });
  Object.assign(execution.steps[4], {
    disposition: 'scheduled_command',
    device_command_receipts: [{
      request: shortened, accepted: true, status: 'released_early', reason: '保护第 9 分钟末的电量目标',
      applied_p_mw: 0.075, applied_q_mvar: 0, actual_p_mw: 0.03, actual_q_mvar: 0,
    }],
  });
  const app = await mountDashboard({ hydrate: true, result });
  const receipt = '[aria-label="本周期设备 P/Q 指令回执"]';
  try {
    await app.clickButton('仿真过程');
    await app.click('[aria-label="设备 P/Q 指令回执"] details > summary');
    await app.click('[aria-label="编排设备指令"] button');
    assert.equal(app.document.querySelector('[aria-label="选择仿真分钟"]').value, '3');
    assert.match(app.document.querySelector(receipt).textContent, /-0.2 \/ 0.*-0.1 \/ 0.*已受理 · 到期未达到目标/);
    await app.changeInput('[aria-label="选择仿真分钟"]', 4);
    assert.equal(app.document.querySelector(receipt), null);
    await app.changeInput('[aria-label="选择仿真分钟"]', 5);
    assert.match(app.document.querySelector(receipt).textContent, /0.3 \/ 0.*0.075 \/ 0.*已提前交回自动控制.*第 9 分钟/);
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

test('single process shows a planned window while its execution is unavailable', async () => {
  const result = savedCaseFixture();
  const execution = result.single_execution.unified;
  execution.steps = execution.steps.slice(0, 15);
  execution.economic_proposals = execution.economic_proposals.slice(1);
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('仿真过程');
    const planning = app.document.getElementById('single-planning');
    assert.equal(planning.querySelector('input[type="range"]'), null);
    await app.clickButton('按窗口');
    const player = app.document.querySelector('[aria-label="仿真时间回放"]');
    assert.match(player.textContent, /第 1 \/ 1 个窗口 · 规划范围 15–30 分钟（15 分钟）/);
    await app.clickButton('查看此窗口');
    const response = () => app.document.getElementById('single-device-response');
    assert.match(response().textContent, /所选分钟尚无执行记录/);
    assert.equal(planning.querySelector('h2').textContent, '滚动规划与执行决策');
    assert.match(planning.textContent, /窗口起点为已完成第 15 周期/);
    const heading = [...planning.querySelectorAll('h3')].find(
      (item) => item.textContent === '规划见证与目标分配',
    );
    assert.ok(heading);
    const evidence = heading
      .closest('section')
      .querySelector('[aria-label="实际状态继承与经济候选"]');
    assert.ok(evidence);
    assert.equal(evidence.closest('details, [hidden]'), null);
    await app.clickButton('按分钟');
    await app.clickButton('查看上一周期');
    assert.match(app.document.querySelector('[aria-label="当前仿真时间"]').textContent, /当前位置 00:15/);
    assert.doesNotMatch(response().textContent, /所选分钟尚无/);
  } finally {
    await app.close();
  }
});

for (const withCycles of [true, false]) {
  test('single verdict retains tracking failures ' + (withCycles ? 'with cycle records' : 'without cycle records'), async () => {
    const result = savedCaseFixture();
    const u = result.single_execution.unified;
    u.tracking_status = 'violated';
    if (withCycles) {
      u.steps.forEach(row => {
        row.deadline_step = 5;
        row.tracking_certified = row.step !== 0 && row.step !== 6;
      });
    } else {
      delete u.steps;
    }
    result.validation_items = [
      { code: 'INCOMPLETE', label: '覆盖范围', passed: false, assessment_status: 'unknown', explanation: '' },
      { code: 'UNTESTED', label: '缺少输入', passed: false, assessment_status: 'not_computed', explanation: '' },
      { code: 'SINGLE_CYCLE_TRACKING', label: '周期末跟踪', scope: 'SC', passed: false, assessment_status: 'violated', explanation: '已记录跟踪失败' },
    ];
    result.executive_summary.overall_passed = false;
    const app = await mountDashboard({ hydrate: true, result });
    try {
      await app.clickButton('证据与结论');
      const verdict = app.document.querySelector('[aria-label="运行结论"]');
      for (const label of ['未通过', '证据不足', '未执行']) {
        const term = [...verdict.querySelectorAll('dt')].find(node => node.textContent === label);
        assert.equal(term.nextElementSibling.textContent, '1 项');
      }
      await app.clickButton('仅看未通过');
      assert.equal(verdict.querySelectorAll('[aria-label="校核判据"] li').length, 1);
      const check = '#single-check-SINGLE_CYCLE_TRACKING-SC';
      assert.equal(verdict.querySelector('details'), null);
      assert.match(verdict.querySelector(check).textContent, /已记录跟踪失败/);
      const player = '[aria-label="选择仿真分钟"]';
      if (withCycles) {
        await app.clickButton('仿真过程');
        await app.changeInput(player, 7);
        await app.clickButton('共同条件');
        assert.ok(app.document.querySelector(player).closest('[hidden]'));
        await app.clickButton('仿真过程');
        assert.equal(app.document.querySelector(player).value, '7');
      } else {
        await app.clickButton('仿真过程');
        assert.ok(!app.document.querySelector(player).disabled);
        await app.changeInput(player, 1);
        assert.match(app.document.getElementById('single-device-response').textContent, /尚无执行记录/);
      }
      assert.equal(app.requests.length, 0);
    } finally { await app.close(); }
  });
}

test('single-grid display codes historical names and nested evidence without changing the source record', async () => {
  const result = savedCaseFixture();
  result.single_execution.reason = '山城执行记录';
  result.validation_items[0].explanation = '山城历史判据';
  result.single_execution.unified.hard_task.reason = 'Shancheng 原期限任务';
  result.single_execution.unified.economic_proposals[0].result.reason =
    '山城滚动规划';
  const original = JSON.stringify(result);
  const app = await mountDashboard({
    hydrate: true,
    result,
    runningStatus: {
      simulation_id: idA,
      state: 'succeeded',
      result_available: true,
      name: '山城历史记录',
    },
  });
  try {
    for (const label of [
      '共同条件',
      '仿真过程',
      '证据与结论',
    ]) {
      await app.clickButton(label);
      assert.doesNotMatch(
        app.document.body.textContent,
        /山城|化子坪|榆树|延安|shancheng/i,
      );
      for (const element of app.document.querySelectorAll(
        '[title], [aria-label]',
      )) {
        assert.doesNotMatch(
          `${element.getAttribute('title')} ${element.getAttribute('aria-label')}`,
          /山城|化子坪|榆树|shancheng/i,
        );
      }
    }
    assert.match(app.document.body.textContent, /SC历史记录/);
    assert.match(app.document.body.textContent, /SC 原期限任务/);
    assert.equal(JSON.stringify(result), original);
  } finally {
    await app.close();
  }
});

test('single-grid result shows the selected custom case, its topology, and its forecast origin', async () => {
  const result = structuredClone(first);
  result.metadata.region = 'TEST_D';
  result.metadata.steps = 4;
  result.metadata.dt_hours = 0.25;
  result.request.region = 'TEST_D';
  const execution = result.single_execution;
  execution.region = 'TEST_D';
  execution.total_minutes = execution.unified.requested_steps = 60;
  const network = execution.unified.domain.network;
  const busId = id => id.replace('SC_', 'TEST_D_');
  network.buses = network.buses.map(busId);
  for (const node of result.topology_nodes) node.id = busId(node.id);
  for (const edge of result.topology_edges) {
    edge.id = busId(edge.id);
    edge.source = busId(edge.source);
    edge.target = busId(edge.target);
  }
  for (const resource of execution.unified.domain.devices.resources) {
    resource.bus = busId(resource.bus);
  }
  execution.input_forecast = {
    start: '2026-11-24T09:00:00+08:00', step_minutes: 15,
    load_p: [], load_q: [], wind_available: [], pv_available: [],
  };
  const version = { ...caseVersion(result.metadata.dataset_sha256, ['TEST_D']), intervals: 4 };
  const app = await mountDashboard({ result, caseVersions: [version], selectedCase: version.revision });
  try {
    await app.click('.run-button');
    const [submission] = app.requests;
    assert.equal(submission.case_id, version.revision);
    assert.equal(submission.request.region, 'TEST_D');
    assert.equal(submission.request.steps, 4);
    const panel = app.document.querySelector('[aria-label="单微网仿真过程与结果"]');
    const common = provenanceValues(app.document);
    assert.equal(common['仿真区域'], 'TEST_D');
    const inputs = sectionValues(app.document, '外部输入');
    assert.equal(inputs['参考计划时域'], '4 个时段 · 每时段 15 min');
    assert.equal(inputs['输入起点'], '2026-11-24T09:00:00+08:00');
    assert.equal(common['参考计划时域'], undefined);
    assert.equal(common['输入起点'], undefined);
    assert.equal(common['执行时域 / 控制步长'], '60 min / 1 min');
    const networkPanel = panel.querySelector('[aria-label="网络接线与声明初态"]');
    assert.equal(networkPanel.querySelectorAll('svg').length, 1);
    assert.ok(networkPanel.querySelector('[data-bus="TEST_D_PCC"]'));
    assert.equal(networkPanel.closest('details, [hidden]'), null);
    assert.equal(panel.querySelectorAll('[data-bus="SC_PCC"]').length, 0);
    await app.clickButton('仿真过程');
    assert.match(panel.textContent, /30 \/ 60 周期/);
    assert.equal(panel.querySelectorAll('[aria-label="选择仿真分钟"]').length, 1);
  } finally { await app.close(); }
});

test('single-grid page displays committed live data before final result exists', async () => {
  const result = coreCaseFixture();
  const u = result.single_execution.unified;
  const row = {
    ...u.steps[0],
    first_forecast_excursion: { second: 20, subject: 'WT1', constraint: 'minute_availability' },
    external_continuation: 'certified',
  };
  const app = await mountDashboard({
    hydrate: true,
    result,
    runningStatus: {
      simulation_id: idA,
      state: 'running',
      stage: 'validating',
    },
    liveEvents: [
      {
        kind: 'initial',
        sequence: 1,
        total: 1440,
        update_steps: 15,
        initial: u.initial,
        devices: u.domain.devices,
        network: u.domain.network,
      },
      {
        kind: 'planning_window', sequence: 2,
        window: { start_minute: 0, end_minute: 60, configured_minutes: 15, storage_deadline_minute: 59,
          source: 'rolling', status: 'planning' },
      },
      {
        kind: 'planning_window', sequence: 3,
        window: { start_minute: 0, end_minute: 60, configured_minutes: 15, storage_deadline_minute: 59,
          source: 'rolling', status: 'available' },
      },
      {
        kind: 'cycle',
        sequence: 4,
        minute: 1,
        row,
        voltage: null,
        network_certified: true,
        tracking_until: 15,
        message: '山城设备执行与反馈',
      },
    ],
  });
  try {
    const panel = app.document.querySelector('[aria-label="单微网仿真过程与结果"]');
    assert.ok(panel);
    assert.match(panel.textContent, /1 \/ 1440 周期/);
    const planning = panel.querySelector('#single-planning');
    assert.match(planning.textContent, /本轮执行区间 0–15 分钟 · 规划范围 0–60 分钟（60 分钟）/);
    assert.match(planning.textContent, /已取得计划/);
    assert.match(planning.textContent, /配置前瞻 15 分钟/);
    assert.match(planning.textContent, /第 59 分钟的储能电量目标/);
    assert.match(panel.textContent, /SC设备执行与反馈/);
    assert.match(panel.querySelector('output[aria-label="当前运行阶段"]').textContent, /SC设备执行与反馈/);
    const player = panel.querySelector('[aria-label="仿真回放控制"]');
    await app.clickButton('查看上一周期');
    assert.match(panel.querySelector('[aria-label="当前仿真时间"]').textContent, /0 \/ 1440 周期/);
    assert.match(player.textContent, /已完成 1 \/ 1440 周期/);
    await app.clickButton('跟随最新周期');
    assert.doesNotMatch(app.document.body.textContent, /山城|化子坪|榆树/);
    assert.match(panel.textContent, /所选周期设备状态/);
    assert.match(panel.textContent, /第 20 秒首次采样到WT1 的分钟内可用功率越出预测范围/);
    assert.match(panel.textContent, /已从实际末态重新认证后续执行/);
    assert.equal(panel.querySelector(storageChart).closest('[hidden]'), null);
    assert.match(
      panel.textContent,
      /规划、目标接纳及网络校核等完整证据将在结果生成后显示/,
    );
    assert.match(
      panel.textContent,
      new RegExp(row.after.energy_mwh.toFixed(4)),
    );
    assert.ok(resultExport(app.document).disabled);
    await app.reportStatus({ simulation_id: idA, state: 'failed' });
    assert.match(panel.textContent, /计算已停止/);
    assert.match(panel.textContent, /1 \/ 1440 周期/);
    const wiring = await app.showPlanNetwork();
    assert.match(wiring.textContent, /第 0 周期/);
    assert.ok(wiring.querySelector('[aria-label="单微网共同条件网络"] svg'));
    assert.equal(wiring.querySelectorAll('svg').length, 1);
  } finally {
    await app.close();
  }
});

test('the same charts and topology continue from live execution into the final result', async () => {
  const result = coreCaseFixture();
  const u = result.single_execution.unified;
  const row = u.steps[0];
  const startup = {
    start: '2026-11-26T08:00:00+08:00',
    observation: row.observed,
    branches: result.topology_edges,
    certificate: { certified: true },
    branch_sending_p_mw_bounds: u.domain.network.branches.map((_, i) =>
      i === 0 ? { low: 2, high: 2.1 } : { low: -0.001, high: 0.001 },
    ),
  };
  result.single_execution.initial_network = startup;
  const app = await mountDashboard({
    hydrate: true,
    result,
    runningStatus: {
      simulation_id: idA,
      state: 'running',
      stage: 'validating',
    },
    liveEvents: [
      {
        kind: 'initial',
        sequence: 1,
        total: 1440,
        initial: u.initial,
        devices: u.domain.devices,
        network: u.domain.network,
        initial_network: startup,
      },
      {
        kind: 'cycle',
        sequence: 2,
        minute: 1,
        row,
        voltage: null,
        network_certified: null,
        tracking_until:
          u.plans[row.plan_index]?.tracking?.guaranteed_until_step ?? null,
        message: '设备执行与反馈',
      },
    ],
  });
  try {
    const panel = app.document.querySelector('[aria-label="单微网仿真过程与结果"]');
    const chart = panel.querySelector(
      '[aria-label="设备有功 / MW，左右方向键定位周期"]',
    );
    const topology = panel.querySelector('[aria-label="实时网络节点与接线"]');
    assert.ok(chart && topology);
    assert.ok(topology.querySelector('[data-device-symbol="svg"] path'));
    const initialArrow = () => panel.querySelector('[aria-label="单微网共同条件网络"] [data-flow-branch="SC_GRID_LINK"]');
    assert.equal(initialArrow().getAttribute('data-flow-direction'), '1');
    assert.equal(topology.querySelectorAll('.sld-busbar').length, u.domain.network.buses.length);
    assert.equal(topology.querySelectorAll('.sld-connection').length, u.domain.network.branches.length);
    const firstBus = u.domain.devices.resources[0].bus;
    const busIndex = u.domain.network.buses.indexOf(firstBus);
    await app.changeSelect('[aria-label="实时网络节点与接线"] select', 'bus-' + busIndex);
    const busPower = (state) => u.domain.devices.resources.reduce(
      (total, resource, index) => total + (resource.bus === firstBus ? state.p_mw[index] : 0),
      0,
    ).toFixed(3);
    const busDetails = () => topology.querySelector('[data-topology-value]').textContent;
    await app.clickButton('查看上一周期');
    assert.ok(busDetails().includes('设备有功 ' + busPower(u.initial) + ' MW'));
    await app.clickButton('查看下一周期');
    assert.ok(busDetails().includes('设备有功 ' + busPower(row.after) + ' MW'));
    const before = panel.querySelector('[aria-label="选择仿真分钟"]').value;
    assert.equal(before, '1');
    await app.reportStatus({
      simulation_id: idA,
      state: 'succeeded',
      result_available: true,
    });
    await app.finish('succeeded', result);
    assert.equal(initialArrow().getAttribute('data-flow-direction'), '1');
    assert.equal(
      app.document.querySelector('[aria-label="单微网仿真过程与结果"]'),
      panel,
    );
    assert.equal(
      panel.querySelector('[aria-label="设备有功 / MW，左右方向键定位周期"]'),
      chart,
    );
    assert.equal(
      panel.querySelector('[aria-label="实时网络节点与接线"]'),
      topology,
    );
    assert.equal(
      panel.querySelector('[aria-label="选择仿真分钟"]').value,
      '1',
    );
    assert.ok(!panel.querySelector('[aria-label="选择仿真分钟"]').disabled);
    assert.match(
      panel.textContent,
      new RegExp(row.after.energy_mwh.toFixed(4)),
    );
    await app.clickButton('仿真过程');
    const process = panel.querySelector('[aria-label="单微网仿真过程"]');
    assert.equal(process.hidden, false);
    assert.equal(process.querySelector('details, summary'), null);
    const headings = [...process.querySelectorAll('h2, h3')].map(
      (heading) => heading.textContent,
    );
    for (const title of [
      '算法模块与数据交接',
      '规划见证与目标分配',
      '设备状态与动作额度',
      '详细执行证据',
    ]) {
      assert.ok(headings.includes(title), `缺少标题 ${title}`);
    }
    const details = process.querySelector('[aria-label="单微网详细执行证据"]');
    assert.ok(details);
    assert.equal(details.closest('[hidden]'), null);
    const evidenceTabs = [...details.querySelectorAll('fieldset button')];
    assert.deepEqual(
      evidenceTabs.map((button) => button.textContent),
      ['关键周期设备状态', 'PCC 目标跟踪', '网络与约束证据'],
    );
    assert.equal(evidenceTabs[0].getAttribute('aria-pressed'), 'true');
    assert.ok(details.querySelector('[aria-label="关键周期设备状态"]'));
    assert.equal(
      panel.querySelector('[aria-label="选择仿真分钟"]').value,
      '1',
    );
    const selectedDevices = () => panel.querySelector('[aria-label="所选周期设备状态"] caption').textContent;
    assert.match(selectedDevices(), /1 min 完成节点/);
    assert.equal(
      panel.querySelectorAll('[aria-label="实际执行回放控制"]').length,
      0,
    );
    assert.equal(
      panel.querySelectorAll('[aria-label="实时网络节点与接线"]').length,
      1,
    );
    await app.clickButton('跟随最新周期');
    assert.equal(
      panel.querySelector('[aria-label="选择仿真分钟"]').value,
      '30',
    );
    assert.match(selectedDevices(), /30 min 完成节点/);
    await app.clickButton('PCC 目标跟踪');
    assert.match(details.textContent, /12 \/ 12 通过/);
    assert.equal(details.querySelectorAll('figure').length, 0);
    await app.changeInput('[aria-label="选择仿真分钟"]', 16);
    assert.equal(
      panel.querySelector('[aria-label="选择仿真分钟"]').value,
      '16',
    );
    assert.match(details.textContent, /D=25/);
    assert.equal(panel.querySelector('[aria-label="选择滚动规划窗口"]'), null);
    assert.equal(panel.querySelector('[aria-label="选择仿真分钟"]').value, '16');
    assert.match(panel.querySelector('#single-planning').textContent, /窗口起点为已完成第 15 周期/);
    await app.clickButton('网络与约束证据');
    assert.equal(evidenceTabs[2].getAttribute('aria-pressed'), 'true');
    assert.equal(
      panel.querySelectorAll('[aria-label="实时网络节点与接线"]').length,
      1,
    );
    assert.equal(
      panel.querySelectorAll('[aria-label="实际网络接线与节点证据"]').length,
      0,
    );
    assert.ok(
      panel.querySelector('[aria-label="PCC P 跟踪 / MW，左右方向键定位周期"]'),
    );
    assert.ok(
      panel.querySelector(
        '[aria-label="PCC Q 跟踪 / Mvar，左右方向键定位周期"]',
      ),
    );
    await app.clickButton('仿真过程');
    assert.equal(chart.closest('[hidden]'), null);
    assert.equal(details.parentElement.hidden, false);
    assert.equal(
      panel.querySelector('[aria-label="选择仿真分钟"]').value,
      '16',
    );
    await app.changeSelect(
      '[aria-label="选择实际响应资源"]',
      u.domain.devices.resources[0].resource_id,
    );
    const deviceTable = [...panel.querySelectorAll('table')].find(
      (table) => table.caption?.textContent.includes('所选周期设备状态'),
    );
    const selectedResource = u.domain.devices.resources[0];
    const selectedCycle = u.steps[15];
    assert.match(deviceTable.caption.textContent, /16 min/);
    assert.equal(deviceTable.tBodies[0].rows.length, 1);
    const cells = deviceTable.tBodies[0].rows[0].cells;
    assert.equal(cells[0].textContent, `${selectedResource.resource_id} / ${selectedResource.bus}`);
    assert.equal(cells[1].textContent, `${selectedCycle.command.p_mw[0].toFixed(6)} / ${selectedCycle.command.q_mvar[0].toFixed(6)}`);
    assert.equal(cells[2].textContent, `${selectedCycle.after.p_mw[0].toFixed(6)} / ${selectedCycle.after.q_mvar[0].toFixed(6)}`);
    assert.match(panel.textContent, /采用命令/);
    await app.clickButton('仿真过程');
    await app.clickButton('关键周期设备状态');
    await app.clickButton('15');
    assert.equal(
      panel.querySelector('[aria-label="选择仿真分钟"]').value,
      '15',
    );
    assert.match(selectedDevices(), /15 min 完成节点/);
  } finally {
    await app.close();
  }
});

test('input curves join committed live observations to completion nodes and keep the same values in replay', async () => {
  const result = coreCaseFixture();
  const u = result.single_execution.unified;
  u.domain.economic_prices_cny_per_mwh = Array.from(
    { length: u.requested_steps }, (_, minute) => minute === 0 ? 610 : 920,
  );
  const row = u.steps[0];
  const app = await mountDashboard({
    hydrate: true, result,
    runningStatus: { simulation_id: idA, state: 'running' },
    liveEvents: [
      { kind: 'initial', sequence: 1, total: 1440, initial: u.initial,
        devices: u.domain.devices, network: u.domain.network, domain: u.domain, update_steps: 15 },
      { kind: 'cycle', sequence: 2, minute: 1, row, voltage: null,
        network_certified: true, tracking_until: 15, message: '设备执行与反馈' },
    ],
  });
  try {
    const inputPanel = '[aria-label="外部输入"]';
    const curves = () => app.document.querySelector(inputPanel);
    const loadPlot = () =>
      curves().querySelector('button[aria-label^="负荷有功 P输入曲线"]');
    const plottedNode = () => loadPlot().getAttribute('aria-label');
    const tabs = 'nav[aria-label="单微网结果视图"]';
    const currentView = () =>
      app.document.querySelector(`${tabs} [aria-current="step"]`).textContent;
    const currentCycle = () =>
      app.document.querySelector('[aria-label="选择仿真分钟"]').value;
    assert.equal(currentView(), '仿真过程');
    assert.equal(app.document.querySelectorAll(inputPanel).length, 1);
    assert.ok(curves().closest('[hidden]'));
    await app.clickButton('共同条件');
    assert.equal(curves().closest('[hidden]'), null);
    assert.match(plottedNode(), /当前完成节点 1 min/);
    assert.match(curves().textContent, /未保存原始预测曲线/);
    assert.match(curves().textContent, /观测值/);
    assert.doesNotMatch(app.document.body.textContent, /连续时段输入与声明包络/);
    assert.ok(curves().querySelector('[data-series="declared-range"]'));
    assert.ok(curves().querySelector('[data-series="declared-minimum"]'));
    assert.doesNotMatch(app.document.body.textContent, /不是现场实测|非现场|仿真观测|模拟执行|not field-validated/i);
    const observation = curves().querySelector('figure dd:last-child');
    assert.ok(observation);
    const currentValues = curves().querySelector('figure dl').textContent;
    const price = () => curves().querySelector('[aria-label="分时购电电价输入曲线"]');
    assert.match(price().textContent, /610 元\/MWh/);
    const fields = sectionValues(app.document, '外部输入');
    assert.match(fields['储能初始电量'], / MWh$/);
    assert.match(fields['储能物理范围'], / MWh$/);
    assert.equal(provenanceValues(app.document)['储能初始电量 / 物理范围'], undefined);
    assert.doesNotMatch(
      app.document.getElementById('simulation-network-inputs').textContent,
      /储能初始电量/,
    );
    assert.doesNotMatch(
      curves().textContent,
      /查看接线和设备明细|查看仿真设置/,
    );
    assert.ok(app.document.getElementById('simulation-network-inputs'));
    assert.ok(app.document.getElementById('simulation-settings'));
    const livePath = curves().querySelector('[data-series="observed"]').getAttribute('d');
    assert.ok(livePath.length > 0);
    const stepPlot = (key) => act(async () => {
      loadPlot().dispatchEvent(
        new window.KeyboardEvent('keydown', { key, bubbles: true }),
      );
    });
    await stepPlot('ArrowLeft');
    assert.match(curves().textContent, /尚未执行/);
    await stepPlot('ArrowRight');
    assert.equal(curves().querySelector('figure dl').textContent, currentValues);
    await app.reportStatus({ simulation_id: idA, state: 'succeeded', result_available: true });
    await app.finish('succeeded', result);
    assert.match(plottedNode(), /当前完成节点 1 min/);
    assert.equal(curves().querySelector('figure dl').textContent, currentValues);
    assert.doesNotMatch(app.document.body.textContent, /连续时段输入与声明包络/);
    await act(async () => {
      price().querySelector('button').dispatchEvent(
        new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }),
      );
    });
    assert.match(price().textContent, /920 元\/MWh/);
    assert.match(plottedNode(), /当前完成节点 2 min/);
    assert.doesNotMatch(
      curves().textContent,
      /输入条件|上方数值对应|规划与采用决策|设备响应|查看对应规划|查看对应响应/,
    );
    await app.clickButton('仿真过程');
    assert.equal(currentView(), '仿真过程');
    assert.equal(currentCycle(), '2');
    const planning = app.document.getElementById('single-planning');
    assert.equal(planning.closest('[hidden]'), null);
    assert.match(planning.textContent, /接纳目标 P/);
    assert.match(planning.parentElement.nextElementSibling.textContent, /当前执行方式.*PCC 目标 P/);
    assert.equal(
      app.document.getElementById('single-device-response').closest('[hidden]'),
      null,
    );
    assert.ok(curves().closest('[hidden]'));
    await app.clickButton('共同条件');
    assert.equal(currentView(), '共同条件');
    assert.match(plottedNode(), /当前完成节点 2 min/);
    assert.equal(app.document.querySelectorAll(inputPanel).length, 1);
  } finally { await app.close(); }
});

test('new live task never combines previous result evidence with current data', async () => {
  const app = await mountDashboard({ result: savedCaseFixture() });
  try {
    await app.clickButton('运行');
    assert.equal(resultExport(app.document).disabled, false);
    await app.clickButton('运行');
    assert.ok(resultExport(app.document).disabled);
    assert.equal(
      app.document.querySelector('[aria-label="单微网详细执行证据"]'),
      null,
    );
    assert.equal(selectedHistoryId(app.document), idB);
    assert.ok(
      app.document.querySelector(
        `a[href="/single-optimization?simulation=${idA}"]`,
      ),
    );
    await app.reportStatus({
      simulation_id: idB,
      state: 'failed',
      stage_label: '任务失败',
    });
    await app.finish('failed');
    assert.ok(resultExport(app.document).disabled);
    assert.ok(
      app.document.querySelector(
        `a[href="/single-optimization?simulation=${idA}"]`,
      ),
    );
  } finally {
    await app.close();
  }
});

test('single-grid result restoration rejects a cluster result', async () => {
  const app = await mountDashboard({ hydrate: true, result: clusterFixture() });
  try {
    assert.match(app.document.querySelector('[role="alert"]').textContent, /不属于当前场景/);
    assert.ok(resultExport(app.document).disabled);
    assert.equal(app.requests.length, 0);
  } finally { await app.close(); }
});

test('fleet result keeps the dataset digest and retries reading the submitted case', async () => {
  const result = savedCaseFixture();
  const revision = 'b'.repeat(64);
  const caseId = 'c'.repeat(32);
  const nextCaseId = 'd'.repeat(32);
  let reads = 0;
  const app = await mountDashboard({
    result,
    caseVersions: [
      { ...caseVersion(revision, ['SC']), case_id: caseId },
      { ...caseVersion('e'.repeat(64), ['YA_B']), case_id: nextCaseId },
    ],
    selectedCase: caseId,
    readResult: (_id, selection) => {
      assert.deepEqual({ ...selection }, { caseId, revision });
      if (++reads === 1) throw Error('暂时无法读取结果');
      return structuredClone(result);
    },
  });
  try {
    await app.clickButton('运行');
    assert.match(app.document.querySelector('[aria-label="仿真状态"]').textContent, /计算已完成，结果读取失败/);
    assert.match(app.document.querySelector('.run-error').textContent, /暂时无法读取结果/);
    assert.ok(resultExport(app.document).disabled);
    await app.changeSelect('[aria-label="选择仿真算例"]', nextCaseId);
    await app.clickButton('重新读取结果');
    assert.equal(app.requests.length, 1);
    assert.deepEqual(app.resultReads.map(({ id }) => id), [idA, idA]);
    assert.equal((await app.exported()).body.metadata.dataset_sha256, result.metadata.dataset_sha256);
  } finally {
    await app.close();
  }
});

test('single-grid plan metrics show the three quantities for the selected period', async () => {
  const result = coreCaseFixture();
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('仿真过程');
    const metrics = app.document.querySelector('[aria-label="参考计划"] dl');
    assert.deepEqual([...metrics.querySelectorAll('dt')].map(el => el.textContent), ['微网负荷', '新能源出力', 'PCC 受电']);
  } finally {
    await app.close();
  }
});

test('a historical result with only a reference plan can play its recorded periods', async () => {
  const result = savedCaseFixture();
  delete result.single_execution.unified.steps;
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('仿真过程');
    const player = app.document.querySelector('[aria-label="仿真回放控制"]');
    const slider = app.document.querySelector('[aria-label="选择仿真分钟"]');
    assert.ok(!slider.disabled);
    await app.changeInput('[aria-label="选择仿真分钟"]', 1);
    assert.match(player.textContent, /第 1 分钟尚无执行记录/);
    assert.match(app.document.getElementById('single-device-response').textContent, /尚无执行记录/);
  } finally {
    await app.close();
  }
});

test('single-grid page keeps the run cancellable and does not create a second job', async () => {
  const app = await mountDashboard({
    result: coreCaseFixture(),
    runningStatus: { simulation_id: idA, state: 'running' },
  });
  try {
    const footer = app.document.querySelector('[data-slot="sheet-footer"]');
    assert.deepEqual(
      Array.from(footer.querySelectorAll('button'), (button) => button.textContent),
      ['运行'],
    );
    assert.equal(app.document.querySelectorAll('.run-button').length, 1);
    await app.clickButton('运行');
    assert.equal(app.requests.length, 1);
    assert.equal(app.document.querySelector('[data-slot="sheet-footer"] .run-button').disabled, true);
    await app.click('.cancel-button');
    assert.equal(
      app.document.querySelector('.topbar output[aria-label="仿真状态"]').textContent,
      '已取消',
    );
    assert.equal(app.requests.length, 1);
    assert.ok(resultExport(app.document).disabled);
  } finally {
    await app.close();
  }
});

test(
  'single-grid page displays the existing full-day core result when restored',
  { skip: !process.env.SINGLE_DEMO_ARCHIVE },
  async () => {
    const result = JSON.parse(
      fs.readFileSync(process.env.SINGLE_DEMO_ARCHIVE, 'utf8'),
    );
    const app = await mountDashboard({ hydrate: true, result });
    try {
      assert.equal(app.document.querySelector('[role="alert"]'), null);
      assert.doesNotMatch(app.document.body.textContent, /不是现场实测|非现场|并非现场|待现场|仿真观测|模拟执行|not field-validated/i);
      await app.clickButton('仿真过程');
      assert.doesNotMatch(app.document.querySelector('[aria-label="参考计划"]').textContent, /储能对照收益/);
      await app.clickButton('仿真过程');
      assert.match(
        app.document.querySelector('[aria-label="当前仿真时间"]').textContent,
        /1440 \/ 1440 周期/,
      );
      await app.clickButton('PCC 目标跟踪');
      assert.match(
        app.document.querySelector('[aria-label="单微网详细执行证据"]')
          .textContent,
        /576 \/ 576 通过/,
      );
      const panel = app.document.querySelector('[aria-label="单微网仿真过程与结果"]');
      assert.match(panel.textContent, /0.0129526519/);
      await app.changeInput('[aria-label="选择仿真分钟"]', 1440);
      const battery = panel.querySelector(storageChart);
      assert.match(battery.closest('figure').textContent, /原任务截止 T 1440/);
      assert.doesNotMatch(
        app.document.querySelector('[aria-label="单微电网执行反馈"]').textContent,
        /计划经济性改善/,
      );
      assert.equal(app.requests.length, 0);
    } finally {
      await app.close();
    }
  },
);
const idA = 'a'.repeat(32),
  idB = 'b'.repeat(32);

for (const [view, terminal] of [
  ['cluster_coordination', 'failed'],
  ['cluster_coordination', 'cancelled'],
  ['cluster_coordination', 'interrupted'],
  ['cluster_coordination', 'succeeded'],
  ['single_microgrid', 'succeeded'],
  ['single_microgrid', 'offline'],
]) {
  test(`${view} shows rolling progress in the header through ${terminal}`, async () => {
    const running = {
      simulation_id: idA,
      state: 'running',
      stage: 'validating',
      stage_sequence: 4,
      total_stages: 6,
      result_available: false,
      stage_label: '滚动执行',
      rolling: {
        current_window: 2,
        completed_windows: 1,
        total_windows: 4,
        start_minute: 15,
        end_minute: 30,
        total_minutes: 60,
        phase: 'executing',
      },
    };
    const result = structuredClone(first);
    result.metadata.scenario_type = view;
    result.executive_summary.overall_passed = false;
    result.executive_summary.headline = '存在未通过项';
    const app = await mountDashboard({
      hydrate: true,
      view,
      result,
      runningStatus: running,
      health: terminal === 'offline' ? 'offline' : 'ok',
    });
    try {
      const status = () => [...app.document.querySelector('.topbar output[aria-label="仿真状态"]').children]
        .map((line) => line.textContent);
      const stage = () => app.document.querySelector('output[aria-label="当前运行阶段"]')?.textContent;
      assert.equal(app.document.querySelector('output[aria-label="滚动窗口进度"]'), null);
      if (terminal === 'offline') {
        assert.deepEqual(status(), [
          '服务离线 · 已完成 1/4 个窗口',
          '最后记录窗口 2/4 · 仿真 00:15–00:30',
        ]);
        return;
      }
      assert.deepEqual(status(), [
        '运行中 · 已完成 1/4 个窗口',
        '当前窗口 2/4 · 仿真 00:15–00:30 · 设备执行与反馈',
      ]);
      const latest = {
        ...running,
        rolling: { ...running.rolling, phase: 'completed', completed_windows: 2 },
      };
      await app.reportStatus(latest);
      assert.equal(status()[0], '运行中 · 已完成 2/4 个窗口');
      assert.equal(stage(), '滚动执行');
      assert.equal(app.document.querySelector('.run-feedback'), null);
      if (terminal === 'succeeded') {
        await app.reportStatus({
          ...latest,
          state: terminal,
          result_available: true,
          rolling: {
            ...latest.rolling,
            current_window: 4,
            completed_windows: 4,
            start_minute: 45,
            end_minute: 60,
          },
        });
        const lastWindow = '最后记录窗口 4/4 · 仿真 00:45–01:00';
        assert.deepEqual(status(), ['载入结果中 · 已完成 4/4 个窗口', lastWindow]);
        assert.equal(stage(), '执行已结束，正在读取完整结果。');
        await app.finish('succeeded', result);
        assert.deepEqual(status(), ['已完成 · 4/4 个窗口', lastWindow]);
        assert.equal(stage(), undefined);
        assert.equal(app.document.querySelector('.run-error'), null);
      } else if (terminal === 'cancelled') {
        await app.clickButton('取消仿真');
        assert.equal(status()[0], '已取消 · 已完成 2/4 个窗口');
        assert.match(stage(), /计算已停止/);
        assert.equal(app.document.querySelector('.run-error'), null);
      } else {
        await app.reportStatus({ ...latest, state: terminal });
        await app.finish('failed');
        const label = terminal === 'interrupted' ? '已中断' : '运行失败';
        assert.equal(status()[0], `${label} · 已完成 2/4 个窗口`);
        assert.match(stage(), /计算已停止/);
        assert.match(app.document.querySelector('.run-error[role="alert"]').textContent, /Controlled worker failure/);
      }
      assert.match(status()[1], /^最后记录窗口 /);
    } finally {
      await app.close();
    }
  });
}

test('dashboard draws every bus and branch recorded by a custom single-grid result', async () => {
  const recorded = structuredClone(first);
  recorded.metadata.region = recorded.request.region = 'TEST_D';
  recorded.topology_nodes = [
    'PCC',
    'MAIN',
    'WT1',
    'WT2',
    'PV1',
    'PV2',
    'FLEX',
  ].map((name) => ({
    id: `TEST_D_${name}`,
    label: name,
    kind: name.startsWith('WT')
      ? 'wind'
      : name.startsWith('PV')
        ? 'pv'
        : name.toLowerCase(),
  }));
  recorded.topology_edges = recorded.topology_nodes
    .slice(1)
    .map((node, index) => ({
      id: `branch-${index}`,
      source: index === 0 ? 'TEST_D_PCC' : 'TEST_D_MAIN',
      target: node.id,
    }));
  recorded.timeseries = [0, 1, 2].map((minute) => ({
    ...first.timeseries[0],
    time_hour: minute / 60,
    p_grid_optimized_mw: 6 + minute,
    load_mw: 14 + minute,
    wind_used_mw: 7 + minute,
    wind_q_mvar: -0.5 + minute * 0.5,
    pv_used_mw: 3 + minute,
    storage_discharge_mw: minute,
    storage_charge_mw: 1 - minute,
    svg_q_mvar: -0.5 + minute,
  }));
  const app = await mountDashboard({ hydrate: true, result: recorded });
  try {
    const section = await app.showPlanNetwork();
    assert.match(section.textContent, /两份记录的 PCC 不一致/);
    assert.ok(section.querySelector('[data-bus="SC_PCC"]'));
    assert.equal(section.querySelector('[data-bus="TEST_D_PCC"]'), null);
    await app.changeSelect('[aria-label="网络接线与声明初态"] select', 'reference');
    assert.equal(section.querySelectorAll('svg').length, 1);
    assert.equal(section.querySelector('[aria-label="单微网共同条件网络"]'), null);
    const diagram = section.querySelector('svg');
    assert.equal(section.querySelectorAll('select').length, 1);
    await assertNetworkHighlight(diagram);
    assert.doesNotMatch(section.textContent, /查看网络元件/);
    assert.match(section.textContent, /7 个母线 · 6 条支路/);
    assert.match(section.textContent, /并网点 · PCC/);
    assert.deepEqual(
      [...diagram.querySelectorAll('[data-bus]')].map((node) => node.dataset.bus),
      recorded.topology_nodes.map(({ id }) => id),
    );
    const branchEndpoints = () => [...diagram.querySelectorAll('[data-branch]')].map(
      ({ dataset }) => [dataset.branch, dataset.parent, dataset.child],
    );
    const recordedEndpoints = recorded.topology_edges.map(
      ({ id, source, target }) => [id, source, target],
    );
    assert.deepEqual(branchEndpoints(), recordedEndpoints);
    const pcc = () => [...app.document.querySelectorAll('[aria-label="参考计划"] dl > div')].find(
      (card) => card.textContent.includes('PCC 受电'),
    );
    await app.clickButton('仿真过程');
    await app.changeInput('[aria-label="选择仿真分钟"]', 0);
    assert.match(pcc().textContent, /6\.00/);
    const executionCursor = () => app.document.querySelector('[aria-label="选择仿真分钟"]');
    const reactivePower = () => [...app.document.querySelectorAll('[aria-label="当前计划时段无功"] dd')]
      .map((value) => value.textContent);
    assert.deepEqual(reactivePower(), ['-0.50 Mvar', '-0.50 Mvar']);
    await app.clickButton('查看下一周期');
    assert.match(pcc().textContent, /7\.00/);
    assert.deepEqual(reactivePower(), ['0.00 Mvar', '0.50 Mvar']);
    assert.equal(executionCursor().value, '1');
    await app.changeSelect('[aria-label="选择仿真算例"]', '');
    assert.deepEqual(branchEndpoints(), recordedEndpoints);
    assert.equal(section.querySelector('[data-bus^="YA_C"]'), null);
    assert.deepEqual((await app.exported()).body, recorded);
  } finally {
    await app.close();
  }
});

test('single power chart renders six series and noncumulative tooltip values with real Recharts', async () => {
  const recorded = structuredClone(first);
  recorded.timeseries = [0, 1, 2].map((hour) => ({
    ...first.timeseries[0],
    time_hour: hour,
    load_mw: 10,
    p_grid_optimized_mw: 6.1,
    wind_used_mw: 4,
    pv_used_mw: 2,
    storage_discharge_mw: 0,
    storage_charge_mw: 2,
    active_loss_mw: 0.1,
  }));
  const app = await mountDashboard({
    hydrate: true,
    result: recorded,
    realCharts: true,
  });
  try {
    const panel = app.document.querySelector('.chart-panel');
    assert.match(panel.textContent, /负荷、风光储与 PCC 受电/);
    assert.deepEqual(
      [...panel.querySelectorAll('li')].map((e) => e.textContent),
      ['负荷', 'PCC 受电', '风电', '光伏', '储能放电', '储能充电（零轴下方）'],
    );
    assert.equal(panel.querySelectorAll('.recharts-area').length, 4);
    assert.equal(panel.querySelectorAll('.recharts-line').length, 2);
    const surface = panel.querySelector('svg[role="application"]');
    assert.ok(surface);
    await act(async () => surface.focus());
    const details = [...panel.querySelectorAll('dl > div')].map(
      (e) => e.textContent,
    );
    assert.deepEqual(details, [
      '负荷10.00 MW',
      'PCC 受电6.10 MW',
      '风电4.00 MW',
      '光伏2.00 MW',
      '储能放电0.00 MW',
      '储能充电2.00 MW',
      '有功网损0.10 MW',
    ]);
    assert.deepEqual((await app.exported()).body, recorded);
  } finally {
    await app.close();
  }
});

test('detailed power panel is single-only and preserves explicit missing-data states', async () => {
  const recorded = structuredClone(first);
  delete recorded.timeseries[0].pv_used_mw;
  delete recorded.timeseries[0].active_loss_mw;
  const app = await mountDashboard({ hydrate: true, result: recorded });
  try {
    assert.match(
      app.document.querySelector('.chart-panel').textContent,
      /部分计划数据缺失/,
    );
    assert.deepEqual((await app.exported()).body, recorded);
  } finally {
    await app.close();
  }
  const overview = await mountDashboard({ view: 'overview', hydrate: true });
  try {
    await overview.clickButton('仿真过程');
    const panel = overview.document.querySelector('.chart-panel');
    assert.match(panel.textContent, /负荷、新能源与 PCC 受电/);
    assert.doesNotMatch(panel.textContent, /储能充电（零轴下方）/);
  } finally {
    await overview.close();
  }
});

async function mountDashboard({
  hydrate = false,
  view = 'single_microgrid',
  result = first,
  health = 'ok',
  realCharts = false,
  runningStatus = null,
  liveEvents = [],
  simulationId = idA,
  resultsById = {},
  readResult,
  caseVersions,
  selectedCase,
  initialPreview = () => new Promise(() => {}),
  caseDetails = {},
  legacyParent,
  recordedInputs = {},
} = {}) {
  const route = {
    overview: '/cluster-coordination',
    single_microgrid: '/single-optimization',
    cluster_coordination: '/cluster-coordination',
  }[view];
  assert.ok(route, `Missing route for test view ${view}`);
  const url = new URL(route, 'http://localhost');
  if (caseVersions === undefined) {
    const entry = caseVersion(
      result.metadata.dataset_sha256,
      result.metadata.region.split(','),
    );
    caseVersions = [entry];
    selectedCase ??= entry.revision;
  }
  if (hydrate) url.searchParams.set('simulation', simulationId);
  if (selectedCase) url.searchParams.set('case', selectedCase);
  if (legacyParent) url.searchParams.set('parent', legacyParent);
  const dom = new JSDOM('<div id="root"></div>', { url: url.href });
  const previous = {
    window: globalThis.window,
    document: globalThis.document,
    act: globalThis.IS_REACT_ACT_ENVIRONMENT,
  };
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const navigations = [],
    downloads = [],
    requests = [],
    resultReads = [],
    completedStatuses = new Map(),
    completedResults = new Map(),
    blobs = new Map(),
    cache = new Map();
  let pending,
    count = hydrate ? 1 : 0;
  class CaptureURL extends URL {
    static createObjectURL(blob) {
      const key = `blob:audit-${blobs.size}`;
      blobs.set(key, blob);
      return key;
    }
    static revokeObjectURL(key) {
      blobs.delete(key);
    }
  }
  dom.window.HTMLAnchorElement.prototype.click = function () {
    downloads.push({ filename: this.download, blob: blobs.get(this.href) });
  };
  const widget = (button = false) =>
    function Widget({
      children,
      className,
      disabled,
      onClick,
      role,
      'aria-label': ariaLabel,
    }) {
      return React.createElement(
        button ? 'button' : 'div',
        { className, disabled, onClick, role, 'aria-label': ariaLabel },
        children,
      );
    };
  const Icon = () => null;
  const fetch = async (_url, init) => {
    assert.equal(init.method, 'POST');
    assert.ok(_url.endsWith('/api/research/runs'));
    requests.push(JSON.parse(init.body));
    count++;
    return new Response(
      JSON.stringify({
        simulation_id: count === 1 ? idA : idB,
        state: 'running',
        name: 'Synthetic identity test',
      }),
    );
  };
  function load(file) {
    if (cache.has(file)) return cache.get(file);
    // An explicit old-source path allows a negative control without editing production.
    const sourcePath =
      file === 'components/simulation-dashboard.tsx' &&
      process.env.DASHBOARD_TEST_SOURCE
        ? process.env.DASHBOARD_TEST_SOURCE
        : path.join(frontend, file);
    const compiled = ts.transpileModule(fs.readFileSync(sourcePath, 'utf8'), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
      },
    }).outputText;
    const loadedModule = { exports: {} };
    vm.runInNewContext(
      compiled,
      {
        module: loadedModule,
        exports: loadedModule.exports,
        console,
        Error,
        process: { env: {} },
        window: dom.window,
        document: dom.window.document,
        URL: CaptureURL,
        Blob,
        URLSearchParams,
        Response,
        AbortController,
        AbortSignal,
        fetch,
        crypto: globalThis.crypto,
        setTimeout,
        clearTimeout,
        require(name) {
          if (name === 'react' || name === 'react/jsx-runtime' || name === 'decimal.js-light')
            return require(name);
          if (name === '@sld-kit/core') return sldCore;
          if (name === '@sld-kit/react') return sldReact;
          if (name === 'next/navigation')
            return { useRouter: () => ({ push: (url) => navigations.push(url) }) };
          if (name === 'next/link')
            return { default: ({ prefetch: _prefetch, ...props }) => React.createElement('a', props) };
          if (name === 'next/image')
            return { default: (props) => React.createElement('img', props) };
          if (name === '@/shared/api/simulation-client') return api;
          if (name === '@/lib/simulation-presentation')
            return load('lib/simulation-presentation.ts');
          if (name === '@/shared/ui/platform-chrome')
            return load('shared/ui/platform-chrome.tsx');
          if (name === '@/shared/lib/region-presentation')
            return load('shared/lib/region-presentation.ts');
          if (name === '@/shared/lib/execution-display-text')
            return load('shared/lib/execution-display-text.ts');
          if (name === '@/shared/lib/radial-topology')
            return load('shared/lib/radial-topology.ts');
          if (name === '@/shared/ui/single-line-diagram')
            return load('shared/ui/single-line-diagram.tsx');
          if (name === '@/shared/lib/initial-source') return load('shared/lib/initial-source.ts');
          if (name.endsWith('/device-energy') || name.endsWith('/device-energy.ts'))
            return load('shared/lib/device-energy.ts');
          if (name === './run-input-view.ts')
            return load('features/research-lab/run-input-view.ts');
          if (name === '@/features/research-lab') {
            const history = load('features/research-lab/run-history.tsx');
            return {
              ...load('features/research-lab/run-setup.tsx'),
              ...load('features/research-lab/run-evidence.tsx'),
              ...load('features/research-lab/run-conditions.tsx'),
              ...load('features/research-lab/run-input-context.ts'),
              ...load('features/research-lab/run-report.tsx'),
              ...load('features/research-lab/single-cycle-review.tsx'),
              ...load('features/research-lab/recorded-plan-point.tsx'),
              ...load('features/research-lab/network-inventory-view.tsx'),
              ...history,
              RunHistory: (props) => React.createElement(
                'div',
                { 'data-selected-id': props.selectedId },
                React.createElement(history.RunHistory, props),
              ),
            };
          }
          if (name === './client' && file === 'features/research-lab/run-evidence.tsx') {
            return {
              ...load('features/research-lab/client.ts'),
              researchApi: {
                input: async (id) => {
                  if (!recordedInputs[id]) throw Error('未保存冻结输入');
                  return typeof recordedInputs[id] === 'function'
                    ? recordedInputs[id]()
                    : structuredClone(recordedInputs[id]);
                },
              },
            };
          }
          if (name === './client' && file === 'features/research-lab/hour-run-chapters.tsx')
            return { researchApi: {} };
          if (name === './client' && file === 'features/research-lab/run-setup.tsx')
            return {
              researchApi: {
                cases: async (cluster) => {
                  assert.equal(cluster, view === 'overview' || view === 'cluster_coordination');
                  return { cases: caseVersions.map(entry => ({ ...entry, case_id: entry.case_id ?? entry.revision, input_sha256: entry.revision })) };
                },
                singleInitialPreview: initialPreview,
                case: async (revision) => {
                  if (!caseDetails[revision]) throw Error('未保存算例');
                  return structuredClone(caseDetails[revision]);
                },
                run: (case_id, request, expected_revision) =>
                  fetch('/api/research/runs', {
                    method: 'POST',
                    body: JSON.stringify({ case_id, request, expected_revision }),
                  }).then((response) => response.json()),
              },
            };
          if (name === '@/shared/lib/simulation-preferences')
            return load('shared/lib/simulation-preferences.ts');
          if (name === '@/shared/lib/simulation-pages')
            return load('shared/lib/simulation-pages.ts');
          if (name === './run-client' && file === 'features/cluster-coordination/run-live.ts')
            return { getClusterLive: api.getSimulationLive };
          if (name === '@/features/cluster-coordination')
            return load('features/cluster-coordination/index.ts');
          if (name === '@/features/computation-quality')
            return load('features/computation-quality/index.ts');
          if (name === '@/features/algorithm-flow') return { AlgorithmFlow: () => null };
          if (name === '@/features/network-topology')
            return load('features/network-topology/index.ts');
          if (name === '@/features/active-power-chart')
            return load('features/active-power-chart/index.ts');
          if (name === '@/features/simulation-progress')
            return load('features/simulation-progress/index.ts');
          if (name === '@/features/single-execution')
            return load('features/single-execution/index.ts');
          if (name.endsWith('.module.css'))
            return {
              default: new Proxy({}, { get: (_target, key) => key }),
              __esModule: true,
            };
          if (name === '@/shared/ui/result-panel' || name === '@/shared/ui/run-verdict'
              || name === '@/shared/ui/evidence-json' || name === '@/shared/ui/run-result-layout'
              || name === '@/shared/ui/run-execution-playback'
              || name === '@/shared/ui/local-operation-result'
              || name === '@/shared/ui/timeline-playback'
              || name === '@/shared/ui/storage-energy-events')
            return load(name.slice(2) + '.tsx');
          if (name.startsWith('@/shared/api/generated/') && name.endsWith('.json'))
            return { default: require(path.join(frontend, name.slice(2))), __esModule: true };
          if (name.startsWith('@/shared/api/') || name === '@/shared/lib/download' || name === '@/shared/lib/coded-region-display')
            return load(name.slice(2) + '.ts');
          if (name.startsWith('.')) {
            const relative = path.posix.join(path.posix.dirname(file), name);
            if (relative.endsWith('.json'))
              return {
                default: require(path.join(frontend, relative)),
                __esModule: true,
              };
            if (/\.tsx?$/.test(relative)) return load(relative);
            const extension = ['.ts', '.tsx'].find((ext) =>
              fs.existsSync(path.join(frontend, relative + ext)),
            );
            assert.ok(extension, `Missing relative import ${relative}`);
            return load(relative + extension);
          }
          if (name === 'lucide-react')
            return new Proxy({}, { get: () => Icon });
          if (name === 'recharts') {
            if (realCharts)
              return {
                ...require('recharts'),
                ResponsiveContainer: ({ children }) =>
                  React.cloneElement(children, { width: 760, height: 270 }),
              };
            return new Proxy({}, { get: () => Icon });
          }
          if (name === '@/components/ui/label')
            return {
              Label: ({ children, htmlFor }) =>
                React.createElement('label', { htmlFor }, children),
            };
          if (name === '@/components/ui/progress')
            return {
              Progress: ({ value, className, ...props }) =>
                React.createElement('div', {
                  ...props,
                  className,
                  role: 'progressbar',
                  'aria-valuenow': value,
                }),
            };
          if (name === '@/components/ui/sheet')
            return new Proxy(
              {
                SheetClose: ({ render, children, ...props }) =>
                  React.cloneElement(render, props, children),
                SheetFooter: ({ children }) =>
                  React.createElement('div', { 'data-slot': 'sheet-footer' }, children),
              },
              { get: (parts, key) => parts[key] ?? widget() },
            );
          // Model the Select port with a native select so real dashboard callbacks run.
          if (name === '@/components/ui/select')
            return {
              Select({ value, onValueChange, children, disabled }) {
                const trigger = React.Children.toArray(children).find(
                  (child) => child.props?.id,
                );
                return React.createElement(
                  'select',
                  {
                    id: trigger?.props.id,
                    value,
                    disabled,
                    onChange: (event) => onValueChange(event.target.value),
                  },
                  children,
                );
              },
              SelectTrigger: () => null,
              SelectValue: () => null,
              SelectContent: ({ children }) => children,
              SelectItem: ({ children, value }) =>
                React.createElement('option', { value }, children),
            };
          if (name.startsWith('@/components/ui/'))
            return new Proxy(
              {},
              { get: (_target, key) => widget(key === 'Button') },
            );
          throw new Error(`Unexpected import ${name}`);
        },
      },
      { filename: file },
    );
    cache.set(file, loadedModule.exports);
    return loadedModule.exports;
  }
  const actual = load('shared/api/simulation-client.ts');
  const api = {
    ...actual,
    getRunHistory: async () => Object.keys(recordedInputs).map((id) => ({
      simulation_id: id, research: true, name: result.request.name,
      created_at: result.metadata.generated_at, state: runningStatus?.state ?? 'succeeded',
    })),
    getHealth: async () => ({ status: health }),
    getSimulation: async (id) =>
      completedStatuses.get(id) ??
      runningStatus ?? { simulation_id: id, state: 'succeeded', name: result.request.name },
    getRecentSingleResults: async () => {
      throw new Error('The page must not query temporary job history');
    },
    getSimulationResult: async (id, _signal, selection) => {
      resultReads.push({ id, selection });
      if (readResult) return readResult(id, selection);
      if (resultsById[id] === null) throw new Error('missing result');
      return structuredClone(completedResults.get(id) ?? resultsById[id] ?? result);
    },
    getSimulationLive: async (_id, after = 0) => ({
      stream: 'test-stream',
      events: liveEvents.filter((e) => e.sequence > after),
      cursor: liveEvents.length,
      more: false,
    }),
    waitForSimulationStatus: async (status, onStatus) => {
      onStatus({ ...status, stage_label: 'Synthetic job', total_stages: 6 });
      if (count === 1 && !runningStatus) {
        const done = { ...status, state: 'succeeded', result_available: true };
        completedStatuses.set(status.simulation_id, done);
        onStatus(done);
        return done;
      }
      return new Promise((resolve, reject) => {
        pending = { resolve, reject, onStatus, status };
      });
    },
    cancelSimulation: async () => {
      const cancelled = { ...pending.status, state: 'cancelled' };
      pending.onStatus(cancelled);
      pending.reject(new actual.SimulationCancelledError());
      return cancelled;
    },
  };
  const Dashboard = load('components/simulation-dashboard.tsx').default;
  const root = createRoot(dom.window.document.getElementById('root'));
  await act(async () => {
    root.render(React.createElement(Dashboard, { initialView: view }));
  });
  return {
    document: dom.window.document,
    navigations,
    requests,
    resultReads,
    async downloadedText() {
      for (let i = 0; !downloads.length && i < 200; i++)
        await new Promise((resolve) => setTimeout(resolve, 10));
      const entry = downloads.at(-1);
      assert.ok(entry?.blob);
      return { filename: entry.filename, text: await entry.blob.text() };
    },
    async changeInput(selector, value) {
      const input = dom.window.document.querySelector(selector);
      assert.ok(input, selector);
      await act(async () => {
        Object.getOwnPropertyDescriptor(
          dom.window.HTMLInputElement.prototype,
          'value',
        ).set.call(input, String(value));
        input.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
      });
    },
    async commitInput(selector) {
      const input = dom.window.document.querySelector(selector);
      assert.ok(input, selector);
      await act(async () => {
        input.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
      });
    },
    async reportStatus(status) {
      pending.status = status;
      await act(async () => pending.onStatus(status));
    },
    async changeSelect(selector, value) {
      const select = dom.window.document.querySelector(selector);
      assert.ok(select, selector);
      assert.equal(select.disabled, false);
      await act(async () => {
        select.value = value;
        select.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
      });
    },
    async click(selector) {
      const button = dom.window.document.querySelector(selector);
      assert.ok(button, selector);
      assert.equal(button.matches(':disabled'), false);
      await act(async () => {
        button.click();
      });
    },
    async clickButton(label) {
      const button = [...dom.window.document.querySelectorAll('button')].find(
        (candidate) => candidate.textContent.trim() === label,
      );
      assert.ok(button, label);
      assert.equal(button.disabled, false);
      await act(async () => {
        button.click();
      });
    },
    async finish(outcome, nextResult = second) {
      await act(async () => {
        const done = { ...pending.status, state: outcome, result_available: outcome === 'succeeded' };
        if (['queued', 'running'].includes(pending.status.state)) {
          pending.onStatus(done);
        }
        if (outcome === 'failed')
          pending.reject(new Error('Controlled worker failure'));
        else {
          completedStatuses.set(done.simulation_id, done);
          completedResults.set(done.simulation_id, structuredClone(nextResult));
          pending.resolve(done);
        }
      });
    },
    async showPlanNetwork() {
      await this.clickButton('共同条件');
      const section = this.document.querySelector('[aria-label="网络接线与声明初态"]');
      assert.equal(section.closest('details'), null);
      return section;
    },
    async exported(label = exportLabel) {
      const button = resultExport(this.document);
      if (button?.closest('[hidden]')) {
        await this.clickButton('证据与结论');
      }
      const previous = downloads.length;
      await this.clickButton(label);
      for (let i = 0; downloads.length === previous && i < 200; i++)
        await new Promise((resolve) => setTimeout(resolve, 10));
      assert.equal(downloads.length, previous + 1);
      const download = downloads.at(-1);
      const digest = createHash('sha256').update(await download.blob.text()).digest('hex');
      assert.ok(download.filename.endsWith('-' + digest + '.json'));
      return {
        filename: download.filename.replace('-' + digest + '.json', '.json'),
        body: JSON.parse(await download.blob.text()),
      };
    },
    async close() {
      await act(async () => {
        root.unmount();
      });
      dom.window.close();
      globalThis.window = previous.window;
      globalThis.document = previous.document;
      globalThis.IS_REACT_ACT_ENVIRONMENT = previous.act;
    },
  };
}

test('archived rolling windows retain reference coverage and unsuccessful attempts in playback', async () => {
  const result = structuredClone(first);
  const u = result.single_execution.unified;
  u.economic_proposals = u.economic_proposals.filter(p => p.start_step === 0);
  u.planning_windows = [
    { start_minute: 0, end_minute: 30, configured_minutes: 15, source: 'reference', status: 'available', storage_deadline_minute: 29 },
    { start_minute: 15, end_minute: 30, configured_minutes: 15, source: 'rolling', status: 'unavailable', reason: '未取得可行解', storage_deadline_minute: 29 },
  ];
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('仿真过程');
    const plan = () => app.document.querySelector('#single-planning').textContent;
    await app.changeInput('[aria-label="选择仿真分钟"]', 1);
    assert.match(plan(), /规划范围 0–30 分钟（30 分钟）/);
    assert.match(plan(), /复用全时域参考计划/);
    await app.clickButton('按窗口');
    await app.clickButton('查看下一窗口');
    assert.match(plan(), /尝试规划 15–30 分钟（15 分钟）/);
    assert.match(plan(), /未取得计划/);
    assert.match(plan(), /未取得可行解/);
    assert.match(plan(), /常规前瞻已覆盖第 29 分钟/);
  } finally { await app.close(); }
});

test('core example links native execution time, tracking, task and rolling windows without a solve', async () => {
  const app = await mountDashboard({ hydrate: true });
  try {
    const selector = '[aria-label="单微网仿真过程与结果"]';
    await app.clickButton('仿真过程');
    await app.changeInput('[aria-label="选择仿真分钟"]', 16);
    assert.match(
      app.document.querySelector(selector).textContent,
      /当前位置 00:16 · 16 \/ 30 周期/,
    );
    assert.match(
      app.document.querySelector(selector).textContent,
      /本周期跟踪\s*响应过渡中/,
    );
    const player = app.document.querySelector('[aria-label="仿真时间回放"]');
    const minuteSlider = '[aria-label="选择仿真分钟"]';
    const windowSlider = '[aria-label="选择滚动规划窗口"]';
    const position = () => player.querySelector('[aria-label="当前仿真时间"]').textContent;
    assert.equal(player.querySelectorAll('input[type="range"]').length, 1);
    assert.equal(app.document.querySelector(windowSlider), null);
    await app.clickButton('按窗口');
    assert.equal(player.querySelectorAll('input[type="range"]').length, 1);
    assert.equal(app.document.querySelector(minuteSlider), null);
    assert.equal(player.querySelector(windowSlider).value, '2');
    await app.changeInput(windowSlider, 1);
    assert.match(player.textContent, /预览.*第 1 \/ 2 个窗口/);
    assert.match(position(), /00:16/);
    await app.commitInput(windowSlider);
    assert.match(position(), /00:01/);
    await app.clickButton('查看下一窗口');
    assert.match(position(), /00:16/);
    await app.clickButton('按分钟');
    assert.equal(player.querySelector(minuteSlider).value, '16');
    assert.match(
      app.document.querySelector(selector).textContent,
      /窗口起点为已完成第 15 周期/,
    );
    assert.match(
      app.document.querySelector(selector).textContent,
      /有限保证终点\s*G=30/,
    );
    await app.clickButton('PCC 目标跟踪');
    assert.match(
      app.document.querySelector(selector).textContent,
      /12 \/ 12 通过/,
    );
    await app.changeInput('[aria-label="选择仿真分钟"]', 25);
    assert.match(
      app.document.querySelector(selector).textContent,
      /到期评价通过/,
    );
    const battery = app.document.querySelector(storageChart);
    assert.match(
      battery.closest('figure').textContent,
      /原任务截止 T 30/,
    );
    assert.match(
      app.document.querySelector(selector).textContent,
      new RegExp(
        first.single_execution.unified.steps[24].after.energy_mwh
          .toFixed(6)
          .replace('.', '\\.'),
      ),
    );
    await app.clickButton('网络与约束证据');
    assert.match(
      app.document.querySelector(selector).textContent,
      /10 个节点、9 条支路/,
    );
    assert.match(
      app.document.querySelector(selector).textContent,
      /当前周期未记录过程网络与状态盒明细/,
    );
    assert.equal(app.requests.length, 0);
    assert.deepEqual((await app.exported()).body, first);
  } finally {
    await app.close();
  }
});

test('single-grid page uses generic setup guidance and recorded window boundaries', async () => {
  const result = structuredClone(first);
  const execution = result.single_execution.unified;
  execution.economic_proposals[1].start_step = 7;
  const app = await mountDashboard({ hydrate: true, result });
  try {
    const replay = app.document.querySelector('[aria-label="单微网仿真过程与结果"]');
    assert.doesNotMatch(replay.textContent, /使用 SC 储能算例配置|表 8-5/);
    await app.clickButton('仿真过程');
    assert.match(replay.textContent, /关键周期设备状态/);
    const table = replay.querySelector('[aria-label="关键周期设备状态"]');
    const periods = [...table.querySelectorAll('tbody button')].map(
      (button) => Number(button.textContent),
    );
    assert.ok(periods.includes(0) && periods.includes(7));
    assert.ok(!periods.includes(10) && !periods.includes(16));
    assert.equal(periods.at(-1), execution.steps.at(-1).step + 1);
    assert.equal(app.requests.length, 0);
  } finally {
    await app.close();
  }
});

test('matching wiring draws one initial-state diagram and assigns reordered branches by endpoint', async () => {
  const result = structuredClone(first);
  const initial = result.single_execution.unified.initial;
  initial.p_mw[0] = 0.314;
  initial.q_mvar[0] = -0.047;
  result.topology_edges[0].branch_kind = 'transformer';
  result.topology_edges[0].capacity_mva = 21;
  result.topology_nodes.reverse();
  result.topology_edges.reverse().forEach((edge) => {
    [edge.source, edge.target] = [edge.target, edge.source];
  });
  const app = await mountDashboard({ hydrate: true, result });
  try {
    const section = await app.showPlanNetwork();
    assert.equal(section.querySelectorAll('svg').length, 1);
    assert.equal(section.querySelectorAll('select').length, 0);
    assert.doesNotMatch(section.textContent, /网络接线与声明初态|第 0 周期\s*·|本次运行采用的初态/);
    assert.match(section.textContent, /本次记录未提供第 0 周期的潮流校核/);
    assert.match(section.querySelector('[data-bus="SC_WT1"]').textContent, /P 0\.314 MW · Q -0\.047 Mvar.*风电/s);
    const deviceSymbols = ['wind', 'pv', 'storage', 'svg'].map((kind) => {
      const glyph = section.querySelector(`[data-device-symbol="${kind}"]`);
      assert.ok(glyph?.firstElementChild, kind);
      return glyph.innerHTML;
    });
    assert.equal(new Set(deviceSymbols).size, 4);
    assert.ok(section.querySelector('[data-branch="SC_GRID_LINK"][data-parent="SC_PCC"][data-child="SC_MAIN"]'));
    await assertNetworkHighlight(section.querySelector('svg'));
    assert.equal(section.querySelector('[data-topology-value]'), null);
    await app.clickButton('支路参数与初始负载');
    const gridBranch = section.querySelector('[aria-label="支路参数"] tbody tr');
    assert.equal(gridBranch.cells[4].textContent, '20.000000');
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

test('selected case previews its own initial power flow before submission and ignores an older response', async () => {
  const alternate = 'e'.repeat(64);
  const original = first.metadata.dataset_sha256;
  const caseVersions = [caseVersion(original, ['SC']), caseVersion(alternate, ['SC'])];
  const pending = new Map();
  const app = await mountDashboard({
    caseVersions,
    selectedCase: original,
    caseDetails: {
      [original]: {
        regions: [{ region_id: 'SC', loads: [{ bus_id: 'SC_WT1' }] }],
      },
      [alternate]: {
        regions: [{ region_id: 'SC', loads: [{ bus_id: 'SC_PCC' }] }],
      },
    },
    initialPreview: (caseId, revision, body, signal) => new Promise((resolve) => {
      assert.equal(caseId, revision);
      assert.equal(JSON.parse(body).request.region, 'SC');
      pending.set(revision, { resolve, signal });
    }),
  });
  const u = first.single_execution.unified;
  const preview = (revision, p) => ({
    revision, region: 'SC', initialization: 'declared_safe_state',
    network: u.domain.network, devices: u.domain.devices, initial: u.initial,
    initial_network: {
      start: '2026-11-26T08:00:00+08:00',
      observation: u.steps[0].observed,
      branches: first.topology_edges,
      branch_sending_p_mw_bounds: u.domain.network.branches.map((_, i) => [
        { low: 1.2, high: 1.4 },
        { low: -0.8, high: -0.6 },
        { low: -0.1, high: 0.1 },
        { low: 0, high: 0 },
      ][Math.min(i, 3)]),
      certificate: {
        certified: true, reason: '', pcc_p_mw: { low: p, high: p },
        voltage_bounds: u.domain.network.buses.map(() => ({ low: 0.99, high: 1.01 })),
        branch_current_pu_bounds: [{ low: 0.044, high: 0.045 }],
        branch_mva_upper: [1],
      },
    },
  });
  const wait = () => act(async () => new Promise((resolve) => setTimeout(resolve, 220)));
  try {
    await wait();
    assert.ok(pending.has(original));
    await app.changeSelect('[aria-label="选择仿真算例"]', alternate);
    await wait();
    assert.equal(pending.get(original).signal.aborted, true);
    await act(async () => pending.get(alternate).resolve(preview(alternate, 2.5)));
    await act(async () => pending.get(original).resolve(preview(original, 9.9)));
    const section = await app.showPlanNetwork();
    assert.match(section.textContent, /第 0 周期.*算例初态预览/);
    assert.match(section.textContent, /PCC 受电 P \[2.500000, 2.500000\]/);
    assert.doesNotMatch(section.textContent, /9.900000/);
    assert.match(section.querySelector('[data-bus="SC_PCC"]').textContent, /V \[0.990, 1.010\]/);
    assert.ok(
      section.querySelector('[data-bus="SC_PCC"] [data-load-symbol] path'),
    );
    const pccLoad = [
      ...section.querySelectorAll('[aria-label="母线初始负荷与电压"] tbody tr'),
    ].find((row) => row.cells[0].textContent === 'SC_PCC');
    assert.equal(pccLoad.cells[1].textContent, '[0.000000, 0.000000]');
    assert.equal(
      section.querySelector('[data-bus="SC_WT1"] [data-load-symbol]'),
      null,
    );
    assert.equal(section.querySelector('select'), null);
    const tableButtons = [
      ...section.querySelectorAll('[aria-label="初态表格"] button'),
    ];
    const [busButton, deviceButton, branchButton] = tableButtons;
    assert.deepEqual(tableButtons.map((button) => button.textContent), [
      '母线初始负荷与电压',
      '设备权限与初态',
      '支路参数与初始负载',
    ]);
    const tableId = busButton.getAttribute('aria-controls');
    assert.ok(tableId);
    assert.ok(
      tableButtons.every((button) => button.getAttribute('aria-controls') === tableId),
    );
    const tablePanel = app.document.getElementById(tableId);
    const assertSelectedTable = (selected, label = selected.textContent) => {
      for (const button of tableButtons) {
        assert.equal(button.getAttribute('aria-pressed'), String(button === selected));
      }
      assert.equal(tablePanel.querySelectorAll('table').length, 1);
      assert.ok(tablePanel.querySelector(`[aria-label="${label}"] tbody tr`));
    };
    assertSelectedTable(busButton);
    await app.clickButton('支路参数与初始负载');
    assertSelectedTable(branchButton, '支路参数');
    assert.match(section.textContent, /PCC 受电 P \[2.500000, 2.500000\]/);
    const gridBranch = section.querySelector('[aria-label="支路参数"] tbody tr');
    assert.equal(gridBranch.cells[5].textContent, '[0.044000, 0.045000]');
    const [forward, reverse, ambiguous, zero] = section.querySelectorAll('[aria-label="支路参数"] tbody tr');
    assert.equal(forward.cells[7].textContent, '[1.200000, 1.400000]');
    assert.equal(forward.cells[8].textContent, 'SC_PCC → SC_MAIN');
    assert.equal(reverse.cells[7].textContent, '[-0.800000, -0.600000]');
    assert.equal(reverse.cells[8].textContent, 'SC_WIND_COLLECTOR → SC_MAIN');
    assert.equal(ambiguous.cells[8].textContent, '方向无法确认');
    assert.equal(zero.cells[8].textContent, '方向无法确认');
    assert.deepEqual([...section.querySelectorAll('[data-flow-branch]')].map((arrow) => [
      arrow.getAttribute('data-flow-branch'), arrow.getAttribute('data-flow-direction'),
    ]), [['SC_GRID_LINK', '1'], ['SC_WIND_LINK', '-1']]);
    await app.clickButton('设备权限与初态');
    assertSelectedTable(deviceButton);
    await app.clickButton('设备权限与初态');
    assertSelectedTable(deviceButton);
    await app.clickButton('母线初始负荷与电压');
    assertSelectedTable(busButton);
    assert.equal(app.requests.length, 0);
  } finally {
    await app.close();
  }
});

test('ambiguous reference branches never label the execution diagram', async () => {
  const result = structuredClone(first);
  const [edge, duplicate] = result.topology_edges;
  duplicate.source = edge.source;
  duplicate.target = edge.target;
  const app = await mountDashboard({ hydrate: true, result });
  try {
    const section = await app.showPlanNetwork();
    assert.match(section.textContent, /支路数量或标识无法一一对应/);
    assert.ok(section.querySelector('[data-branch="0"]'));
    assert.equal(section.querySelector('[data-branch="SC_GRID_LINK"]'), null);
    await app.changeSelect('[aria-label="网络接线与声明初态"] select', 'reference');
    assert.ok(section.querySelector('[data-branch="SC_GRID_LINK"]'));
    assert.ok(section.querySelector('[data-branch="SC_WIND_LINK"]'));
    assert.equal(section.querySelectorAll('svg').length, 1);
  } finally {
    await app.close();
  }
});

test('historical results without reference wiring still draw the recorded execution network', async () => {
  const result = structuredClone(first);
  result.topology_nodes = [];
  result.topology_edges = [];
  const execution = result.single_execution.unified;
  // A historical sampling record can contain voltage and PCC power, but no branch-current schema.
  execution.steps[0].simulation = {
    start_seconds: 0,
    device: { samples: [{ elapsed_seconds: 0, state: execution.initial }] },
    network: [
      { elapsed_seconds: 0, status: 'certified', pcc_p_mw: { low: 1.25, high: 1.25 },
        voltage_bounds_pu: [{ low: 0.98, high: 0.99 }], branch_mva_upper: [1] },
      { elapsed_seconds: 60, status: 'certified', pcc_p_mw: { low: 9, high: 9 } },
    ],
  };
  const app = await mountDashboard({ hydrate: true, result });
  try {
    const section = await app.showPlanNetwork();
    assert.match(section.textContent, /未记录参考计划接线/);
    assert.ok(section.querySelector('[data-bus="SC_PCC"]'));
    assert.equal(section.querySelectorAll('svg').length, 1);
    assert.match(section.textContent, /PCC 受电 P \[1.250000, 1.250000\]/);
    assert.doesNotMatch(section.textContent, /9.000000/);
    assert.equal(section.querySelector('select'), null);
    await app.clickButton('支路参数与初始负载');
    const gridBranch = section.querySelector('[aria-label="支路参数"] tbody tr');
    assert.equal(gridBranch.cells[5].textContent, '未记录');
    assert.equal(gridBranch.cells[7].textContent, '未记录');
    assert.equal(gridBranch.cells[8].textContent, '未记录');
    assert.equal(section.querySelector('[data-flow-branch]'), null);
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

test('historical results without an execution domain fall back to recorded reference wiring', async () => {
  const result = { ...structuredClone(first), single_execution: null };
  const app = await mountDashboard({ hydrate: true, result });
  try {
    const section = await app.showPlanNetwork();
    assert.match(section.textContent, /未记录执行接线与声明初态/);
    assert.equal(section.querySelector('select'), null);
    assert.ok(section.querySelector('[data-bus="SC_PCC"]'));
    assert.ok(section.querySelector('[data-branch="SC_GRID_LINK"]'));
    assert.equal(section.querySelector('[aria-label="单微网共同条件网络"]'), null);
  } finally {
    await app.close();
  }
});

test('historical results with neither wiring record show the gap', async () => {
  const result = { ...structuredClone(first), single_execution: null, topology_nodes: [], topology_edges: [] };
  const app = await mountDashboard({ hydrate: true, result });
  try {
    const section = await app.showPlanNetwork();
    assert.match(section.textContent, /缺少可绘制的母线接线记录/);
    assert.equal(section.querySelector('svg'), null);
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

test('recorded cycle network evidence is displayed with the matching completed minute', async () => {
  const result = structuredClone(first);
  const u = result.single_execution.unified;
  const row = u.steps[0];
  const box = (state) => ({
    p_mw: state.p_mw.map((n) => ({ low: n, high: n })),
    q_mvar: state.q_mvar.map((n) => ({ low: n, high: n })),
    energy_mwh: { low: state.energy_mwh, high: state.energy_mwh },
  });
  const cert = {
    certified: true,
    voltage_bounds: u.domain.network.buses.map(() => ({
      low: 0.98,
      high: 1.01,
    })),
    branch_mva_upper: u.domain.network.branches.map(() => 1.23),
    branch_current_pu_bounds: u.domain.network.branches.map(() => ({
      low: 0.01,
      high: 0.02,
    })),
    pcc_p_mw: row.pcc_p_mw,
    pcc_q_mvar: row.pcc_q_mvar,
    contraction_upper: 0.0123,
    high_voltage_uniqueness_upper: 0.0456,
  };
  row.cycle_evidence = {
    command: row.command,
    predicted_endpoint: row.after,
    transition: {
      initial: box(row.before),
      command: row.command,
      path: box(row.before),
      endpoint: box(row.after),
    },
    path_network: cert,
    endpoint_network: cert,
    expected_next: box(row.after),
    feedback_policy: true,
    energy_feedback: false,
  };
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('仿真过程');
    await app.changeInput('[aria-label="选择仿真分钟"]', 1);
    await app.clickButton('证据与结论');
    await app.clickButton('仿真过程');
    await app.clickButton('网络与约束证据');
    const text = app.document.querySelector(
      '[aria-label="单微网仿真过程与结果"]',
    ).textContent;
    assert.match(text, /后台过程网络认证通过/);
    assert.match(text, /0.012300/);
    assert.match(text, /1.230000/);
    assert.match(text, /设备状态盒/);
    assert.doesNotMatch(text, /当前周期未记录过程网络/);
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

for (const outcome of ['cancelled', 'failed', 'succeeded']) {
  test(`completed A remains identifiable while B runs and then ${outcome}`, async () => {
    const app = await mountDashboard();
    try {
      assert.equal(resultExport(app.document).disabled, true);
      const topology = () => app.document.querySelector('[aria-label="网络接线与声明初态"]');
      assert.match(topology().textContent, /正在计算所选算例的初态预览/);
      await app.click('.run-button');
      await app.showPlanNetwork();
      assert.equal(topology().querySelectorAll('[data-bus]').length, first.topology_nodes.length);
      assert.deepEqual((await app.exported()).body, first);
      await app.click('.run-button');
      assert.equal(resultExport(app.document).disabled, true);
      assert.equal(topology().querySelector('svg'), null);
      assert.equal(selectedHistoryId(app.document), idB);
      assert.ok(previousRunLink(app.document, idA));
      if (outcome === 'cancelled') await app.click('.cancel-button');
      else await app.finish(outcome);
      if (outcome === 'succeeded') {
        assert.deepEqual(await app.exported(), { filename: `oilfield-single_microgrid-${idB}.json`, body: second });
      } else {
        assert.equal(resultExport(app.document).disabled, true);
        assert.ok(previousRunLink(app.document, idA));
      }
      assert.equal(selectedHistoryId(app.document), idB);
      assert.equal(
        Boolean(app.document.querySelector('[role="alert"]')),
        outcome === 'failed',
      );
    } finally {
      await app.close();
    }
  });
}

test('single-grid configuration requires selecting a case and uses its frozen horizon', async () => {
  const entry = caseVersion(first.metadata.dataset_sha256, ['SC']);
  const app = await mountDashboard({ caseVersions: [entry] });
  try {
    const selector = '[aria-label="选择仿真算例"]';
    assert.equal(app.document.querySelector(selector).value, '');
    const run = app.document.querySelector('.run-button');
    assert.equal(run.disabled, true);
    await act(async () => run.click());
    assert.equal(app.requests.length, 0);
    await app.changeSelect(selector, entry.revision);
    const config = app.document.querySelector('.config-body');
    assert.match(config.textContent, /SC · 96 个 15 分钟时段/);
    assert.doesNotMatch(config.textContent, /验证问题|待验证的技术要求|预期结果与判据/);
    assert.doesNotMatch(config.textContent, /对照设置|声明的对照因素|允许变化的因素/);
    assert.equal(config.querySelector('#research-求解器单次预算'), null);
    assert.match(config.textContent, /本次采用的模型配置/);
    assert.equal(config.querySelector('details'), null);
    assert.equal(config.querySelector('#steps-select'), null);
    await app.click('.run-button');
    const [submission] = app.requests;
    assert.equal(submission.case_id, entry.revision);
    assert.equal(submission.request.steps, 96);
  } finally {
    await app.close();
  }
});

test('single-grid results preserve an archived renewable event without offering injection', async () => {
  const result = structuredClone(first);
  result.request.events = [{ event_id: 'old', event_type: 'wind_surge', target: 'SC',
    time_axis: 'clock_minute', start: 0, end: 180, magnitude: 1.35, label: '历史风电增发' }];
  const app = await mountDashboard({ hydrate: true, result });
  try {
    assert.equal(app.document.querySelector(eventArea), null);
    assert.deepEqual((await app.exported()).body, result);
    assert.equal(app.requests.length, 0);
  } finally {
    await app.close();
  }
});

test('historical URL hydration commits result and its identity together', async () => {
  const app = await mountDashboard({ hydrate: true });
  try {
    assert.deepEqual(await app.exported(), {
      filename: `oilfield-single_microgrid-${idA}.json`,
      body: first,
    });
    await app.click('.run-button');
    await app.finish('failed');
    assert.equal(resultExport(app.document).disabled, true);
    assert.ok(previousRunLink(app.document, idA));
  } finally {
    await app.close();
  }
});

// Synthetic UI/transport fixture: these values exercise scope and request identity,
// not numerical validation. No solver output is inferred from this projection.
function clusterFixture() {
  const result = structuredClone(first);
  result.metadata.scenario_type = 'cluster_coordination';
  result.metadata.region = 'SC,YA_B,YA_C';
  result.request.scenario_type = 'cluster_coordination';
  result.request.region = 'YA_C';
  result.request.events = [
    {
      event_id: 'baseline-load-event',
      event_type: 'load_surge',
      target: 'SC',
      time_axis: 'clock_minute',
      start: 0,
      end: 180,
      magnitude: 1.1,
      label: 'Synthetic existing event',
    },
  ];
  result.cluster_timeseries = [0, 3].map((time_hour) => ({
    time_hour,
    aggregate_load_mw: 15,
    aggregate_renewable_mw: 6,
    aggregate_import_mw: 9,
    aggregate_q_mvar: 1,
    import_limit_mw: 26,
    regional_import_mw: { SC: 3, YA_B: 3, YA_C: 3 },
  }));
  return result;
}

function coordinationFixture() {
  const result = clusterFixture();
  result.validation_items.push({
    code: 'ADMM_CONVERGENCE',
    label: '协调收敛',
    passed: true,
    explanation: '',
  });
  result.cluster_timeseries[1].regional_import_mw = { SC: 4, YA_B: 5, YA_C: 6 };
  result.cluster_timeseries[1].aggregate_import_mw = 15;
  result.admm_history = [1, 2, 3].map((iteration) => ({
    iteration,
    primal_residual: 1 / iteration,
    dual_residual: 0.5 / iteration,
    primal_tolerance: 0.1,
    dual_tolerance: 0.1,
    convergence_streak: iteration,
    fresh_region_count: 3,
    fallback_regions: [],
    coordination: {
      version: 'coordination-trace-v1',
      communication_tick: iteration,
      coordination_epoch: iteration - 1,
      global_updated: true,
      time_hours: [0, 3],
      regions: ['SC', 'YA_B', 'YA_C'].map((region) => ({
        region,
        response_epoch: iteration - 1,
        response_sent_tick: iteration,
        fresh: true,
        outage: false,
        fallback: false,
        proposal_p_mw: [iteration + 0.25, iteration + 10.25],
        proposal_q_mvar: [0.5, 0.6],
        reference_p_mw: [iteration, iteration + 10],
        reference_q_mvar: [0.4, 0.5],
      })),
    },
  }));
  return result;
}

const clusterPanel = '[aria-label="跨区域微电网集群"]';

test('cluster replays energy targets by member and device from the run verdict', async () => {
  const result = clusterFixture();
  const pair = { low: 0, high: 5 };
  const domain = {
    regions: ['SC', 'YA_B'].map((region) => {
      const bus = region + '_PCC';
      const resources = ['PCS_A', 'PCS_B'].map((resource_id) => ({
        resource_id, bus, kind: 'storage', p: pair, q: pair, s_mva: 5,
      }));
      return {
        region,
        network: { buses: [bus], branches: [], slack: 0 },
        forecasts: [],
        devices: region === 'SC'
          ? { resources, energy_mwh: pair }
          : { resources, storages: resources.map(({ resource_id }) => ({ resource_id, energy_mwh: pair })) },
        initial: region === 'SC'
          ? { p_mw: [0, 0], q_mvar: [0, 0], energy_mwh: 4 }
          : { p_mw: [0, 0], q_mvar: [0, 0], storage_energy_mwh: { PCS_A: 1.9, PCS_B: 3.2 } },
      };
    }),
  };
  let before = domain.regions.map(({ initial }) => initial);
  const steps = [2.1, 2.2].map((energy, minute) => {
    const after = [before[0], { ...before[1], storage_energy_mwh: { PCS_A: energy, PCS_B: 3.3 } }];
    const step = {
      minute, source: 'economic', before, after, commands: before, observed: [],
      path: { networks: domain.regions.map(() => ({ certified: true, voltage_bounds: [{ low: 1, high: 1 }] })) },
    };
    before = after;
    return step;
  });
  result.cluster_execution = {
    status: 'passed', storage_enabled: true,
    policy: { update_minutes: 15, horizon_minutes: 90 },
    stages: [], safety: { domain, steps },
  };
  result.storage_energy_event_results = [
    ['first', 'YA_B', 'PCS_A', 1, 2.1, 2.1, 'met'],
    ['second', 'YA_B', 'PCS_A', 2, 2.5, 2.2, 'missed'],
    ['later', 'YA_B', 'PCS_A', 3, 2.5, null, 'pending'],
    ['alternate', 'YA_B', 'PCS_B', 2, 3.3, 3.3, 'met'],
    ['archive', 'SC', 'PCS_A', 1, 2.0, 2.0, 'met'],
  ].map(([event_id, region, device_id, deadline_minute, target_mwh, actual_mwh, status]) => ({
    event_id, region, device_id, device_name: device_id,
    deadline_minute, target_mwh, actual_mwh, status, tolerance_mwh: 0.03,
  }));
  for (const row of result.storage_energy_event_results) {
    result.validation_items.push({
      code: 'STORAGE_ENERGY_EVENT:' + row.event_id,
      label: row.device_name + '储能电量目标',
      scope: row.region,
      validation_basis: 'minute',
      actual: row.actual_mwh,
      passed: row.status === 'met',
      assessment_status: { met: 'passed', missed: 'violated', pending: 'unknown' }[row.status],
    });
  }

  const app = await mountDashboard({ view: 'cluster_coordination', hydrate: true, result });
  const member = '[aria-label="查看集群执行成员"]';
  const device = '[aria-label="选择成员储能设备"]';
  const time = '[aria-label="选择仿真分钟"]';
  const storageResponse = () => app.document.getElementById('cluster-storage-response');
  const energyFigure = () => storageResponse().querySelector('figure');
  const verdict = (id, region = 'YA_B') =>
    app.document.getElementById(`cluster-check-STORAGE_ENERGY_EVENT:${id}-${region}`);
  try {
    await app.clickButton('专项任务');
    assert.equal(app.document.querySelector('[aria-label="储能电量事件结果"]'), null);
    await app.clickButton('仿真过程');
    assert.equal(app.document.querySelector(member).value, 'SC');
    assert.equal(app.document.querySelector(device), null);
    assert.match(energyFigure().textContent, /SC/);
    assert.doesNotMatch(energyFigure().textContent, /电量目标/);

    await app.clickButton('证据与结论');
    assert.match(verdict('first').textContent, /达标.*2.1 ± 0.03 MWh/);
    assert.match(verdict('second').textContent, /未达标.*2.2 MWh/);
    assert.match(verdict('later').textContent, /未记录到期电量/);
    assert.equal(verdict('later').querySelector('button'), null);
    assert.equal(verdict('archive', 'SC').querySelector('button'), null);
    await app.clickButton('查看YA_B · PCS_A · 第 1 分钟末');
    assert.equal(storageResponse().closest('[hidden]'), null);
    assert.equal(app.document.querySelector(member).value, 'YA_B');
    assert.equal(app.document.querySelector(device).value, 'PCS_A');
    assert.equal(app.document.querySelector(time).value, '1');
    assert.match(energyFigure().textContent, /电量目标 1.*电量目标 2/);
    assert.doesNotMatch(energyFigure().textContent, /电量目标 3/);
    assert.match(storageResponse().textContent, /目标时刻尚无执行节点 · 第 3 分钟末/);
    await app.changeSelect(device, 'PCS_B');
    assert.doesNotMatch(energyFigure().textContent, /电量目标 1/);
    assert.match(energyFigure().textContent, /电量目标 2/);
    assert.equal(app.document.querySelector(time).value, '1');
    await app.clickButton('证据与结论');
    await app.clickButton('查看YA_B · PCS_A · 第 2 分钟末');
    assert.equal(app.document.querySelector(device).value, 'PCS_A');
    assert.equal(app.document.querySelector(time).value, '2');
    await app.changeSelect(member, 'SC');
    assert.equal(app.document.querySelector(device), null);
    assert.doesNotMatch(energyFigure().textContent, /电量目标/);
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

test('cluster archived inputs keep their checksum and download in the merged conditions panel', async () => {
  const snapshot = '{"assumptions":{"pf_min":0.95}}';
  const checksum = createHash('sha256').update(snapshot).digest('hex');
  const result = clusterFixture();
  result.patent2_evidence = {
    code_sha256: 'c'.repeat(64),
    inputs: {
      scenario: 'normal',
      input_sha256: checksum,
      input_snapshot_json: snapshot,
      price_cny_per_mwh: [],
      cluster_limit_mw: 26,
      regions: [],
    },
  };
  const app = await mountDashboard({ view: 'cluster_coordination', hydrate: true, result });
  try {
    await app.clickButton('共同条件');
    const values = provenanceValues(app.document);
    assert.equal(values['输入校验摘要'], checksum);
    assert.equal(values['算法源码摘要'], result.patent2_evidence.code_sha256);
    const inputs = sectionValues(app.document, '外部输入');
    assert.equal(inputs['输入起点'], '00:00');
    assert.equal(inputs['参考计划时域'], '4 个时段 · 每时段 15 min');
    assert.equal(inputs['集群联合受电上限'], '26 MW');
    assert.equal(inputs['区域规划功率因数下限'], '0.95');
    for (const label of [
      '输入起点',
      '参考计划时域',
      '集群联合受电上限',
      '区域规划功率因数',
      '区域规划功率因数下限',
    ]) {
      assert.equal(values[label], undefined);
    }
    await app.click('[aria-label="仿真设置"] button');
    assert.deepEqual(await app.downloadedText(), {
      filename: 'cluster-normal-inputs-' + checksum + '.json',
      text: snapshot,
    });
  } finally {
    await app.close();
  }
});

for (const legacy of [false, true]) {
  test(`cluster shows ${legacy ? 'legacy reserve observations' : 'minute reserve delivery'} in plan and execution`, async () => {
    const result = clusterFixture();
    const { domain, initial } = first.single_execution.unified;
    const policy = { update_minutes: 15, horizon_minutes: 90 };
    const observations = [1, 2].map((minute) => ({
      minute,
      region: 'SC',
      energy_mwh: 2 + minute / 10,
      required_mw: 0.5,
      available_up_mw: 0.6,
      available_down_mw: minute === 2 ? 0.2 : 0.6,
      deficient: minute === 2,
    }));
    result.cluster_execution = {
      status: 'passed', storage_enabled: true, policy, stages: [],
      minute_reserves: observations,
      safety: legacy ? undefined : {
        domain: {
          regions: [{
            region: 'SC', network: domain.network, devices: domain.devices,
            forecasts: [], initial, required_reserve_mw: 0.5,
          }],
        },
        steps: [0, 1].map((minute) => ({
          minute,
          source: 'economic',
          before: [{ ...initial, energy_mwh: 2 + minute / 10 }],
          after: [{ ...initial, energy_mwh: 2 + (minute + 1) / 10 }],
          commands: [initial],
          path: { networks: [{}] },
          actual_reserve_delivery: [{
            requested_pcc_up_mw: 0.1 * (minute + 1),
            delivered_up_mw: { low: 0.08, high: 0.12 },
            certified: minute === 0,
          }],
        })),
      },
    };
    const app = await mountDashboard({
      view: 'cluster_coordination', hydrate: true, result,
      recordedInputs: { [idA]: recordedRun('cluster_coordination', result) },
    });
    const panel = () => [...app.document.querySelectorAll('h2')].find(
      (heading) => heading.textContent === '分钟执行与备用交付',
    )?.parentElement;
    const player = '[aria-label="选择仿真分钟"]';
    const delivery = '[aria-label="所选区间的实际备用调用与交付"]';
    const locate = '定位最早备用不足或交付未知 · SC · 2 分钟';
    try {
      await app.clickButton('专项任务');
      assert.ok(panel()?.closest('[hidden]'));
      await app.clickButton('仿真过程');
      assert.equal(panel()?.closest('[hidden]'), null);
      assert.equal(app.document.getElementById('cluster-device-response').nextElementSibling, panel());
      if (legacy) {
        assert.equal(panel().querySelector('select').value, '1');
        await app.clickButton(locate);
        assert.equal(panel().querySelector('select').value, '2');
        assert.match(panel().textContent, /电量 2.2 MWh/);
      } else {
        assert.match(panel().textContent, /第 0 分钟为执行前初态/);
        await app.changeInput(player, 1);
        assert.match(panel().querySelector(delivery).textContent, /请求 0.1.*已获证/);
        await app.clickButton(locate);
        assert.equal(app.document.querySelector(player).value, '2');
        assert.match(panel().querySelector(delivery).textContent, /请求 0.2.*未获证/);
        await app.changeInput(player, 3);
        assert.match(panel().textContent, /第 3 分钟尚无执行记录/);
        assert.equal(panel().querySelector(delivery), null);
      }
      assert.equal(app.document.querySelector('nav[aria-label="仿真过程视图"]'), null);
      assert.equal(panel().closest('[hidden]'), null);
    } finally {
      await app.close();
    }
  });
}

test('an idle cluster presents the shared four chapters and independently disabled playback controls', async () => {
  const app = await mountDashboard({ view: 'cluster_coordination' });
  try {
    const panel = app.document.querySelector('[aria-label="集群仿真过程与结果"]');
    const history = app.document.querySelector('#run-history');
    const tabs = panel.querySelector('[aria-label="集群结果视图"]');
    assert.equal(tabs.querySelector('[aria-current="step"]').textContent, '共同条件');
    assert.equal(history.closest('[hidden], details'), null);
    assert.ok(history.compareDocumentPosition(tabs) & app.document.defaultView.Node.DOCUMENT_POSITION_FOLLOWING);
    assert.deepEqual([...tabs.querySelectorAll('button')].map((node) => node.textContent), [
      '共同条件', '仿真过程', '专项任务', '证据与结论',
    ]);
    for (const [tab, heading] of [
      ['共同条件', '仿真设置'],
      ['仿真过程', '成员 PCC 对照'],
      ['专项任务', '双向备用'],
      ['证据与结论', '执行校核'],
    ]) {
      await app.clickButton(tab);
      const headings = [...panel.querySelectorAll('h2, h3')]
        .filter((node) => !node.closest('[hidden]'))
        .map((node) => node.textContent);
      assert.ok(headings.includes(heading), tab);
      assert.equal(headings.includes('外部输入'), tab === '共同条件');
    }
    assert.match(panel.querySelector('[aria-label="求解质量与计算预算"]').textContent, /尚未运行/);
    await app.clickButton('仿真过程');
    const player = panel.querySelector('[aria-label="仿真时间回放"]');
    assert.equal(player.closest('[hidden]'), null);
    assert.match(player.textContent, /暂无可回放分钟/);
    assert.ok([...player.querySelectorAll('input, select, button')].every((node) => node.disabled));
    assert.equal(panel.querySelector('[aria-label="参考计划"]').closest('[hidden]'), null);
    const planning = panel.querySelector('#cluster-planning');
    assert.equal(planning.querySelector('h2').textContent, '滚动规划与执行决策');
    assert.match(planning.textContent, /尚未运行/);
    assert.equal(planning.querySelector('details'), null);
    assert.equal(panel.querySelector('[aria-label="集群计划回放"]'), null);
    assert.equal(panel.querySelector('nav[aria-label="仿真过程视图"]'), null);
    const iterations = panel.querySelector('[aria-label="协调过程回放"]');
    assert.equal(iterations.closest('[hidden]'), null);
    assert.ok([...iterations.querySelectorAll('button, select, input')].every((node) => node.disabled));
    assert.equal(panel.querySelector('[aria-label="集群计划回放"]'), null);
    assert.ok(panel.querySelector('[aria-label="观察计划时刻"]').disabled);
    assert.equal(app.requests.length, 0);
  } finally {
    await app.close();
  }
});

test('cluster findings link to the recorded member and window, while aggregate checks open their own evidence', async () => {
  const result = coordinationFixture();
  result.validation_items = [
    { code: 'NO_DATA', assessment_status: 'unknown', passed: false, scope: 'SC', label: '证据不足', explanation: '' },
    { code: 'NO_STAGE', assessment_status: 'not_computed', passed: false, scope: 'cluster', label: '未计算阶段', explanation: '' },
    { code: 'AGGREGATE', passed: false, scope: 'cluster', label: '汇总约束', explanation: '旧档案只有汇总' },
    { code: 'INTRADAY_AC_NETWORK', assessment_status: 'violated', passed: false, scope: 'YA_B', validation_basis: 'intraday', label: '网络约束', explanation: '' },
  ];
  const check = { code: 'AC_NETWORK', label: '电压约束', status: 'violated', reason: '测试窗口未通过' };
  const makeWindow = (start, member) => ({
    start_minute: start, end_minute: start + 5, horizon_end_minute: start + 15,
    status: 'violated', regional_checks: { [member]: [check] },
  });
  result.cluster_execution = { status: 'violated', policy: {}, stages: [],
    rolling_updates: [makeWindow(0, 'SC'), makeWindow(5, 'YA_B')] };
  result.executive_summary.overall_passed = false;
  const app = await mountDashboard({ view: 'cluster_coordination', hydrate: true, result });
  try {
    const scopeNotice = () => [...app.document.querySelectorAll('p')].find(
      (node) => node.textContent.startsWith('校核范围：协调计划'),
    );
    await app.clickButton('仿真过程');
    assert.ok(!scopeNotice() || scopeNotice().closest('[hidden]'));
    await app.clickButton('证据与结论');
    assert.equal(scopeNotice().textContent, '校核范围：协调计划、日内与分钟级执行');
    assert.equal(scopeNotice().closest('[hidden]'), null);
    await app.clickButton('查看YA_B · 未通过窗口 5—10 min');
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.equal(app.document.activeElement.id, 'cluster-window-5');
    assert.match(app.document.activeElement.textContent, /YA_B · 电压约束/);
    // A separate window witness is still accessible when no playback cycles were archived.
    assert.ok(!app.document.querySelector('[aria-label="选择仿真分钟"]').disabled);
    assert.match(app.document.querySelector('#cluster-device-response').textContent, /所选分钟尚无执行记录/);
    await app.clickButton('证据与结论');
    await app.clickButton('仅看未通过');
    const entries = [...app.document.querySelectorAll('[aria-label="校核判据"] li')];
    assert.equal(entries.length, 2);
    assert.match(entries[0].textContent, /旧档案只有汇总/);
    assert.equal(entries[0].querySelector('button'), null);
    assert.equal(app.requests.length, 0);
  } finally { await app.close(); }
});

test('joint cluster uses one rolling window control on the simulation process page', async () => {
  const result = clusterFixture();
  result.admm_history = [];
  result.cluster_execution = {
    algorithm_version: 'fleet-joint-interval-v1',
    status: 'unknown',
    storage_enabled: true,
    policy: { update_minutes: 15, horizon_minutes: 30 },
    stages: [],
    rolling_updates: [0, 15].map((start_minute) => ({
      start_minute,
      end_minute: start_minute + 15,
      horizon_end_minute: 30,
      status: 'passed',
      adopted: true,
      reason: '',
    })),
  };
  const app = await mountDashboard({ view: 'cluster_coordination', hydrate: true, result });
  try {
    await app.clickButton('仿真过程');
    const rolling = app.document.querySelector('#cluster-planning');
    assert.equal(rolling.closest('[hidden]'), null);
    assert.equal(rolling.querySelector('h2').textContent, '滚动规划与执行决策');
    assert.doesNotMatch(rolling.textContent, /ADMM/);
    assert.equal(app.document.querySelector('[aria-label="ADMM 协调证据"]'), null);
    assert.equal(app.document.querySelector('#cluster-joint-planning'), null);
    const picker = '[aria-label="选择滚动规划窗口"]';
    assert.equal(app.document.querySelectorAll(picker).length, 1);
    await app.changeInput(picker, 2);
    await app.commitInput(picker);
    assert.equal(app.document.querySelector(picker).value, '2');
    assert.equal(app.document.querySelector('[aria-label="选择仿真分钟"]').value, '16');
    assert.equal(app.requests.length, 0);
  } finally {
    await app.close();
  }
});

test('cluster tracking opens the recorded failed transition and distinguishes its start from the violation time', async () => {
  const result = coordinationFixture();
  result.executive_summary.overall_passed = false;
  result.validation_items = [{ code: 'MINUTE_ECONOMIC_TRACKING', label: '原经济目标跟踪', scope: 'YA_C', validation_basis: 'minute', passed: false, assessment_status: 'violated', explanation: '' }];
  const transition = { start_minute: 2, observed_until_minute: 12, allowed_response_minutes: 5, response_status: 'passed', steady_status: 'violated', reason: '期限后稳定偏差超限' };
  result.cluster_execution = { status: 'violated', policy: {}, stages: [{ stage: 'minute', status: 'violated', regions: [{
    region: 'YA_C', dynamic_tracking: { q: { status: 'violated', unit: 'Mvar', transitions: [transition] } },
  }] }] };
  const app = await mountDashboard({ view: 'cluster_coordination', hydrate: true, result });
  try {
    await app.clickButton('证据与结论');
    await app.clickButton('查看YA_C · Q 跟踪时段 2—12 min');
    await new Promise(resolve => setTimeout(resolve, 10));
    const row = app.document.activeElement;
    assert.equal(row.id, 'cluster-tracking-YA_C-q-2');
    assert.match(row.textContent, /期限后稳定偏差超限/);
    assert.equal(row.closest('details'), null);
    assert.equal(app.requests.length, 0);
  } finally { await app.close(); }
});

test('one cluster run presents automatic execution stages and retains unknown evidence', async () => {
  const result = coordinationFixture();
  result.executive_summary.overall_passed = false;
  result.cluster_execution = {
    version: 'cluster-execution-v1',
    status: 'unknown',
    storage_enabled: true,
    policy: { source: '软件仿真容差：0.05 MW/Mvar' },
    input_basis: '同版本模拟输入',
    stages: [
      { stage: 'day_ahead', status: 'passed' },
      { stage: 'intraday', status: 'unknown' },
      { stage: 'minute', status: 'not_computed' },
    ],
  };
  result.validation_items.push(
    {
      code: 'INTRADAY',
      label: '日内执行',
      passed: false,
      assessment_status: 'unknown',
      explanation: '区域求解超时',
    },
    {
      code: 'MINUTE',
      label: '分钟执行',
      passed: false,
      assessment_status: 'not_computed',
      explanation: '缺少日内计划',
    },
  );
  const app = await mountDashboard({ view: 'cluster_coordination', result });
  try {
    await app.click('.run-button');
    assert.equal(app.requests.length, 1);
    await app.clickButton('仿真过程');
    const panel = app.document.querySelector('[aria-label="自动执行校核"]');
    assert.ok(panel);
    assert.deepEqual(
      [...panel.querySelectorAll('li b')].map((e) => e.textContent),
      ['通过', '无法确认', '未执行'],
    );
    assert.equal(panel.querySelectorAll('button').length, 0);
    assert.match(
      app.document.querySelector('[aria-label="运行结论"]').textContent,
      /无法确认/,
    );
    assert.match(
      app.document.querySelector('[aria-label="运行结论"]').textContent,
      /未执行/,
    );
    assert.deepEqual(
      (await app.exported()).body.cluster_execution,
      result.cluster_execution,
    );
  } finally {
    await app.close();
  }
});

test('completed cluster shows both playback axes on one page and preserves their positions', async () => {
  const app = await mountDashboard({
    view: 'cluster_coordination',
    result: coordinationFixture(),
  });
  try {
    assert.match(app.document.querySelector(clusterPanel).textContent, /运行后显示/);
    await app.click('.run-button');
    await app.clickButton('仿真过程');

    const evidence = app.document.querySelector('[aria-label="ADMM 协调证据"]');
    const iterationTime = () => evidence.querySelector('.current-time').textContent;
    const minuteTime = () => app.document.querySelector('[aria-label="当前仿真时间"]').textContent;
    const details = evidence.querySelector('[aria-label="协调详情"]');
    const diagramSelector = '[aria-label="集群成员与 PCC 总览"]';
    const coordination = evidence.querySelector(diagramSelector);
    const plan = app.document.querySelector(clusterPanel);
    const planDiagram = plan.querySelector(diagramSelector);
    const region = (panel) => panel.querySelector('[data-region="SC"]').textContent;

    assert.equal(app.document.querySelector('nav[aria-label="仿真过程视图"]'), null);
    assert.equal(evidence.closest('[hidden]'), null);
    assert.equal(plan.closest('[hidden]'), null);
    assert.match(minuteTime(), /00:00/);
    assert.match(iterationTime(), /第 3 轮/);
    assert.ok(coordination.querySelector('[class="aggregate"]'));
    assert.equal(coordination.querySelectorAll('.trunk').length, 0);
    assert.equal(coordination.querySelectorAll('[data-region]').length, 3);
    assert.match(region(coordination), /协调器参考 P3\.00 MW/);
    assert.doesNotMatch(region(coordination), /申报 − 参考/);
    assert.match(region(details), /3\.25 MW/);
    assert.match(region(details), /3\.00 MW/);
    assert.match(region(details), /0\.25 MW/);
    assert.match(region(planDiagram), /PCC 计划3\.00 MW/);

    await app.changeSelect('[aria-label="观察计划时刻"]', '3');
    assert.match(region(details), /13\.00 MW/);
    assert.match(region(coordination), /13\.00 MW/);
    assert.match(iterationTime(), /第 3 轮/);
    await app.clickButton('回放协调过程');
    await app.click('[aria-label="协调过程回放"] [aria-label="暂停回放"]');
    assert.match(iterationTime(), /第 1 轮/);
    assert.match(region(details), /11\.00 MW/);
    await app.click('[aria-label="下一轮记录"]');
    assert.match(region(details), /12\.00 MW/);
    assert.match(region(coordination), /12\.00 MW/);
    assert.match(evidence.textContent, /计划时刻 03:00/);
    assert.match(minuteTime(), /00:00/);

    await app.changeInput('[aria-label="选择仿真分钟"]', 180);
    assert.match(region(planDiagram), /PCC 计划4\.00 MW/);
    assert.match(planDiagram.querySelector('[class="aggregate"]').textContent, /15\.00 MW/);
    assert.match(plan.textContent, /15\.00 MW \/ 26\.00 MW/);
    assert.match(minuteTime(), /03:00/);
    assert.match(iterationTime(), /第 2 轮/);
    assert.match(region(details), /12\.00 MW/);
    await app.clickButton('证据与结论');
    await app.clickButton('仿真过程');
    assert.match(minuteTime(), /03:00/);
    assert.match(iterationTime(), /第 2 轮/);
    assert.equal(app.requests.length, 1);
    assert.deepEqual((await app.exported()).body, coordinationFixture());
  } finally {
    await app.close();
  }
});

test('historical history explicitly lacks per-round power but retains final PCC plans', async () => {
  const result = coordinationFixture();
  result.metadata.region = 'HISTORY_A,HISTORY_B';
  for (const point of result.cluster_timeseries)
    point.regional_import_mw = { HISTORY_A: 3, HISTORY_B: 6 };
  for (const record of result.admm_history) delete record.coordination;
  const app = await mountDashboard({
    hydrate: true,
    view: 'cluster_coordination',
    result,
  });
  try {
    await app.clickButton('仿真过程');
    const evidence = app.document.querySelector('[aria-label="ADMM 协调证据"]');
    assert.equal(evidence.closest('[hidden]'), null);
    assert.match(evidence.textContent, /本次结果未记录逐轮功率/);
    assert.match(evidence.textContent, /HISTORY_A/);
    assert.equal(evidence.querySelector('[data-region="SC"]'), null);
    assert.match(evidence.querySelector('.current-time').textContent, /第 3 轮/);
    const plan = app.document.querySelector(clusterPanel);
    assert.equal(plan.closest('[hidden]'), null);
    assert.match(plan.textContent, /PCC 计划3\.00 MW/);
    assert.doesNotMatch(plan.textContent, /本次结果未记录逐轮功率/);
  } finally {
    await app.close();
  }
});

test('a four-member cluster switches regional topology without changing the completed result', async () => {
  const result = clusterFixture();
  const regions = ['CASE_D', 'CASE_E', 'CASE_F', 'CASE_G'];
  result.metadata.region = regions.join(',');
  result.metadata.dt_hours = 0.25;
  result.topology_nodes = regions.flatMap((region) => [
    { region, id: 'LOCAL_PCC', label: 'PCC', kind: 'pcc' },
    { region, id: 'LOCAL_LOAD', label: '负荷', kind: 'main' },
    { region, id: `${region}_PV`, label: '光伏', kind: 'pv' },
  ]);
  result.topology_edges = regions.flatMap((region) => [
    { region, id: 'feeder', source: 'LOCAL_PCC', target: 'LOCAL_LOAD' },
    { region, id: 'pv-line', source: 'LOCAL_LOAD', target: `${region}_PV` },
  ]);
  for (const point of result.cluster_timeseries)
    point.regional_import_mw = { CASE_D: 1, CASE_E: 2, CASE_F: 3, CASE_G: 3 };
  const nextCase = {
    revision: 'c'.repeat(64),
    title: '待运行算例',
    regions: ['OTHER_A', 'OTHER_B'],
    start: '2026-11-24T00:00:00+08:00',
    intervals: 4,
    interval_minutes: 15,
  };
  const app = await mountDashboard({
    hydrate: true,
    view: 'cluster_coordination',
    result,
    caseVersions: [nextCase],
  });
  try {
    const overview = app.document.querySelector('[aria-label="集群成员与 PCC 总览"]');
    assert.deepEqual(
      [...overview.querySelectorAll('[data-region]')].map((card) => card.dataset.region),
      regions,
    );
    await app.click('[aria-label="查看 CASE_G 接线"]');
    let network = overview.querySelector('[aria-label="成员微网接线"]');
    assert.equal(network.querySelectorAll('[data-bus]').length, 3);
    assert.equal(network.querySelectorAll('[data-branch]').length, 2);
    assert.match(network.textContent, /查看网络元件/);
    assert.ok(network.querySelector('[data-bus="CASE_G_PV"]'));
    assert.equal(network.querySelector('[data-bus="CASE_D_PV"]'), null);
    await app.click('[aria-label="查看 CASE_E 接线"]');
    network = overview.querySelector('[aria-label="成员微网接线"]');
    assert.ok(network.querySelector('[data-branch="pv-line"][data-child="CASE_E_PV"]'));
    assert.equal(network.querySelector('[data-bus="CASE_G_PV"]'), null);
    await app.changeSelect('[aria-label="选择仿真算例"]', nextCase.revision);
    assert.ok(network.querySelector('[data-bus="CASE_E_PV"]'));
    assert.doesNotMatch(overview.textContent, /OTHER_A/);
    assert.equal(app.requests.length, 0);
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

test('a legacy cluster without aggregate plans keeps member identities and leaves totals empty', async () => {
  const result = clusterFixture();
  result.metadata.region = 'HISTORY_A,HISTORY_B';
  result.cluster_timeseries = [];
  const app = await mountDashboard({ hydrate: true, view: 'cluster_coordination', result });
  try {
    await app.clickButton('仿真过程');
    const summary = app.document.querySelector('[aria-label="集群成员与 PCC 总览"]');
    assert.deepEqual(
      [...summary.querySelectorAll('[data-region]')].map((node) => node.dataset.region),
      ['HISTORY_A', 'HISTORY_B'],
    );
    assert.match(summary.textContent, /集群 PCC 计划受电数据缺失/);
    const load = [...app.document.querySelectorAll('[aria-label="参考计划"] dt')].find(
      (term) => term.textContent === '集群总负荷',
    );
    assert.match(load.nextElementSibling.textContent, /—/);
  } finally {
    await app.close();
  }
});

test('nonconverged results retain last references and never claim a converged plan', async () => {
  const result = coordinationFixture();
  result.validation_items.find(
    (item) => item.code === 'ADMM_CONVERGENCE',
  ).passed = false;
  const app = await mountDashboard({
    hydrate: true,
    view: 'cluster_coordination',
    result,
  });
  try {
    assert.match(
      app.document.querySelector(clusterPanel).textContent,
      /未收敛 · 最后一轮参考/,
    );
    await app.clickButton('仿真过程');
    assert.match(
      app.document.querySelector(clusterPanel).textContent,
      /未收敛 · 最后一轮参考/,
    );
    assert.match(
      app.document.querySelector(clusterPanel).textContent,
      /PCC 计划3\.00 MW/,
    );
    await app.clickButton('证据与结论');
    await app.clickButton('查看协调终止记录 · 第 3 轮');
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.equal(app.document.activeElement.id, 'cluster-iteration-3');
    assert.ok(app.document.activeElement.closest('details')?.open);
    assert.match(app.document.querySelector('.current-time').textContent, /第 3 轮/);
  } finally {
    await app.close();
  }
});

const eventArea = '[aria-label="新能源事件注入"]';

for (const qualityView of ['cluster_coordination', 'single_microgrid']) {
  test(`${qualityView} quality evidence keeps exhaustion distinct and preserves exports`, async () => {
    const result =
      qualityView === 'single_microgrid'
        ? structuredClone(first)
        : coordinationFixture();
    result.computation_quality = {
      policy: {
        version: 'quality-first-v1',
        relative_gap: 0.0001,
        solve_seconds: [180, 600, 1800],
        admm_iterations: [360, 720, 1000],
      },
      reference_optimizations: {
        optimized: [
          {
            status: 'budget_exhausted',
            target_relative_gap: 0.0001,
            selected_attempt: 1,
            attempts: [
              {
                budget_seconds: 1800,
                solver_status: 'timelimit',
                feasible: true,
                relative_gap: 0.02,
              },
            ],
          },
        ],
      },
      reference_coordination: [
        {
          iteration_budget: 1000,
          completed_iterations: 1000,
          converged: false,
          primal_residual: 1,
          dual_residual: 2,
          primal_tolerance: 0.01,
          dual_tolerance: 0.02,
        },
      ],
    };
    if (qualityView === 'single_microgrid') {
      result.computation_quality.reference_coordination = [];
      result.computation_quality.rolling_optimizations = {
        15: {
          status: 'satisfied',
          target_relative_gap: 0.0001,
          selected_attempt: 1,
          attempts: [{ budget_seconds: 180, solver_status: 'gaplimit', feasible: true,
            relative_gap: 0.00001, model_lower_bound_cny: 42 }],
        },
      };
    }
    const app = await mountDashboard({
      view: qualityView,
      hydrate: true,
      result,
    });
    try {
      await app.clickButton('证据与结论');
      const text = app.document.querySelector(
        '[aria-label="求解质量与计算预算"]',
      ).textContent;
      assert.match(text, /预算耗尽，尚未达到规定精度/);
      if (qualityView === 'cluster_coordination')
        assert.match(text, /1000.*未收敛/);
      else {
        assert.match(text, /单微网优化/);
        assert.match(text, /第 15 分钟滚动规划/);
        assert.match(text, /下界 42.00 元/);
        assert.doesNotMatch(text, /ADMM|协调分级上限|协调范围|日前协调/);
      }
      assert.match(text, /0.01%/);
      assert.deepEqual((await app.exported()).body, result);
    } finally {
      await app.close();
    }
  });
}

test('historical fleet result shows its recorded fixed budget and model gap', async () => {
  const result = structuredClone(first);
  result.metadata.profile_kind = 'frozen_inventory_profile';
  result.request.solver.time_limit_seconds = 15;
  result.request.solver.quality_policy = null;
  result.computation_quality = null;
  result.solver = { optimized: { status: 'gaplimit', relative_gap: 0.00000137 } };
  const app = await mountDashboard({ hydrate: true, result });
  try {
    await app.clickButton('证据与结论');
    const quality = app.document.querySelector('[aria-label="求解质量与计算预算"]');
    assert.match(quality.textContent, /历史固定求解预算.*15 秒/);
    assert.match(quality.textContent, /参考计划相对间隙.*0.000137%/);
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

for (const view of ['overview', 'cluster_coordination']) {
  test(`${view} restores one task across plan, coordination and execution without recalculation`, async () => {
    const result = coordinationFixture();
    const app = await mountDashboard({ view, hydrate: true, result });
    try {
      assert.equal(app.document.querySelector('[aria-label="集群结果视图"] [aria-current="step"]').textContent, '共同条件');
      await app.clickButton('仿真过程');
      assert.match(
        app.document.querySelector('[aria-label="参考计划"]').textContent,
        /当前参考计划时段.*00:00/,
      );
      assert.equal(app.document.querySelector('#steps-select'), null);
      assert.match(
        app.document.querySelector('.current-time').textContent,
        /第 3 轮/,
      );
      assert.equal(app.document.querySelector(eventArea), null);
      await app.clickButton('证据与结论');
      assert.match(
        app.document.querySelector('[aria-label="集群执行校核"]').textContent,
        /未记录执行校核证据/,
      );
      assert.equal(app.document.querySelectorAll('[aria-label="运行结论"]').length, 1);
      await app.clickButton('仿真过程');
      assert.ok(!app.document.querySelector('[aria-label="选择仿真分钟"]').disabled);
      assert.match(app.document.querySelector('[aria-label="当前仿真时间"]').textContent, /尚无执行记录/);
      assert.equal(app.document.querySelectorAll('[aria-label="协调过程回放"]').length, 1);
      assert.equal(app.document.querySelector('[aria-label="协调过程回放"]').closest('[hidden]'), null);
      assert.equal(app.document.querySelector('.chart-panel').closest('[hidden]'), null);
      assert.equal(app.document.querySelector('.metrics-grid'), null);
      assert.equal(app.document.querySelectorAll('.run-button').length, 1);
      assert.equal(app.document.querySelector(eventArea), null);
      assert.equal(app.document.querySelector('#steps-select'), null);
      assert.equal(app.requests.length, 0);
      assert.deepEqual((await app.exported()).body, result);
    } finally {
      await app.close();
    }
  });
}

test('execution windows keep stopped and missing feedback distinct from completion', async () => {
  const result = coordinationFixture();
  result.cluster_execution = {
    status: 'unknown',
    storage_enabled: true,
    policy: { update_minutes: 15, horizon_minutes: 240 },
    input_basis: 'Synthetic stopped-window fixture',
    stages: [],
    rolling_updates: [
      {
        start_minute: 0,
        end_minute: 15,
        horizon_end_minute: 240,
        status: 'passed',
        adopted: true,
        actual_end_energy_mwh: { SC: 1, YA_B: 1, YA_C: 1 },
        admm_iterations: 5,
      },
      {
        start_minute: 15,
        end_minute: 30,
        horizon_end_minute: 255,
        status: 'unknown',
        adopted: false,
        actual_end_energy_mwh: {},
        reason: '区域求解超时',
      },
    ],
  };
  const app = await mountDashboard({
    view: 'cluster_coordination',
    hydrate: true,
    result,
  });
  try {
    await app.clickButton('仿真过程');
    await app.clickButton('仿真过程');
    const panel = app.document.getElementById('cluster-planning');
    assert.equal(panel.querySelector('h2').textContent, '滚动规划与执行决策');
    assert.equal(panel.querySelector('details').open, false);
    assert.match(panel.textContent, /已采用 1 个窗口/);
    await app.click('#cluster-planning details > summary');
    assert.equal(panel.querySelector('details').open, true);
    const rows = panel.querySelectorAll('table:first-of-type tbody tr');
    assert.match(rows[0].textContent, /0—15 min.*5已采用已记录通过/);
    assert.match(rows[1].textContent, /15—30 min.*未采用未记录未获完整证明区域求解超时/);
    const picker = '[aria-label="选择滚动规划窗口"]';
    const player = app.document.querySelector('[aria-label="选择仿真分钟"]');
    const previousMinute = player.value;
    await app.changeInput(picker, 2);
    assert.equal(player.value, previousMinute);
    assert.match(panel.textContent, /预览.*第 2 \/ 2 个窗口 · 15–30 分钟/);
    await app.commitInput(picker);
    assert.equal(player.value, '16');
    assert.match(panel.textContent, /选中窗口 15—30 min/);
    assert.match(app.document.querySelector('#cluster-device-response').textContent, /所选分钟尚无执行记录/);
    assert.equal(app.requests.length, 0);
    assert.deepEqual((await app.exported()).body, result);
  } finally {
    await app.close();
  }
});

for (const terminal of ['failed', 'cancelled']) {
  test(`unified cluster keeps result identity after a new task is ${terminal}`, async () => {
    const result = coordinationFixture();
    const app = await mountDashboard({
      view: 'cluster_coordination',
      hydrate: true,
      result,
    });
    try {
      await app.clickButton('仿真过程');
      await app.click('.run-button');
      for (const button of app.document.querySelectorAll(
        '[aria-label="集群结果视图"] button',
      )) {
        assert.equal(button.disabled, false);
      }
      await app.clickButton('证据与结论');
      assert.equal(resultExport(app.document).disabled, true);
      assert.ok(previousRunLink(app.document, idA));
      if (terminal === 'cancelled') await app.click('.cancel-button');
      else await app.finish('failed');
      await app.clickButton('仿真过程');
      assert.equal(selectedHistoryId(app.document), idB);
      assert.ok(previousRunLink(app.document, idA));
      assert.equal(app.document.querySelector('[aria-label="选择仿真分钟"]').disabled, true);
      await app.clickButton('仿真过程');
      assert.equal(resultExport(app.document).disabled, true);
      assert.equal(app.requests.length, 1);
    } finally {
      await app.close();
    }
  });
}

test('the navigation presents a single single-grid workspace', async () => {
  const destinations = {
    '单微网优化': '/single-optimization',
    '集群协调': '/cluster-coordination',
    '编辑研发算例': '/research',
    '设置': '/settings',
  };
  const app = await mountDashboard({ hydrate: true, result: coreCaseFixture() });
  try {
    assert.equal(app.document.querySelector('.run-actions a[href="/demo-lab"]'), null);
    assert.equal(app.document.querySelector('.run-actions a[href^="/research"]'), null);
    const buttons = [...app.document.querySelectorAll('nav[aria-label="主导航"] button')];
    assert.deepEqual(buttons.map((button) => button.textContent), Object.keys(destinations));
    assert.equal(buttons.find((button) => button.getAttribute('aria-current') === 'page').textContent, '单微网优化');
    for (const [label, href] of Object.entries(destinations)) {
      if (label === '单微网优化') continue;
      await app.click(`nav[aria-label="主导航"] button[aria-label="${label}"]`);
      assert.equal(app.navigations.at(-1), href);
    }
  } finally { await app.close(); }
});

test('cluster dashboard uses the selected members and owns the cluster navigation entry', async () => {
  const app = await mountDashboard({
    view: 'cluster_coordination',
    result: clusterFixture(),
  });
  try {
    assert.doesNotMatch(app.document.body.textContent, /保存记录|历史示范记录兼容性/);
    assert.match(
      app.document.querySelector('.config-body').textContent,
      /SC、YA_B、YA_C · 96 个 15 分钟时段/,
    );
    assert.equal(app.document.querySelector('#region-select'), null);
    assert.equal(app.document.querySelector(eventArea), null);
    assert.equal(
      app.document.querySelector('.run-actions a[href^="/research"]'),
      null,
    );
    assert.equal(
      app.document.querySelector('nav [aria-current="page"]').textContent,
      '集群协调',
    );
    assert.equal(
      app.document.querySelectorAll('nav button[aria-label="综合态势"]').length,
      0,
    );
    await app.click('nav button[aria-label="编辑研发算例"]');
    assert.equal(app.navigations.at(-1), '/research');
    const text = app.document.querySelector('.config-body').textContent;
    assert.match(text, /最大协调轮次/);
    // The toolbar hosts no run button while idle; the run action lives in the panel footer.
    assert.equal(app.document.querySelector('.run-actions > .run-button'), null);
    assert.equal(
      app.document.querySelector('[data-slot="sheet-footer"] button').textContent,
      '运行',
    );
    for (const code of ['SC', 'YA_B', 'YA_C']) assert.ok(text.includes(code));
    assert.equal(text.includes('重点展示区域'), false);
    await app.click('.run-button');
    const [submission] = app.requests;
    assert.equal(submission.case_id, first.metadata.dataset_sha256);
    assert.equal(submission.request.scenario_type, 'cluster_coordination');
    assert.equal(submission.request.steps, 96);
    assert.equal(submission.request.solver.time_limit_seconds, 15);
    assert.equal(
      app.document.querySelector('[aria-label="单次求解时限，秒"]'),
      null,
    );
    assert.equal(
      app.document.querySelector('[aria-label="ADMM 最大迭代轮次"]'),
      null,
    );
    assert.equal(app.document.querySelector('#steps-select'), null);
    assert.equal(submission.request.region, 'SC');
  } finally {
    await app.close();
  }
});

test('cluster live execution keeps the selected member, chapter and minute when the result arrives', async () => {
  const names = ['TEST_D', 'TEST_E', 'TEST_F', 'TEST_G'];
  const result = clusterFixture();
  Object.assign(result.metadata, { region: names.join(','), steps: 6, dt_hours: 0.25 });
  const policy = { update_minutes: 15, horizon_minutes: 90 };
  const forecast = { load_p_mw: [{ low: 1, high: 1 }], load_q_mvar: [{ low: 0.2, high: 0.2 }], available_mw: [0] };
  const pair = { low: 0, high: 5 };
  const domains = names.map((region) => ({
    region,
    network: { buses: [`${region}_PCC`], branches: [], slack: 0 },
    devices: {
      energy_mwh: pair,
      resources: [{ resource_id: `${region}_PCS`, bus: `${region}_PCC`, kind: 'storage', p: pair, q: pair, s_mva: 3 }],
    },
    initial: { energy_mwh: 2, p_mw: [0], q_mvar: [0] },
    forecasts: Array(90).fill(forecast),
  }));
  const inputs = {
    start: '2026-11-24T09:00:00+08:00', duration_minutes: 90, interval_minutes: 15,
    dataset_sha256: result.metadata.dataset_sha256, planning_pf_min: 0.9, cluster_limit_mw: 40,
    price_cny_per_mwh: [720, 1180, 280, 720, 720, 720],
    regions: names.map((name) => ({
      name, buses: [`${name}_PCC`], branches: [], initial_energy_mwh: 2, minimum_energy_mwh: 0,
      maximum_energy_mwh: 5, storage_power_mw: 3, eta_charge: 1, eta_discharge: 1,
      load_p_mw: { [`${name}_PCC`]: [1, 1, 1, 1, 1, 1] },
      load_q_mvar: {}, wind_available_mw: {}, pv_available_mw: {}, initial_p_mw: {}, initial_q_mvar: {},
    })),
  };
  const domain = { regions: domains, import_limit_mw: 40 };
  const initial = domains.map((row) => row.initial);
  const firstStep = {
    minute: 0, source: 'economic', before: initial,
    after: initial.map((row) => ({ ...row, energy_mwh: 1.95 })),
    commands: initial, observed: names.map(() => forecast),
    path: { networks: names.map(() => ({ certified: true, voltage_bounds: [{ low: 1, high: 1 }] })) },
  };
  result.cluster_inputs = inputs;
  result.request.events = [
    { event_id: 'load', event_type: 'load_surge', target: 'TEST_G', time_axis: 'clock_minute', start: 540, end: 555, magnitude: 1.25 },
  ];
  result.request.disturbance = { load_fraction: 0, renewable_fraction: 0.01 };
  result.cluster_execution = {
    storage_enabled: true, status: 'unknown', policy, stages: [], rolling_updates: [], safety: { domain, steps: [firstStep] },
  };
  const app = await mountDashboard({
    view: 'cluster_coordination', result,
    runningStatus: { simulation_id: idA, state: 'running' },
    liveEvents: [
      { kind: 'cluster_run_inputs', sequence: 1, inputs },
      { kind: 'cluster_initial', sequence: 2, total: 90, domain, policy, observations: [], tasks: [] },
      { kind: 'cluster_cycle', sequence: 3, minute: 1, step: firstStep,
        pcc: Object.fromEntries(names.map((name, i) =>
          [name, [i + 1, 0.2, i ? 3.5 : null, i ? 0.25 : null]])), tasks: [] },
    ],
  });
  try {
    await app.click('.run-button');
    const chapter = () => app.document.querySelector(
      '[aria-label="集群结果视图"] [aria-current="step"]',
    ).textContent;
    assert.equal(chapter(), '仿真过程');
    const panel = app.document.querySelector('[aria-label="集群仿真过程与结果"]');
    assert.equal(panel.querySelector('nav[aria-label="仿真过程视图"]'), null);
    const player = app.document.querySelector('[aria-label="选择仿真分钟"]');
    assert.equal(player.value, '1');
    assert.match(app.document.querySelector('[aria-label="当前仿真时间"]').textContent, /已完成 1 \/ 90 min/);
    assert.equal(app.document.querySelector('.run-actions a[href="/demo-lab"]'), null);
    const comparison = app.document.querySelector('[aria-label="成员 PCC 对照"]');
    const memberButtons = comparison.querySelectorAll('tbody button');
    assert.deepEqual([...memberButtons].map(b => b.textContent), names);
    const pccCells = (row) => [...row.querySelectorAll('td')].map((cell) => cell.textContent);
    assert.deepEqual(pccCells(comparison.querySelector('tbody tr:first-child')), ['—', '1.0000', '—', '—', '0.2000', '—']);
    assert.deepEqual(pccCells(comparison.querySelector('tbody tr:last-child')), ['3.5000', '4.0000', '0.5000', '0.2500', '0.2000', '-0.0500']);
    await app.click('[aria-label="成员 PCC 对照"] tbody tr:last-child button');
    assert.equal(app.document.querySelector('[aria-label="查看集群执行成员"]').value, 'TEST_G');
    assert.equal(player.value, '1');
    const executingWiring = app.document.querySelector(
      '[aria-label="TEST_G执行网络"]',
    );
    assert.match(executingWiring.textContent, /查看网络元件/);
    assert.ok(executingWiring.querySelector('[data-device-symbol="storage"] rect'));
    assert.ok(
      executingWiring.querySelector(
        '[data-bus="TEST_G_PCC"] [data-load-symbol] path',
      ),
    );
    await app.clickButton('查看上一周期');
    assert.ok(pccCells(comparison.querySelector('tbody tr:last-child')).every(value => value === '—'));
    await app.clickButton('播放轨迹');
    assert.match(app.document.querySelector('[aria-label="仿真时间回放"]').textContent, /暂停轨迹播放/);
    await app.clickButton('共同条件');
    assert.match(panel.textContent, /2026-11-24T09:00:00\+08:00/);
    assert.ok(panel.querySelector('[aria-label="连续时段输入（区域合计）"]'));
    const input = () => panel.querySelector('[aria-label="外部输入"]');
    assert.match(input().textContent, /720 元\/MWh/);
    assert.match(input().textContent, /储能初始电量2 MWh/);
    assert.match(input().textContent, /储能物理范围.+ MWh/);
    assert.match(input().textContent, /集群联合受电上限40 MW/);
    assert.doesNotMatch(
      input().textContent,
      /查看接线和设备明细|查看仿真设置/,
    );
    const memberNetworks = panel.querySelectorAll('#simulation-network-inputs');
    assert.equal(memberNetworks.length, 1);
    const [memberWiring] = memberNetworks;
    assert.equal(memberWiring.querySelector('select'), null);
    const diagram = memberWiring.querySelector(
      '[aria-label="TEST_G完整径向网络"] svg',
    );
    assert.ok(diagram);
    await assertNetworkHighlight(diagram, ['.sld-busbar']);
    assert.doesNotMatch(
      memberWiring.textContent,
      /初始电量|物理电量边界|查看网络元件|当前时段的母线输入、支路与设备初值|初始设备出力来自输入快照/,
    );
    assert.match(memberWiring.textContent, /储能功率正值为放电、负值为充电/);
    const initialTables = memberWiring.querySelector('[aria-label="母线、支路与设备初值"]');
    assert.equal(initialTables.classList.contains('subsection'), false);
    for (const label of ['时段母线输入', '网络支路参数', '设备初始状态']) {
      assert.ok(initialTables.querySelector(`[aria-label="${label}"]`));
    }
    assert.ok(app.document.querySelector('[aria-label="选择仿真分钟"]').closest('[hidden]'));
    await new Promise((resolve) => setTimeout(resolve, 700));
    await app.clickButton('仿真过程');
    assert.equal(app.document.querySelector('[aria-label="选择仿真分钟"]').value, '0');
    assert.ok([...app.document.querySelectorAll('[aria-label="仿真时间回放"] button')].some(
      (button) => button.textContent === '播放轨迹',
    ));
    await app.clickButton('共同条件');
    await app.clickButton('仿真过程');
    assert.equal(chapter(), '仿真过程');
    assert.equal(player.value, '0');
    await app.finish('succeeded', result);
    assert.equal(chapter(), '仿真过程');
    assert.equal(player.value, '0');
    await app.clickButton('共同条件');
    assert.equal(chapter(), '共同条件');
    assert.equal(app.document.querySelector('[aria-label="查看集群执行成员"]').value, 'TEST_G');
    assert.match(input().textContent, /所选时段负荷事件负荷升高 ×1\.25/);
    assert.match(input().textContent, /负荷 \/ 风光扰动幅度0% \/ 1%/);
    assert.match(input().textContent, /储能策略启用/);
    await app.changeSelect('[aria-label="查看集群执行成员"]', 'TEST_D');
    assert.match(input().textContent, /所选时段负荷事件无/);
    await app.clickButton('仿真过程');
    assert.ok(
      panel.querySelector(
        '[aria-label="TEST_D执行网络"] [data-bus="TEST_D_PCC"] [data-load-symbol]',
      ),
    );
    assert.equal(panel.querySelector('[aria-label="TEST_G执行网络"]'), null);
    assert.equal(app.document.querySelector('[aria-label="选择仿真分钟"]').value, '0');
    await app.clickButton('跟随最新周期');
    assert.equal(app.document.querySelector('[aria-label="选择仿真分钟"]').value, '1');
    await app.clickButton('共同条件');
    const pricePlot = input().querySelector(
      '[aria-label="分时购电电价输入曲线"] button',
    );
    assert.match(pricePlot.getAttribute('aria-label'), /当前完成节点 1 min/);
    assert.doesNotMatch(
      input().textContent,
      /输入条件|上方数值对应|规划与采用决策|设备响应|查看对应规划|查看对应响应/,
    );
    assert.equal(app.requests.length, 1);
    assert.deepEqual((await app.exported()).body, result);
  } finally { await app.close(); }
});

for (const view of ['single_microgrid', 'cluster_coordination']) {
  test(`${view} runs the selected frozen case and retains its result identity`, async () => {
    const cluster = view === 'cluster_coordination';
    const firstCase = {
      revision: 'a'.repeat(64),
      case_id: '3'.repeat(32), title: '自建研发算例',
      regions: cluster ? ['TEST_D', 'TEST_E'] : ['TEST_D'],
      start: '2026-11-24T09:00:00+08:00',
      intervals: 8,
      interval_minutes: 15,
    };
    const nextCase = { ...firstCase, case_id: '4'.repeat(32), revision: 'b'.repeat(64), title: '下一次运行' };
    const app = await mountDashboard({
      view,
      hydrate: true,
      result: cluster ? clusterFixture() : first,
      caseVersions: [firstCase, nextCase],
    });
    try {
      assert.equal(app.document.querySelector('.run-button').disabled, true);
      const budgets = [30, 90, 240];
      app.document.defaultView.localStorage.setItem('simulation.modelPreferences.v1', JSON.stringify({
        sample_step_seconds: 5,
        time_limit_seconds: 35,
        admm_max_iterations: 220,
        regional_plan_workers: 3,
        seed: 20261110,
        correlation_seconds: 30,
        load_fraction: 0.002,
        renewable_fraction: 0.01,
        ...(!cluster && { single_solve_seconds: budgets }),
      }));
      await app.changeSelect('[aria-label="选择仿真算例"]', firstCase.case_id);
      const form = app.document.querySelector('[aria-label="仿真算例"]');
      assert.ok(!Array.from(form.querySelectorAll('label')).some(
        label => label.textContent.trim() === '启用储能',
      ));
      assert.ok(!Array.from(form.querySelectorAll('button')).some(
        button => button.textContent.trim() === '添加事件',
      ));
      assert.equal(app.requests.length, 0);
      await app.click('.run-button');
      const [submission] = app.requests;
      assert.equal(submission.case_id, firstCase.case_id);
      assert.equal(submission.request.scenario_type, view);
      assert.equal(submission.request.region, 'TEST_D');
      assert.equal(submission.request.steps, firstCase.intervals);
      assert.equal(submission.request.sample_step_seconds, 5);
      if (cluster) {
        assert.equal(submission.request.solver.time_limit_seconds, 35);
        assert.equal(submission.request.solver.single_solve_seconds, undefined);
      } else {
        assert.deepEqual(submission.request.solver.single_solve_seconds, budgets);
      }
      assert.equal(submission.request.storage_enabled, true);
      assert.equal(submission.request.events, undefined);
      const result = cluster ? clusterFixture() : structuredClone(first);
      result.request = { ...result.request, ...submission.request };
      if (cluster) {
        for (const point of result.cluster_timeseries) {
          point.regional_import_mw = { TEST_D: 2.5, TEST_E: 3.5 };
          point.aggregate_import_mw = 6;
        }
      }
      Object.assign(result.metadata, {
        scenario_type: view,
        region: firstCase.regions.join(','),
        profile_kind: 'research_forecast_hold',
        dataset_sha256: firstCase.revision,
        steps: firstCase.intervals,
        dt_hours: 0.25,
      });
      await app.finish('succeeded', result);
      if (cluster) {
        await app.clickButton('仿真过程');
        const topology = app.document.querySelector('[aria-label="跨区域微电网集群"]');
        assert.ok(topology.querySelector('[data-region="TEST_E"]'));
        assert.equal(topology.querySelector('[data-region="SC"]'), null);
      }
      const resultId = selectedHistoryId(app.document);
      assert.ok(resultId);
      await app.changeSelect('[aria-label="选择仿真算例"]', nextCase.case_id);
      assert.equal(selectedHistoryId(app.document), resultId);
      if (cluster) await app.clickButton('仿真过程');
      assert.deepEqual((await app.exported()).body, result);
      assert.equal(app.requests.length, 1);
    } finally {
      await app.close();
    }
  });
}

test('a missing or cleared revision cannot submit a run', async () => {
  const app = await mountDashboard({ selectedCase: 'c'.repeat(64) });
  try {
    assert.equal(app.document.querySelector('.run-button').disabled, true);
    assert.match(app.document.body.textContent, /所选算例不在当前算例目录中/);
    assert.equal(app.requests.length, 0);
    await app.changeSelect('[aria-label="选择仿真算例"]', '');
    assert.equal(app.document.querySelector('.run-button').disabled, true);
  } finally {
    await app.close();
  }
});

for (const view of ['single_microgrid', 'cluster_coordination']) {
  test(`${view} ignores the parent parameter on old run links`, async () => {
    const result = view === 'cluster_coordination' ? clusterFixture() : first;
    const app = await mountDashboard({ view, result, legacyParent: idA });
    try {
      app.document.defaultView.localStorage.setItem('simulation.sampleStepSeconds', '10');
      assert.equal(app.requests.length, 0);
      await app.click('.run-button');
      assert.equal(app.requests.length, 1);
      const [submitted] = app.requests;
      assert.equal(submitted.case_id, result.metadata.dataset_sha256);
      assert.equal(submitted.parent_run_id, undefined);
      assert.equal('experiment' in submitted, false);
      assert.equal(submitted.expected_revision, result.metadata.dataset_sha256);
      assert.equal(submitted.request.scenario_type, view);
      assert.equal(submitted.request.sample_step_seconds, 10);
      assert.equal(submitted.request.storage_enabled, true);
    } finally {
      await app.close();
    }
  });
}

function recordedRun(view, result) {
  return {
    revision: result.metadata.dataset_sha256,
    case_id: 'recorded-case',
    parent_run_id: idB,
    code_sha256: 'f'.repeat(64),
    case: {
      title: '从历史运行恢复的算例',
      version: view === 'cluster_coordination' ? 'research-cluster-v1' : 'research-case-v1',
      regions: result.metadata.region.split(',').map((region_id) => ({
        region_id, network: { buses: [], branches: [] }, resources: [], loads: [],
      })),
    },
    request: { ...result.request, events: result.request.events ?? [] },
    experiment: {
      factor: '记录中的对照因素',
      question: '归档问题原文',
      requirement: '归档要求原文',
      criterion: '归档判据原文',
    },
  };
}

test('single run replay keeps all four evidence views available with recorded inputs', async () => {
  const result = savedCaseFixture();
  const app = await mountDashboard({
    hydrate: true,
    result,
    recordedInputs: { [idA]: recordedRun('single_microgrid', result) },
  });
  try {
    await app.clickButton('仿真过程');
    await app.changeInput('[aria-label="选择仿真分钟"]', 16);
    const evidence = app.document.querySelector(
      '[aria-label="单微网详细执行证据"]',
    );
    assert.deepEqual(
      [...evidence.querySelectorAll('fieldset button')].map(
        (button) => button.textContent,
      ),
      ['关键周期设备状态', 'PCC 目标跟踪', '网络与约束证据', '执行周期复核'],
    );
    await app.clickButton('执行周期复核');
    const review = evidence.querySelector('[aria-label="执行周期复核"]');
    assert.ok(review);
    assert.equal(review.closest('details, [hidden]'), null);
    assert.equal(JSON.parse(review.querySelector('pre').textContent).step, 15);
  } finally {
    await app.close();
  }
});

for (const view of ['single_microgrid', 'cluster_coordination']) {
  test(`selected ${view} run places its frozen settings, plan and report in the workspace`, async () => {
    const cluster = view === 'cluster_coordination';
    const result = cluster ? clusterFixture() : structuredClone(first);
    result.metadata.profile_kind = 'research_forecast_hold';
    result.request.events = [];
    result.request.sample_step_seconds = 5;
    const input = recordedRun(view, result);
    if (cluster) input.case.members = [
      { region: 'SC', title: '归档成员算例', revision: '8'.repeat(64) },
    ];
    if (!cluster) input.case.regions[0].loads = [{ bus_id: 'SC_PCC' }];
    const app = await mountDashboard({
      view, hydrate: true, result,
      recordedInputs: { [idA]: input },
    });
    try {
      await app.clickButton('共同条件');
      const history = app.document.querySelector('#run-history');
      if (!cluster) {
        const network = app.document.querySelector(
          '[aria-label="单微网共同条件网络"]',
        );
        assert.ok(network.querySelector('[data-bus="SC_PCC"] [data-load-symbol]'));
        assert.equal(network.querySelectorAll('[data-load-symbol]').length, 1);
        await app.clickButton('仿真过程');
        const replay = app.document.querySelector(
          '[aria-label="实时网络节点与接线"]',
        );
        assert.ok(replay.querySelector('[data-bus="SC_PCC"] [data-load-symbol]'));
        await app.clickButton('共同条件');
      }
      const settings = app.document.querySelector('[aria-label="仿真设置"]');
      assert.equal(app.document.querySelectorAll('[aria-label="仿真设置"]').length, 1);
      assert.equal(settings.querySelector('h2').textContent, '仿真设置');
      assert.equal(history.querySelector('h2').textContent, '运行记录');
      const oldHeading = [...app.document.querySelectorAll('h2')]
        .find(heading => /^共同条件(?:\s*·|$)/.test(heading.textContent));
      assert.equal(oldHeading, undefined);
      const entries = [...settings.querySelector('dl').children];
      const firstWide = entries.findIndex(entry => entry.classList.contains('wide'));
      assert.ok(firstWide > 0);
      assert.ok(entries.slice(firstWide).every(entry => entry.classList.contains('wide')));
      const shortFields = entries.slice(0, firstWide).map(entry => entry.querySelector('dt').textContent);
      const stepIndex = shortFields.indexOf('分钟内仿真步长');
      assert.equal(stepIndex % 2, 0);
      assert.equal(shortFields[stepIndex + 1], '求解器单次预算');
      if (cluster) {
        const roundsIndex = shortFields.indexOf('最大协调轮次');
        assert.equal(roundsIndex % 2, 0);
        assert.equal(shortFields[roundsIndex + 1], '区域规划并行数');
      }
      const fields = [...settings.querySelectorAll('dt')];
      for (const label of ['分钟内仿真步长', '求解器单次预算', '输入校验摘要']) {
        assert.equal(fields.filter(field => field.textContent === label).length, 1, label);
      }
      for (const label of ['输入起点', '参考计划时域']) {
        assert.equal(fields.some(field => field.textContent === label), false, label);
        assert.ok(sectionValues(app.document, '外部输入')[label]);
      }
      const values = provenanceValues(app.document);
      assert.equal(values['本次运行编号'], idA);
      assert.equal(values['来源运行编号'], idB);
      assert.equal(values['输入校验摘要'], result.metadata.dataset_sha256);
      assert.equal(values['分钟内仿真步长'], '5 秒');
      assert.equal(history.querySelector('a[aria-current="true"] code').textContent, idA);
      assert.doesNotMatch(history.textContent, /记录详情|导出实验报告/);
      assert.match(settings.textContent, /从历史运行恢复的算例/);
      assert.doesNotMatch(settings.textContent, /验证问题|待验证的技术要求|预期结果与判据|归档(?:问题|要求|判据)原文/);
      if (cluster) assert.match(settings.textContent, /集群成员与输入摘要.*归档成员算例/s);
      assert.equal(settings.querySelector('a, button'), null);
      assert.match(settings.textContent, new RegExp('来源运行编号' + idB));
      if (cluster) await app.clickButton('仿真过程');
      else await app.clickButton('仿真过程');
      assert.match(app.document.querySelector('[aria-label="原始参考计划时点"]').textContent, /PCC.*电压.*网损/s);
      await app.clickButton('证据与结论');
      const report = app.document.querySelector('[aria-label="实验报告"]');
      assert.equal(report.closest('[hidden]'), null);
      assert.doesNotMatch(report.textContent, /并排复核|读取对照/);
      assert.equal(report.querySelector('input'), null);
      await app.clickButton('导出实验报告');
      const { filename, text } = await app.downloadedText();
      assert.equal(filename, idA + '-' + createHash('sha256').update(text).digest('hex') + '.md');
      assert.match(text, new RegExp('派生自运行 ' + idB));
      assert.doesNotMatch(text, /对照运行|对照因素/);
      assert.doesNotMatch(text, /验证问题|待验证的技术要求|预期结果与判据|归档(?:问题|要求|判据)原文/);
    } finally {
      await app.close();
    }
  });
}

test('a failed historical run retains frozen settings and can retry loading them', async () => {
  const result = structuredClone(first);
  result.request.scenario_type = 'single_microgrid';
  const input = recordedRun('single_microgrid', result);
  let attempts = 0;
  const app = await mountDashboard({
    hydrate: true, result,
    runningStatus: { simulation_id: idA, name: input.request.name, state: 'failed', error_message: '求解失败' },
    recordedInputs: { [idA]: () => {
      if (++attempts === 1) throw Error('暂时无法读取冻结输入');
      return input;
    } },
  });
  try {
    await app.clickButton('共同条件');
    const settings = app.document.querySelector('[aria-label="仿真设置"]');
    assert.match(settings.textContent, /暂时无法读取冻结输入/);
    await app.click('[aria-label="仿真设置"] button');
    assert.match(settings.textContent, /从历史运行恢复的算例/);
    await app.clickButton('证据与结论');
    await app.clickButton('导出实验报告');
    assert.match((await app.downloadedText()).text, /求解失败/);
  } finally {
    await app.close();
  }
});

test('a mismatched frozen run disables research actions and transferred evidence', async () => {
  const result = structuredClone(first);
  const input = recordedRun('single_microgrid', result);
  const app = await mountDashboard({
    hydrate: true, result,
    recordedInputs: { [idA]: { ...input, revision: '9'.repeat(64) } },
  });
  try {
    await app.clickButton('共同条件');
    const settings = app.document.querySelector('[aria-label="仿真设置"]');
    assert.match(settings.textContent, /运行结果与冻结输入身份不一致/);
    assert.equal(settings.querySelector('a'), null);
    await app.clickButton('仿真过程');
    assert.equal(app.document.querySelector('[aria-label="原始参考计划时点"]'), null);
    await app.clickButton('证据与结论');
    assert.equal(app.document.querySelector('[aria-label="实验报告"]'), null);
  } finally {
    await app.close();
  }
});

test('single microgrid keeps completed evidence when the next case changes region', async () => {
  const baseline = structuredClone(first);
  baseline.request.region = 'YA_B';
  baseline.metadata.region = 'YA_B';
  const previous = caseVersion(baseline.metadata.dataset_sha256, ['YA_B']);
  const next = caseVersion('d'.repeat(64), ['YA_C']);
  const app = await mountDashboard({
    hydrate: true, result: baseline, caseVersions: [previous, next],
    selectedCase: previous.revision,
  });
  try {
    await app.changeSelect('[aria-label="选择仿真算例"]', next.revision);
    assert.match(app.document.querySelector('.config-body').textContent, /YA_C · 96 个/);
    assert.equal(app.document.querySelector(eventArea), null);
    assert.equal(app.requests.length, 0);
    assert.deepEqual((await app.exported()).body, baseline);
  } finally {
    await app.close();
  }
});

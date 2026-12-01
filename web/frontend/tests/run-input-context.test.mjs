import assert from 'node:assert/strict';
import { test } from 'node:test';
import { runInputContext } from '../features/research-lab/run-input-context.ts';

test('historical prices follow the recorded clock across midnight and preserve gaps', () => {
  const context = runInputContext({
    scenario: 'single_microgrid',
    initial: {
      total: 45,
      input_forecast: { start: '2026-11-24T23:45:00+08:00' },
    },
    result: {
      metadata: { region: 'SC', dt_hours: 0.25, steps: 3 },
      timeseries: [
        { time_hour: 23.75, price_cny_per_mwh: 0 },
        { time_hour: 0.25, price_cny_per_mwh: 720 },
      ],
      request: {
        events: [
          {
            target: 'SC',
            event_type: 'load_drop',
            time_axis: 'clock_minute',
            start: 15,
            end: 30,
            magnitude: 0.5,
          },
        ],
      },
    },
  });
  assert.deepEqual(
    [0, 14, 15, 29, 30, 44].map((minute) => context.prices[minute]),
    [0, 0, null, null, 720, 720],
  );
  const event = (minute) =>
    context.control(minute).find((field) => field.label === '所选时段负荷事件')
      .value;
  assert.equal(event(30), '无');
  assert.equal(event(31), '负荷下降 ×0.5');
});

const values = (fields) =>
  Object.fromEntries(fields.map(({ label, value }) => [label, value]));

test('single input summarizes recorded constraints and separates a task from the physical storage range', () => {
  const context = runInputContext({
    scenario: 'single_microgrid',
    result: null,
    initial: {
      total: 30,
      initial: { energy_mwh: 2.4 },
      input_forecast: { start: '2026-11-24T09:00:00+08:00' },
      devices: { energy_mwh: { low: 0, high: 5 } },
      network: { pcc_max_mw: 12, voltage_min_pu: 0.96 },
      p_band_mw: 0,
      energy_task: {
        deadline_step: 30,
        energy_mwh: { low: 2.3, high: 2.5 },
      },
    },
  });
  const model = values(context.model);
  const control = values(context.control(0));
  assert.equal(model['储能初始电量'], '2.4 MWh');
  assert.equal(model['储能物理范围'], '0–5 MWh');
  assert.equal(model['PCC 有功范围'], '上限 12 MW');
  assert.equal(model['电压允许范围'], '下限 0.96 pu');
  assert.equal(control['P / Q 跟踪误差带'], '±0 MW / 未记录');
  assert.equal(control['原期限电量任务'], '30 min · 2.3–2.5 MWh');
  assert.equal(control['执行扰动种子'], '未记录');
  assert.equal(values(context.timing)['参考计划时域'], '未记录');
});

test('single shows each named storage deadline and follows a load event across midnight', () => {
  const task = (resource_id, value) => ({
    resource_id, deadline_step: 60, energy_mwh: { low: value, high: value },
  });
  const context = runInputContext({
    scenario: 'single_microgrid',
    initial: {
      total: 60,
      input_forecast: { start: '2026-11-24T23:45:00+08:00' },
      domain: { energy_task: task('PCS-A', 1), additional_energy_tasks: [task('PCS-B', 0)] },
    },
    result: {
      metadata: { region: 'A', dt_hours: 0.25, steps: 4 }, timeseries: [],
      request: { events: [{
        target: 'A', event_type: 'load_surge', time_axis: 'clock_minute',
        start: 1425, end: 1455, magnitude: 1.1,
      }] },
    },
  });
  assert.match(values(context.control(0))['原期限电量任务'], /PCS-A .*1–1 MWh \/ PCS-B .*0–0 MWh/);
  assert.equal(values(context.control(16))['所选时段负荷事件'], '负荷升高 ×1.1');
  assert.equal(values(context.control(31))['所选时段负荷事件'], '无');
});

test('cluster input follows the selected member and the committed policy before results arrive', () => {
  const clusterInputs = {
    source_start_minute: 570,
    interval_minutes: 15,
    duration_minutes: 60,
    cluster_limit_mw: 24,
    planning_pf_min: 0.96,
    regions: [
      {
        name: 'YA_B',
        initial_energy_mwh: 2,
        minimum_energy_mwh: 0.1,
        maximum_energy_mwh: 5,
      },
      {
        name: 'YA_C',
        initial_energy_mwh: 3,
        minimum_energy_mwh: 0,
        maximum_energy_mwh: 7,
      },
    ],
  };
  const clusterExecution = {
    policy: {
      storage_reserve: {
        minimum_error_mw: 0.05,
        forecast_error_fraction: 0.02,
      },
      cluster_power_factor: { target: 0.98 },
      second_inputs: {
        seed: 0,
        correlation_seconds: 30,
        load_fraction: 0,
        renewable_fraction: 0.01,
      },
    },
  };
  const view = (member) =>
    runInputContext({
      scenario: 'cluster_coordination',
      result: null,
      clusterInputs,
      clusterExecution,
      member,
    });
  const context = view('YA_C');
  const model = values(context.model);
  const control = values(context.control(0));
  assert.equal(values(view('YA_B').model)['储能物理范围'], '0.1–5 MWh');
  assert.equal(model['储能初始电量'], '3 MWh');
  assert.equal(model['储能物理范围'], '0–7 MWh');
  assert.equal(model['集群联合受电上限'], '24 MW');
  assert.equal(model['区域规划功率因数下限'], '0.96');
  assert.equal(control['集群功率因数目标'], '0.98');
  assert.equal(control['备用需求参数'], '0.05 MW 下限 · 2% 预测误差');
  assert.equal(control['负荷 / 风光扰动幅度'], '0% / 1%');
  assert.equal(control['执行扰动种子'], '0');
  assert.equal(control['扰动相关时间'], '30 秒');
  assert.deepEqual(values(context.timing), {
    输入起点: '09:30',
    参考计划时域: '4 个时段 · 每时段 15 min',
  });
});

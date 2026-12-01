import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { JSDOM } from 'jsdom';
import ts from 'typescript';
import { usePlotWidth } from '../../shared/ui/plot-width.ts';

const require = createRequire(import.meta.url);
const source = fs.readFileSync(
  new URL('../../shared/ui/input-curves.tsx', import.meta.url),
  'utf8',
);
const loaded = { exports: {} };
vm.runInNewContext(
  ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText,
  {
    exports: loaded.exports,
    require: (name) => {
      if (name === './plot-width') return { usePlotWidth };
      if (name.endsWith('.css'))
        return { default: new Proxy({}, { get: (_, key) => key }), __esModule: true };
      return require(name);
    },
  },
);
const { InputCurves } = loaded.exports;
const range = (low, high = low) => ({ low, high });
const metric = (key, lowerOnly = false) => ({
  key,
  title: key,
  unit: 'MW',
  lowerOnly,
  forecast: [0, 0],
  declared: [range(0), range(0)],
  observed: [null, null],
});
function render(metrics, completed = 0, minute = 0, context) {
  const doc = new JSDOM(
    renderToStaticMarkup(
      React.createElement(InputCurves, {
        regions: [{ name: 'SC', total: 2, metrics }],
        completed,
        minute,
        context,
      }),
    ),
  ).window.document;
  return {
    doc,
    legend: [
      ...doc.querySelectorAll('[aria-label="输入曲线公共图例"] span'),
    ].map((e) => e.textContent.trim()),
  };
}

test('preview has one shared legend and retains genuine zero forecasts and guarantees', () => {
  const { doc, legend } = render([
    metric('P'),
    metric('Q'),
    metric('wind', true),
    metric('pv', true),
  ]);
  assert.deepEqual(legend, ['预测值', '负荷声明范围', '风光最低保证量']);
  assert.equal(
    doc.querySelectorAll('[aria-label="输入曲线公共图例"]').length,
    1,
  );
  assert.equal(
    doc.querySelectorAll('figure [aria-label="输入曲线公共图例"]').length,
    0,
  );
  assert.doesNotMatch(doc.body.textContent, /执行前预览/);
});

test('power, recorded price and operating settings share one external input grid', () => {
  const { doc } = render(
    [metric('P'), metric('Q'), metric('wind', true), metric('pv', true)],
    2,
    2,
    {
      prices: [720, 280],
      timing: [{ label: '参考计划时域', value: '2 个时段 · 每时段 1 min' }],
      model: [{ label: '储能初始电量', value: '2 MWh' }],
      control: (minute) => [{ label: '运行节点', value: `${minute} min` }],
    },
  );
  const panel = doc.querySelector('[aria-label="外部输入"]');
  const grid = panel.querySelector('.inputGrid');
  assert.match(
    panel.querySelector('.timing').textContent,
    /参考计划时域2 个时段/,
  );
  assert.deepEqual(
    [...grid.children].map(
      (item) => item.querySelector('figcaption, h3').textContent,
    ),
    [
      'P / MW',
      'Q / MW',
      'wind / MW',
      'pv / MW',
      '分时购电电价 / 元/MWh',
      '算例模型与初始条件',
      '控制与扰动设置',
    ],
  );
  assert.equal(
    grid.querySelector('[aria-label="分时购电电价输入曲线"]').parentElement,
    grid,
  );
  assert.match(grid.querySelector('.priceChart').textContent, /280 元\/MWh/);
  assert.match(grid.lastElementChild.textContent, /运行节点2 min/);
  for (const description of [
    '本次仿真还使用',
    '购电电价用于计算购电成本',
    '功率曲线按区域汇总',
    '当前输入对应',
    '接线、设备能力和初始电量',
    '储能策略、负荷事件和扰动设置',
    '功率图保留已记录的区间',
  ]) {
    assert.ok(!panel.textContent.includes(description), description);
  }
});

test('historical records without predictions omit that legend but retain recorded observations at cursor zero', () => {
  const metrics = [metric('P'), metric('wind', true)].map((m) => ({
    ...m,
    forecast: [null, null],
    observed: [range(0), null],
  }));
  const { legend } = render(metrics, 1, 0);
  assert.deepEqual(legend, ['负荷声明范围', '风光最低保证量', '观测值']);
});

test('observation legend follows committed data and does not imply future or missing observations exist', () => {
  const m = {
    ...metric('P'),
    declared: [null, null],
    observed: [null, range(0)],
  };
  const before = render([m], 1, 1);
  assert.deepEqual(before.legend, ['预测值']);
  assert.equal(
    before.doc
      .querySelector('[data-series="observed"]')
      .getAttribute('d')
      .trim(),
    '',
  );
  assert.deepEqual(render([m], 2, 2).legend, ['预测值', '观测值']);
  assert.deepEqual(
    render([{ ...m, forecast: [null, null], observed: [null, null] }], 2)
      .legend,
    [],
  );
});

test('load bands have distinct upper and lower boundaries, while renewable guarantees remain lower bounds only', () => {
  const load = { ...metric('P'), declared: [range(9, 11), range(10, 12)] };
  const { doc } = render([load, metric('wind', true)]);
  const figures = doc.querySelectorAll('figure');
  const lower = figures[0].querySelector('[data-series="declared-lower"]');
  const upper = figures[0].querySelector('[data-series="declared-upper"]');
  assert.ok(lower.getAttribute('d').length > 0);
  assert.ok(upper.getAttribute('d').length > 0);
  assert.notEqual(lower.getAttribute('d'), upper.getAttribute('d'));
  assert.ok(figures[0].querySelector('[data-series="declared-range"]'));
  assert.equal(
    figures[1].querySelector('[data-series="declared-upper"]'),
    null,
  );
  assert.ok(figures[1].querySelector('[data-series="declared-minimum"]'));
});

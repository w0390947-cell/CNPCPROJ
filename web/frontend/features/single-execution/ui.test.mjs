import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import { executionDisplayText } from '../../shared/lib/execution-display-text.ts';
import * as presentation from './presentation.ts';

const require = createRequire(import.meta.url);
const compiled = ts.transpileModule(
  fs.readFileSync(new URL('./ui.tsx', import.meta.url), 'utf8'),
  {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  },
).outputText;
const loaded = { exports: {} };
vm.runInNewContext(compiled, {
  exports: loaded.exports,
  require: (name) => {
    if (name === '../../shared/lib/execution-display-text') return { executionDisplayText };
    if (name === '../../shared/lib/coded-region-display') return { codedRegionText: (text) => text };
    if (name === './presentation') return presentation;
    if (name === '../../shared/ui/result-panel.module.css') return { default: {} };
    if (name === '../../shared/ui/result-panel') return {
      panelClassName: 'panel',
      EvidenceTable: ({ children }) => React.createElement('table', null, children),
    };
    return require(name);
  },
});
const { SingleExecutionPanel } = loaded.exports;

test('safe continuation cannot turn failed tracking into a pass', () => {
  const html = renderToStaticMarkup(
    React.createElement(SingleExecutionPanel, {
      execution: {
        version: 'single-execution-v6',
        completed_minutes: 30,
        total_minutes: 30,
        unified: {
          status: 'passed',
          tracking_status: 'violated',
          hard_task: { guarantee: 'unproven', outcome: 'pending' },
          steps: [],
          plans: [],
          economic_proposals: [],
          target_admission_status: 'rejected',
          target_admissions: [
            {
              start_step: 0,
              end_step: 15,
              origin: 'external',
              requested_p_mw: 0.1,
              requested_q_mvar: 0,
              plan: null,
              reason: 'no certified witness',
            },
          ],
          domain: {
            p_band_mw: 0.05,
            q_band_mvar: 0.05,
            bound_source: 'declared fixture',
            research: {},
          },
        },
      },
    }),
  );
  assert.match(html, /安全与备用续接<\/th><td>通过/);
  assert.match(html, /硬任务未获保证/);
  assert.match(html, /PCC 期限后跟踪<\/th><td>未通过/);
  assert.doesNotMatch(html, /计划经济性改善/);
  assert.doesNotMatch(html, /边界来源|declared fixture/);
  assert.match(html, /存在未接纳目标/);
  assert.match(html, /接纳 0 \/ 1 个，拒绝 1 个/);
  assert.match(html, /no certified witness/);
});

test('a storage-only window displays inapplicable PCC checks alongside its safety verdict', () => {
  const html = renderToStaticMarkup(React.createElement(SingleExecutionPanel, {
    execution: { completed_minutes: 15, total_minutes: 15, status: 'passed', unified: {
      status: 'passed', tracking_status: 'not_applicable', target_admission_status: 'not_applicable',
      hard_task: { guarantee: 'not_required', outcome: 'not_required' },
      domain: { research: {}, p_band_mw: 0.05, q_band_mvar: 0.05, storage_plan_scope: { last_deadline_minute: 9 } },
    } },
  }));
  assert.match(html, /目标接纳认证<\/th><td>不适用/);
  assert.match(html, /PCC 期限后跟踪<\/th><td>不适用/);
  assert.match(html, /安全与备用续接<\/th><td>通过/);
});

test('tracking statistics keep only promised due minutes for device-command runs', () => {
  const row = { requested_p_mw: 1, requested_q_mvar: 0, deadline_step: 14, tracking_certified: false };
  const execution = { steps: [
    { ...row, step: 2, deadline_step: 1, tracking_committed: false },
    { ...row, step: 4, tracking_committed: true },
    { ...row, step: 13, tracking_committed: true, tracking_certified: true },
    { ...row, step: 14, tracking_committed: true },
  ] };
  const stats = presentation.trackingStatistics(execution);
  assert.equal(stats.count, 2);
  assert.equal(stats.passed, 1);
  assert.equal(presentation.executionPoints(execution)[1].targetP, null);
});

test('finite standby states the selected end and whether its initial schedule was certified', () => {
  for (const certified of [true, false]) {
    const html = renderToStaticMarkup(React.createElement(SingleExecutionPanel, {
      execution: { completed_minutes: certified ? 45 : 0, total_minutes: 45, unified: {
        requested_steps: 45, status: certified ? 'passed' : 'unproven',
        plans: certified ? [{}] : [], hard_task: { guarantee: 'not_required', outcome: 'not_required' },
        domain: { research: {}, finite_backup: { commands: [] } },
      } },
    }));
    assert.match(html, certified ? /有限时段备用初始方案已获证/ : /有限时段备用初始方案未获证/);
    assert.match(html, /至第 45 分钟末/);
    assert.doesNotMatch(html, /末段预测包络持续有效/);
  }
});

test('unexecuted current result cannot claim safety or tracking', () => {
  const html = renderToStaticMarkup(
    React.createElement(SingleExecutionPanel, {
      execution: {
        version: 'single-execution-v6',
        status: 'not_computed',
        completed_minutes: 0,
        total_minutes: 30,
      },
    }),
  );
  assert.match(html, /尚未启动统一算法执行/);
  assert.doesNotMatch(html, /安全与备用续接<\/th><td>通过/);
});

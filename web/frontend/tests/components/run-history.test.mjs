import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import * as jsx from 'react/jsx-runtime';
import ts from 'typescript';

test('history paginates retained runs and preserves the page across job updates', async () => {
  const dom = new JSDOM('<main></main>');
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(document.querySelector('main'));
  const entries = Array.from({ length: 12 }, (_, index) => ({
    simulation_id: index.toString(16).padStart(32, '0'),
    name: '研发任务 ' + index,
    created_at: '2026-11-23T12:00:00+08:00',
    state: index === 0 ? 'running' : 'succeeded',
    research: true,
  }));
  const requests = [];
  const fixtures = {
    react: React,
    'react/jsx-runtime': jsx,
    '@/shared/api/simulation-client': {
      getRunHistory: async (scenario) => {
        requests.push(scenario);
        return entries.map((entry) => ({ ...entry }));
      },
    },
    '@/shared/lib/simulation-pages': {
      simulationPages: { single_microgrid: { href: '/single-optimization' } },
    },
    './report': { stateNames: { running: '运行中', succeeded: '计算完成' } },
    './style.module.css': { default: {} },
    './run-history.module.css': { default: {} },
  };
  const exports = {};
  const source = readFileSync(
    new URL('../../features/research-lab/run-history.tsx', import.meta.url),
    'utf8',
  );
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  });
  runInNewContext(outputText, {
    exports,
    require(name) {
      assert.ok(fixtures[name], 'Unexpected dependency ' + name);
      return fixtures[name];
    },
  });

  const first = entries[0];
  function HistoryPage({ job, selectedId }) {
    const history = exports.useRunHistory('single_microgrid', job);
    return React.createElement(exports.RunHistory, {
      scenario: 'single_microgrid',
      selectedId,
      ...history,
    });
  }
  const render = (job, selectedId = first.simulation_id) =>
    act(async () =>
      root.render(
        React.createElement(HistoryPage, { job, selectedId }),
      ),
    );
  const findButton = (name) =>
    [...document.querySelectorAll('button')].find(
      (button) => button.textContent === name,
    );
  const selected = () => document.querySelector('a[aria-current="true"]');
  const pageStatus = () =>
    document.querySelector('[aria-label="运行记录分页"] [aria-live]')
      ?.textContent;
  const rowIds = () =>
    [...document.querySelectorAll('li a code')].map((row) => row.textContent);
  const entryIds = (start, end) =>
    entries.slice(start, end).map((entry) => entry.simulation_id);
  const turnPage = (label) => act(async () => findButton(label).click());

  try {
    const last = entries.at(-1);
    await render(first, last.simulation_id);
    assert.equal(pageStatus(), '第 3 / 3 页');
    assert.deepEqual(rowIds(), entryIds(10));
    assert.equal(
      selected().querySelector('code').textContent,
      last.simulation_id,
    );
    assert.equal(findButton('下一页').disabled, true);

    await render(first);
    assert.equal(findButton('刷新运行记录'), undefined);
    assert.equal(findButton('查看更多记录'), undefined);
    assert.equal(pageStatus(), '第 1 / 3 页');
    assert.deepEqual(rowIds(), entryIds(0, 5));
    assert.equal(findButton('上一页').disabled, true);
    assert.equal(findButton('记录详情'), undefined);
    assert.equal(document.getElementById('run-history-details'), null);
    assert.match(selected().textContent, /运行中/);
    assert.equal(
      selected().querySelector('code').textContent,
      first.simulation_id,
    );

    assert.deepEqual(requests, ['single_microgrid']);

    await turnPage('下一页');
    assert.equal(pageStatus(), '第 2 / 3 页');
    assert.deepEqual(rowIds(), entryIds(5, 10));
    assert.equal(selected(), null);

    entries[0] = { ...first, state: 'succeeded' };
    await render(entries[0]);
    assert.deepEqual(requests, ['single_microgrid', 'single_microgrid']);
    assert.equal(pageStatus(), '第 2 / 3 页');
    assert.deepEqual(rowIds(), entryIds(5, 10));

    await turnPage('上一页');
    assert.match(selected().textContent, /计算完成/);
    await turnPage('下一页');
    await turnPage('下一页');
    assert.equal(pageStatus(), '第 3 / 3 页');
    assert.deepEqual(rowIds(), entryIds(10));
    assert.equal(findButton('下一页').disabled, true);

    entries.splice(6);
    await render(first);
    assert.equal(pageStatus(), '第 2 / 2 页');
    assert.deepEqual(rowIds(), entryIds(5));
    assert.equal(findButton('下一页').disabled, true);
  } finally {
    await act(async () => root.unmount());
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  }
});

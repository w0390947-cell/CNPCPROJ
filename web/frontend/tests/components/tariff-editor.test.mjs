import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import * as jsx from 'react/jsx-runtime';
import ts from 'typescript';

test('edits a unified tariff from defaults and imports it without replacing a valid curve on errors', async () => {
  const dom = new JSDOM('<main></main>');
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(document.querySelector('main'));
  const calls = [],
    saved = [];
  const cache = new Map();
  const start = '2026-11-25T16:45:00+08:00';

  function load(name) {
    if (cache.has(name)) return cache.get(name);
    const code = readFileSync(
      new URL('../../features/research-lab/' + name, import.meta.url),
      'utf8',
    );
    const { outputText } = ts.transpileModule(code, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        jsx: ts.JsxEmit.ReactJSX,
        target: ts.ScriptTarget.ES2022,
      },
    });
    const exports = {};
    runInNewContext(outputText, {
      exports,
      AbortController,
      TextDecoder,
      FormData: window.FormData,
      confirm: () => true,
      require(path) {
        if (path === 'react') return React;
        if (path === 'react/jsx-runtime') return jsx;
        if (path === './client')
          return {
            researchApi: {
              async defaultTariff(...args) {
                calls.push(args);
                return { price_cny_per_mwh: [720, 1180, 1180, 1180] };
              },
            },
          };
        if (path === '@/shared/lib/download')
          return { download: async () => {} };
        if (path === './curve-chart') return { CurveChart: () => null };
        if (path === './curve-editor') return load('curve-editor.tsx');
        if (path === './editor-empty') return load('editor-empty.tsx');
        if (path === './curve-samples') return load('curve-samples.ts');
        if (path.endsWith('.css')) return { default: {} };
        throw Error(path);
      },
    });
    cache.set(name, exports);
    return exports;
  }

  const { TariffEditor } = load('tariff-editor.tsx');
  function Editor() {
    const [tariff, setTariff] = React.useState();
    const [, setDirty] = React.useState(false);
    const [reading, setReading] = React.useState(false);
    return React.createElement(
      'fieldset',
      { disabled: reading },
      React.createElement(TariffEditor, {
        start,
        periods: 4,
        tariff,
        cluster: true,
        readOnly: false,
        setReading,
        setDirty,
        onChange: (next) => {
          saved.push(next);
          setTariff(next);
        },
      }),
    );
  }
  const click = (label) =>
    act(async () => {
      const button = [...document.querySelectorAll('button')].find(
        (item) => item.textContent === label,
      );
      assert.ok(button && !button.disabled, label);
      button.click();
    });
  const upload = (csv) =>
    act(async () => {
      const input = document.querySelector('input[type=file]');
      const content = new TextEncoder().encode(csv);
      Object.defineProperty(input, 'files', {
        configurable: true,
        value: [
          {
            name: 'prices.csv',
            size: content.byteLength,
            arrayBuffer: async () => content.buffer,
          },
        ],
      });
      input.dispatchEvent(new window.Event('change', { bubbles: true }));
    });

  try {
    await act(async () => root.render(React.createElement(Editor)));
    assert.match(
      document.querySelector('main').textContent,
      /全体成员使用集群统一电价/,
    );
    await click('读取默认电价');
    assert.deepEqual(calls[0].slice(0, 2), [start, 4]);
    const price = document.querySelector('[aria-label="时段电价"]');
    assert.equal(price.value, '720');
    await act(async () => {
      price.value = '975.5';
      price.form.dispatchEvent(
        new window.Event('submit', { bubbles: true, cancelable: true }),
      );
    });
    await click('保存电价曲线到草稿');
    assert.match(saved[0].csv, /0,975\.5\n15,1180/);

    await upload('minute,value\n0,90\n15,190\n15,290\n45,390');
    assert.match(
      document.querySelector('[role="alert"]').textContent,
      /第 4 行.*30 分钟/,
    );
    assert.equal(saved.length, 1);
    const valid = 'minute,value\n0,90\n15,0\n30,290\n45,390';
    await upload(valid);
    assert.equal(saved[1].csv, valid);
    assert.equal(saved[1].unit, 'CNY/MWh');
    assert.equal(saved[1].step_minutes, 15);
    await click('恢复默认电价');
    assert.equal(saved[2], undefined);
    assert.match(
      document.querySelector('main').textContent,
      /当前算例使用默认电价/,
    );
  } finally {
    await act(async () => root.unmount());
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  }
});

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import * as jsx from 'react/jsx-runtime';
import ts from 'typescript';

test('zero, measured and automatic are distinct, independent device inputs', async () => {
  const dom = new JSDOM('<main></main>');
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(document.querySelector('main'));
  const file = new URL('../../features/research-lab/fleet-startup-editor.tsx', import.meta.url);
  const { outputText } = ts.transpileModule(readFileSync(file, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  runInNewContext(outputText, { exports, require: name => {
    if (name === 'react/jsx-runtime') return jsx;
    if (name.endsWith('.css')) return { default: {} };
    throw Error('Unexpected import ' + name);
  } });
  let profile = { wind: [{ id: 'WT', available_mw: [2], initial_q: { source: 'specified', value: 0.1 } }] };
  function render() {
    root.render(React.createElement(exports.FleetStartupEditor, { profile, edit: patch => {
      profile = { ...profile, ...patch };
      render();
    } }));
  }
  const p = () => document.querySelector('[aria-label="WT 初始有功"]');
  async function enter(value) {
    await act(async () => {
      p().value = value;
      p().dispatchEvent(new window.FocusEvent('focusout', { bubbles: true }));
    });
  }
  try {
    await act(async () => render());
    assert.equal(p().value, '');
    await enter('0');
    assert.equal(profile.wind[0].initial_p.value, 0);
    const source = document.querySelector('[aria-label="WT 初始有功来源"]');
    await act(async () => {
      source.value = 'measured';
      source.dispatchEvent(new window.Event('change', { bubbles: true }));
    });
    assert.equal(profile.wind[0].initial_p.source, 'measured');
    await enter('');
    assert.equal(profile.wind[0].initial_p, undefined);
    assert.equal(profile.wind[0].initial_q.value, 0.1);
    assert.deepEqual(profile.wind[0].available_mw, [2]);
  } finally {
    await act(async () => root.unmount());
    dom.window.close();
  }
});

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import ts from 'typescript';

test('selects saved cases by ID and pins each member input independently', async () => {
  const dom = new JSDOM('<main></main>');
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(document.querySelector('main'));
  const versions = ['SC', 'D', 'E', 'F', 'D'].map((region, i) => ({
    regions: [region], case_id: String(i).repeat(32),
    region_name: region,
    title: 'case ' + i,
    input_sha256: String(i).repeat(64),
  }));
  const calls = [];
  const researchApi = {
    cases: async () => ({ cases: versions }),
    compose: async (selection) => {
      calls.push(selection);
      return selection;
    },
  };
  const source = readFileSync(
    new URL('../../features/research-lab/compose-cluster.tsx', import.meta.url),
    'utf8',
  );
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
      target: ts.ScriptTarget.ES2022,
    },
  });
  const exports = {};
  const jsx = await import('react/jsx-runtime');
  runInNewContext(outputText, {
    exports,
    confirm: () => true,
    require(name) {
      if (name === './client') return { researchApi };
      if (name === 'react/jsx-runtime') return jsx;
      if (name === 'react') return React;
      if (name === './case-catalog.module.css' || name === './style.module.css')
        return { default: {} };
      throw Error(name);
    },
  });
  try {
    let installed;
    await act(() =>
      root.render(
        React.createElement(exports.ComposeCluster, {
          install: (d) => {
            installed = d;
          },
          act: (f) => f(),
        }),
      ),
    );
    await act(() => document.querySelector('button').click());
    const selects = [...document.querySelectorAll('select')];
    assert.equal(selects.length, 4);
    const create = document.querySelectorAll('button')[1];
    for (const [i, select] of selects.entries()) {
      await act(() => {
        select.value = versions[i].case_id;
        select.dispatchEvent(new window.Event('change', { bubbles: true }));
      });
      assert.equal(create.disabled, i === 0);
    }
    await act(() => {
      selects[1].value = versions[4].case_id;
      selects[1].dispatchEvent(new window.Event('change', { bubbles: true }));
    });
    await act(() => create.click());
    assert.equal(installed, calls[0]);
    assert.deepEqual(
      Array.from(installed.case_ids),
      [0, 4, 2, 3].map((i) => versions[i].case_id),
    );
  } finally {
    await act(() => root.unmount());
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  }
});

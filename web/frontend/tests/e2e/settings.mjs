// Use an isolated browser profile and API. Submitted test jobs are cancelled.
import assert from 'node:assert/strict';
import {
  close,
  command,
  evaluate,
  frontend,
  routeApi,
  until,
} from './browser-session.mjs';

const api = process.env.RESEARCH_API_URL ?? 'http://127.0.0.1:8000';
const go = (path) => command('Page.navigate', { url: frontend + path });
async function press(label) {
  const element = `[...document.querySelectorAll('button')].find(b => b.textContent.trim() === ${JSON.stringify(label)} && !b.disabled)`;
  await until(() => evaluate(`Boolean(${element})`));
  await evaluate(`(${element}).click()`);
}
async function json(path, body) {
  const response = await fetch(
    api + '/api/' + path,
    body && {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
  );
  assert.ok(response.ok, path + ' returned ' + response.status);
  return response.json();
}
function testValues(step) {
  return {
    time_limit_seconds: step + 2,
    single_solve_seconds_first: 20 + step,
    single_solve_seconds_second: 45 + step,
    single_solve_seconds_third: 90 + step,
    admm_max_iterations: 100 + step,
    regional_plan_workers: step === 5 ? 1 : 2,
    seed: 800 + step,
    correlation_seconds: 20 + step,
    load_percent: step / 2,
    renewable_percent: step,
  };
}
async function choose(seconds) {
  const selector = `input[type=radio][value="${seconds}"]`;
  await until(() =>
    evaluate(`document.querySelector('${selector}')?.matches(':enabled')`),
  );
  await evaluate(`document.querySelector('${selector}').click()`);
  await evaluate(`(() => {
    const form = document.querySelector('#settings form');
    form.querySelector('details').open = true;
    const values = ${JSON.stringify(testValues(seconds))};
    for (const [name, value] of Object.entries(values)) {
      form.elements.namedItem(name).value = String(value);
    }
  })()`);
  await press('保存设置');
  await until(() =>
    evaluate(
      "document.querySelector('output')?.textContent.includes('已保存')",
    ),
  );
}
const selectedStep = () =>
  evaluate(
    "document.querySelector('input[type=radio]:checked:enabled')?.value",
  );
async function submit(path, action, query, expectedStep) {
  await go(path + '?' + query);
  await until(() => evaluate("document.querySelector('.topbar output[aria-label=仿真状态]')?.textContent === '待运行'"));
  await press('算例与仿真参数');
  await press(action);
  const id = await until(() =>
    evaluate("new URLSearchParams(location.search).get('simulation')"),
  );
  try {
    const input = await json('research/runs/' + id + '/input');
    assert.equal(input.parent_run_id ?? null, null);
    const values = testValues(expectedStep);
    assert.equal(input.request.sample_step_seconds, expectedStep);
    assert.deepEqual(input.request.disturbance, {
      seed: values.seed,
      correlation_seconds: values.correlation_seconds,
      load_fraction: values.load_percent / 100,
      renewable_fraction: values.renewable_percent / 100,
    });
    if (path === '/cluster-coordination') {
      assert.equal(input.request.solver.time_limit_seconds, values.time_limit_seconds);
      assert.equal(input.request.solver.single_solve_seconds, undefined);
      assert.equal(
        input.request.regional_plan_workers,
        values.regional_plan_workers,
      );
      assert.equal(
        input.request.admm_max_iterations,
        values.admm_max_iterations,
      );
    } else {
      assert.equal(input.request.regional_plan_workers, undefined);
      assert.deepEqual(input.request.solver.single_solve_seconds, [
        values.single_solve_seconds_first,
        values.single_solve_seconds_second,
        values.single_solve_seconds_third,
      ]);
    }
  } finally {
    await json('simulations/' + id + '/cancel', {});
  }
  return id;
}
try {
  if (process.env.RESEARCH_API_URL) await routeApi(api);
  await go('/single-optimization');
  await until(() =>
    evaluate(
      "Boolean(document.querySelector('#run-history ul') || document.querySelector('#run-history')?.textContent.includes('尚无本场景运行记录'))",
    ),
  );
  await press('设置');
  await until(() => selectedStep());
  assert.equal(await selectedStep(), '1');
  assert.deepEqual(await evaluate(
    "[...document.querySelectorAll('input[name^=single_solve_seconds_]')].map(input => Number(input.value))",
  ), [180, 600, 1800]);

  for (const [width, height, stacked] of [
    [1440, 900, false],
    [390, 844, true],
    [320, 740, true],
  ]) {
    await command('Emulation.setDeviceMetricsOverride', {
      width,
      height,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await until(() => evaluate(`window.innerWidth === ${width}`));
    const layout = await evaluate(`(() => {
      const panel = (id) => document.getElementById(id).closest('section').getBoundingClientRect();
      const sampling = panel('sampling-heading');
      const cluster = panel('coordination-heading');
      const details = document.querySelector('#settings details');
      const options = [...document.querySelectorAll('input[name=sample_step_seconds]')];
      return {
        stacked: cluster.top >= sampling.bottom,
        sideBySide: cluster.left >= sampling.right && cluster.top === sampling.top,
        stepRows: new Set(options.map(input => input.closest('label').getBoundingClientRect().top)).size,
        advancedOpen: details.open,
        overflow: document.documentElement.scrollWidth > innerWidth,
      };
    })()`);
    assert.equal(layout.stacked, stacked, `sections at ${width}px`);
    assert.equal(layout.sideBySide, !stacked, `columns at ${width}px`);
    assert.equal(layout.advancedOpen, false);
    assert.equal(layout.overflow, false, `horizontal overflow at ${width}px`);
    if (!stacked) assert.equal(layout.stepRows, 1);
  }

  await evaluate("document.querySelector('input[type=radio]:checked').focus()");
  await command('Input.dispatchKeyEvent', {
    type: 'keyDown',
    key: 'ArrowRight',
    code: 'ArrowRight',
    windowsVirtualKeyCode: 39,
  });
  await command('Input.dispatchKeyEvent', {
    type: 'keyUp',
    key: 'ArrowRight',
    code: 'ArrowRight',
    windowsVirtualKeyCode: 39,
  });
  assert.equal(await selectedStep(), '5');

  await evaluate(
    "document.querySelector('input[name=load_percent]').value = '21'",
  );
  await press('保存设置');
  assert.equal(
    await evaluate("document.querySelector('#settings details').open"),
    true,
  );
  assert.equal(await evaluate('document.activeElement.name'), 'load_percent');

  await evaluate(`(() => {
    const form = document.querySelector('#settings form');
    form.elements.namedItem('load_percent').value = '0.2';
    form.elements.namedItem('single_solve_seconds_first').value = '600';
  })()`);
  await press('保存设置');
  await until(() => evaluate("document.querySelector('output')?.textContent.includes('三档预算须严格递增')"));

  await choose(5);
  assert.equal(
    await evaluate("document.querySelector('#settings details').open"),
    true,
  );
  await command('Emulation.clearDeviceMetricsOverride');
  // Reload replaces the document asynchronously; gate on the new document so the
  // pre-reload checked radio cannot satisfy the wait and race the assertion.
  await evaluate("window.__preReload = true");
  await command('Page.reload');
  await until(() =>
    evaluate(
      "!window.__preReload && document.querySelector('input[type=radio]:checked:enabled')?.value",
    ),
  );
  assert.equal(await selectedStep(), '5');
  assert.deepEqual(await evaluate(
    "[...document.querySelectorAll('input[name^=single_solve_seconds_]')].map(input => Number(input.value))",
  ), [25, 50, 95]);

  for (const [cluster, path, action] of [
    [false, '/single-optimization', '运行'],
    [true, '/cluster-coordination', '运行'],
  ]) {
    const recipe = await json('research/template?cluster=' + cluster);
    const { revision } = await json('research/preflight?publish=true', recipe);
    const step = cluster ? 10 : 5;
    const source = await submit(path, action, 'case=' + revision, step);
    await go('/settings');
    const updatedStep = cluster ? 1 : 10;
    await choose(updatedStep);
    await submit(path, action, 'case=' + revision + '&parent=' + source, updatedStep);
  }
  console.log(
    'Verified settings persistence and fresh submissions from current and legacy links on both simulation pages.',
  );
} finally {
  await close();
}

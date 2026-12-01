/** Run with a local frontend and RESEARCH_CHROME_URL. Optionally set RESEARCH_SINGLE_JOB_ID and RESEARCH_CLUSTER_JOB_ID. */
import assert from 'node:assert/strict';
import {
  close,
  command,
  evaluate,
  frontend,
  until,
} from './browser-session.mjs';

const processViews = 'nav[aria-label="仿真过程视图"]';
const canvas = '[data-compact]:has(.react-flow__viewport)';

const single = {
  scope: '单微网',
  path: '/single-optimization',
  slider: '选择仿真分钟',
};
const cluster = {
  scope: '集群',
  path: '/cluster-coordination',
  slider: '选择仿真分钟',
};

function setWidth(width) {
  return command('Emulation.setDeviceMetricsOverride', {
    width,
    height: 850,
    deviceScaleFactor: 1,
    mobile: false,
  });
}

function choose(nav, label) {
  return until(() =>
    evaluate(`(() => {
      const button = [...document.querySelectorAll(${JSON.stringify(`${nav} button`)})]
        .find((item) => item.textContent.trim() === ${JSON.stringify(label)} && item.getClientRects().length);
      if (!button) return false;
      if (button.getAttribute('aria-current') === 'step') return true;
      button.click();
      return false;
    })()`),
  );
}

function frames() {
  return command('Runtime.evaluate', {
    expression:
      'new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))',
    awaitPromise: true,
  });
}

function layoutOf(selector) {
  return evaluate(`(() => {
    const element = document.querySelector(${JSON.stringify(selector)});
    if (!element?.getClientRects().length) return null;
    const { backgroundColor, padding, gap, display, borderRadius, fontSize } = getComputedStyle(element);
    return { backgroundColor, padding, gap, display, borderRadius, fontSize };
  })()`);
}

async function verifyProcess(workspace, jobId) {
  const isCluster = workspace === cluster;
  const chapters = `nav[aria-label="${workspace.scope}结果视图"]`;
  const timeline = `document.querySelector('input[aria-label="${workspace.slider}"]')`;
  const player = 'section[aria-label="仿真时间回放"]';
  await setWidth(1440);
  const target = new URL(workspace.path, frontend);
  if (jobId) target.searchParams.set('simulation', jobId);
  await command('Page.navigate', { url: target.href });
  await choose(chapters, '仿真过程');
  const graph = `document.querySelector(${JSON.stringify(canvas)})`;
  let expectedPosition;
  if (jobId) {
    await until(() => evaluate(`Number(${timeline}?.max) > 1`), 130);
    const position = await evaluate(`Number(${timeline}.value)`);
    const buttons = `Array.from(document.querySelectorAll(${JSON.stringify(`${player} button`)}))`;
    const label = position === 0 ? '查看下一周期' : '查看上一周期';
    expectedPosition = position === 0 ? 1 : position - 1;
    await evaluate(
      `${buttons}.find(button => button.textContent.trim() === ${JSON.stringify(label)}).click()`,
    );
    await until(() =>
      evaluate(`Number(${timeline}.value) === ${expectedPosition}`),
    );
  }
  const layouts = [];
  for (const [width, compact] of [
    [1440, false],
    [390, true],
    [1440, false],
  ]) {
    await setWidth(width);
    await until(() => evaluate(`${graph}?.dataset.compact === '${compact}'`));
    assert.equal(await evaluate(`!!document.querySelector(${JSON.stringify(processViews)})`), false);
    const executionLayout = await layoutOf(player);
    const planLayout = await layoutOf('[aria-label="参考计划"]');
    const chartLayout = await layoutOf('[aria-label="参考计划"] .chart-panel');
    if (isCluster && !jobId)
      assert.ok(await layoutOf('[aria-label="ADMM 协调证据"] .chart-panel'));
    if (jobId)
      assert.equal(
        await evaluate(`Number(${timeline}.value)`),
        expectedPosition,
      );
    await choose(chapters, '共同条件');
    await frames();
    const networkLayout = await layoutOf('#simulation-network-inputs');
    assert.ok(executionLayout && planLayout && chartLayout && networkLayout);
    assert.equal(
      await evaluate(`(() => {
      const headings = ['[aria-label="仿真设置"]', '[aria-label="外部输入"]', '#simulation-network-inputs'];
      const entries = headings.map(selector => document.querySelector(selector));
      return entries.slice(1).every((entry, index) => entries[index].compareDocumentPosition(entry) & Node.DOCUMENT_POSITION_FOLLOWING);
    })()`),
      true,
    );
    assert.equal(await evaluate(`${graph}.clientWidth`), 0);
    assert.equal(await evaluate(`${graph}.dataset.compact`), String(compact));
    await choose(chapters, '仿真过程');
    await frames();
    assert.ok((await evaluate(`${graph}.clientWidth`)) > 0);
    assert.equal(await evaluate(`${graph}.dataset.compact`), String(compact));
    if (isCluster) {
      await choose(chapters, '专项任务');
      assert.ok(await layoutOf('[aria-label="集群专项任务"] > section'));
    }
    await choose(chapters, '证据与结论');
    const verdictLayout = await layoutOf('[aria-label="运行结论"]');
    await choose(chapters, '仿真过程');
    assert.ok(verdictLayout);
    layouts.push({
      executionLayout,
      planLayout,
      chartLayout,
      networkLayout,
      verdictLayout,
    });
  }
  assert.deepEqual(await evaluate('window.resizeLoopErrors'), [], target.href);
  return layouts;
}

try {
  await command('Page.enable');
  await command('Page.addScriptToEvaluateOnNewDocument', {
    source: `window.resizeLoopErrors = [];
      window.addEventListener('error', ({ message }) => {
        if (message.startsWith('ResizeObserver loop')) window.resizeLoopErrors.push(message);
      });`,
  });
  assert.deepEqual(await verifyProcess(single), await verifyProcess(cluster));
  if (process.env.RESEARCH_SINGLE_JOB_ID) {
    await verifyProcess(single, process.env.RESEARCH_SINGLE_JOB_ID);
  }
  if (process.env.RESEARCH_CLUSTER_JOB_ID) {
    await verifyProcess(cluster, process.env.RESEARCH_CLUSTER_JOB_ID);
  }
  console.log('Shared run layouts, continuous process pages and graph resizing verified.');
} finally {
  await close();
}

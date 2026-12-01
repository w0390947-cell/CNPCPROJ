/** Check subpage switching on a local service without publishing the test draft. */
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
const nav = 'nav[aria-label="算例分区"] button';
const overviewPeriod = '#case-curves select[aria-label="总览时段"]';
const basic = '#case-parameters';
const parameterCards = [
  '#case-region-parameters-heading',
  '#case-cluster-parameters-heading',
];
const pccLimits = ['#fleet-import-minimum', '#fleet-import-maximum'];
const directorySections = [
  '[aria-labelledby="case-picker-heading"]',
  '#create-region-case',
  '#compose-cluster-case',
];
const networkCanvases =
  '#case-network section[aria-label$=线图], #case-network section[aria-label=集群接线总览]';
const pages = [
  'case-catalog',
  'case-parameters',
  'case-network',
  'case-devices',
  'case-curves',
  'case-events',
];

async function catalog(cluster) {
  const reply = await fetch(`${api}/api/research/cases?cluster=${cluster}`);
  assert.ok(reply.ok);
  return (await reply.json()).cases;
}

async function click(label, selector = 'button') {
  const button = `Array.from(document.querySelectorAll(${JSON.stringify(selector)}))
    .find(button => !button.disabled && button.textContent.trim() === ${JSON.stringify(label)})`;
  await until(() => evaluate(`Boolean(${button})`));
  await evaluate(`(${button}).click()`);
}

function change(selector, value) {
  return evaluate(`(() => {
    const select = document.querySelector(${JSON.stringify(selector)});
    select.value = ${JSON.stringify(value)};
    select.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
}

async function assertPage(id) {
  const buttons = `Array.from(document.querySelectorAll(${JSON.stringify(nav)}))`;
  await until(() =>
    evaluate(
      `${buttons}.find(button => button.getAttribute('aria-current') === 'page')?.getAttribute('aria-controls') === ${JSON.stringify(id)}`,
    ),
  );
  assert.deepEqual(
    await evaluate(`${buttons}.map(button => button.getAttribute('aria-controls'))
    .filter(id => document.getElementById(id)?.getClientRects().length)`),
    [id],
  );
  if (id === 'case-network') {
    assert.doesNotMatch(
      await evaluate("document.getElementById('case-network').textContent"),
      /检查潮流|潮流预检时段|静态潮流时段/,
    );
  }
}

async function selectPage(id) {
  await evaluate(
    `document.querySelector(${JSON.stringify(`${nav}[aria-controls="${id}"]`)}).click()`,
  );
  await assertPage(id);
}

async function open(id, navigate = true) {
  if (navigate) await command('Page.navigate', { url: frontend + '/research' });
  await assertPage('case-catalog');
  const option = `#case-catalog option[value="${id}"]`;
  await until(() =>
    evaluate(`Boolean(document.querySelector(${JSON.stringify(option)}))`),
  );
  await change('#case-catalog select', id);
  await click('打开算例', '#case-catalog button');
  await until(() => evaluate("!!document.querySelector('#case-context')"));
  await assertPage('case-catalog');
}

function layoutSignature() {
  return evaluate(`(() => {
    const context = document.querySelector('[aria-labelledby="case-context"]');
    return {
      nav: [...document.querySelectorAll(${JSON.stringify(nav)})].map(button => button.getAttribute('aria-controls')),
      contextControls: [...(context?.querySelectorAll('input, select, button, a') ?? [])].map(control => control.tagName),
      networkTables: document.querySelectorAll('#case-network table').length,
      deviceTables: document.querySelectorAll('#case-devices table').length,
    };
  })()`);
}

function canvasHeights() {
  return evaluate(`[...document.querySelectorAll(${JSON.stringify(networkCanvases)})]
    .map(canvas => canvas.getBoundingClientRect().height)`);
}

async function assertResizeSafe() {
  assert.deepEqual(await evaluate('window.editorResizeErrors'), []);
  assert.ok(
    await evaluate(
      'document.documentElement.scrollWidth <= document.documentElement.clientWidth',
    ),
  );
}

function positions(selectors) {
  return evaluate(`${JSON.stringify(selectors)}.map(selector => {
    const { left, top } = document.querySelector(selector).getBoundingClientRect();
    return { left, top };
  })`);
}

try {
  await command('Page.enable');
  if (process.env.RESEARCH_API_URL) await routeApi(api);
  await command('Page.addScriptToEvaluateOnNewDocument', {
    source: `
      window.editorResizeErrors = [];
      window.addEventListener('error', ({ message }) => {
        if (message.startsWith('ResizeObserver loop')) window.editorResizeErrors.push(message);
      });`,
  });

  const seed = (await catalog(false)).find((row) => row.regions[0] === 'SC');
  assert.ok(seed);
  await command('Page.navigate', { url: frontend + '/research' });
  await assertPage('case-catalog');
  await until(() =>
    evaluate(
      'Boolean(document.querySelector(\'#case-catalog option[value]:not([value=""])\'))',
    ),
  );
  await command('Emulation.setDeviceMetricsOverride', {
    width: 1440,
    height: 1000,
    deviceScaleFactor: 1,
    mobile: false,
  });
  const emptyLayout = await layoutSignature();
  const emptyDirectory = await positions(directorySections);
  assert.ok(emptyDirectory[0].top < emptyDirectory[1].top);
  assert.equal(emptyDirectory[1].top, emptyDirectory[2].top);
  assert.ok(emptyDirectory[1].left < emptyDirectory[2].left);
  assert.deepEqual(emptyLayout.nav, pages);
  assert.deepEqual(emptyLayout.contextControls, []);
  assert.equal(
    await evaluate("!!document.querySelector('#case-context')"),
    false,
  );
  for (const page of pages.slice(1)) {
    await selectPage(page);
    assert.match(
      await evaluate(
        `document.getElementById(${JSON.stringify(page)}).innerText`,
      ),
      /请先打开或创建算例/,
    );
  }
  await selectPage('case-parameters');
  assert.ok(
    await evaluate(`['#research-case-title', ...${JSON.stringify(pccLimits)}, '#fleet-cluster-import-limit']
    .every(selector => document.querySelector(selector).matches(':disabled'))`),
  );
  const emptyCards = await positions(parameterCards);
  assert.equal(emptyCards[0].top, emptyCards[1].top);
  assert.ok(emptyCards[0].left < emptyCards[1].left);
  const [lower, upper] = await positions(pccLimits);
  assert.equal(lower.top, upper.top);
  assert.ok(lower.left < upper.left);
  await selectPage('case-network');
  const emptyCanvases = await canvasHeights();
  assert.equal(emptyCanvases.length, 2);
  assert.ok(emptyCanvases.every((height) => height > 0));
  await selectPage('case-curves');
  assert.ok(
    await evaluate(
      "document.querySelector('#case-curves [aria-label=预测曲线阶梯图]').getClientRects().length > 0",
    ),
  );
  assert.ok(
    await evaluate(
      "document.querySelector('#case-curves input[name=power]').matches(':disabled')",
    ),
  );
  await click('按时段总览', '#case-curves button');
  assert.ok(
    await evaluate(
      `document.querySelector(${JSON.stringify(overviewPeriod)}).disabled`,
    ),
  );
  await selectPage('case-catalog');
  await open(seed.case_id, false);
  assert.deepEqual(
    (await positions(directorySections)).map((position) => position.left),
    emptyDirectory.map((position) => position.left),
  );
  assert.deepEqual(await layoutSignature(), {
    ...emptyLayout,
    contextControls: ['BUTTON'],
  });
  const saveState = '[aria-labelledby="case-context"] small';
  assert.equal(
    await evaluate(`document.querySelector('${saveState}').textContent`),
    '已保存',
  );
  await selectPage('case-parameters');
  assert.deepEqual(
    (await positions(parameterCards)).map((position) => position.left),
    emptyCards.map((position) => position.left),
  );
  assert.ok(
    await evaluate(
      "document.querySelector('#fleet-import-maximum').matches(':enabled') && document.querySelector('#fleet-cluster-import-limit').matches(':disabled')",
    ),
  );
  assert.match(
    await evaluate(`document.querySelector('${basic}').innerText`),
    /单微网算例不适用/,
  );
  await evaluate(`(() => {
    const input = document.querySelector('#case-parameters #research-case-title');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, input.value + '（待保存）');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await until(() =>
    evaluate(
      "document.getElementById('case-context')?.textContent.includes('（待保存）')",
    ),
  );
  assert.equal(
    await evaluate(`document.querySelector('${saveState}').textContent`),
    '未保存',
  );
  await selectPage('case-catalog');
  assert.match(
    await evaluate("document.getElementById('case-catalog').innerText"),
    /按名称选择算例.*从零创建新区域.*组合集群算例/s,
  );
  for (const page of pages.slice(1)) await selectPage(page);
  await selectPage('case-events');
  const eventCards = '#case-events details[data-event-id]';
  await click('添加事件', '#case-events button');
  await until(() =>
    evaluate(`document.activeElement.matches('${eventCards}[open] > summary')`),
  );
  assert.match(
    await evaluate(
      `document.querySelector('${eventCards} summary').textContent`,
    ),
    /负荷升高.*当地日内.*分钟/s,
  );
  await click('复制事件', `${eventCards}[open] button`);
  await until(() =>
    evaluate(`document.querySelectorAll('${eventCards}[open]').length === 2`),
  );
  assert.equal(
    await evaluate(
      `new Set([...document.querySelectorAll('${eventCards}')].map(card => card.dataset.eventId)).size`,
    ),
    2,
  );
  await click('删除事件', `${eventCards}:last-child button`);
  await until(() =>
    evaluate(`document.querySelectorAll('${eventCards}').length === 1`),
  );
  await evaluate(`document.querySelector('${eventCards} summary').click()`);
  assert.equal(
    await evaluate(`document.querySelector('${eventCards}').open`),
    false,
  );
  await selectPage('case-curves');
  await click('按时段总览', '#case-curves button');
  await change(overviewPeriod, '1');
  await selectPage('case-network');
  assert.equal(
    await evaluate('document.activeElement.id'),
    'case-network-heading',
  );
  await until(() =>
    evaluate("Boolean(document.querySelector('#case-network svg [data-bus]'))"),
  );
  assert.deepEqual(await canvasHeights(), emptyCanvases);
  await selectPage('case-curves');
  assert.equal(
    await evaluate(
      `document.querySelector(${JSON.stringify(overviewPeriod)}).value`,
    ),
    '1',
  );
  await selectPage('case-events');
  assert.equal(
    await evaluate(`document.querySelector('${eventCards}').open`),
    false,
  );
  await evaluate(`document.querySelector('${eventCards} summary').click()`);
  assert.equal(
    await evaluate(
      "document.querySelectorAll('#case-events input[aria-label=负荷倍数]').length",
    ),
    1,
  );
  assert.match(
    await evaluate("document.getElementById('case-context').textContent"),
    /（待保存）/,
  );
  await assertResizeSafe();

  await command('Emulation.setDeviceMetricsOverride', {
    width: 390,
    height: 844,
    deviceScaleFactor: 1,
    mobile: false,
  });
  const groups = await catalog(true);
  const group = groups.find((row) => row.regions.length === 6) ?? groups[0];
  assert.ok(group);
  await open(group.case_id);
  const [openCard, createCard, composeCard] =
    await positions(directorySections);
  assert.equal(openCard.left, createCard.left);
  assert.equal(createCard.left, composeCard.left);
  assert.ok(openCard.top < createCard.top && createCard.top < composeCard.top);
  assert.deepEqual(await layoutSignature(), {
    ...emptyLayout,
    contextControls: ['SELECT', 'BUTTON'],
  });
  const member = 'section[aria-labelledby="case-context"] select';
  await change(member, '1');
  await selectPage('case-network');
  await selectPage('case-devices');
  await selectPage('case-parameters');
  assert.equal(
    await evaluate(`document.querySelector(${JSON.stringify(member)}).value`),
    '1',
  );
  await assertResizeSafe();
  const sourceDetails = '#case-parameters #case-member-source';
  const [regionCard, clusterCard] = await positions(parameterCards);
  assert.equal(regionCard.left, clusterCard.left);
  assert.ok(regionCard.top < clusterCard.top);
  const [narrowLower, narrowUpper] = await positions(pccLimits);
  assert.equal(narrowLower.left, narrowUpper.left);
  assert.ok(narrowLower.top < narrowUpper.top);
  assert.ok(
    await evaluate(
      "document.querySelector('#fleet-cluster-import-limit').matches(':enabled')",
    ),
  );
  const currentRow = `${basic} table button[aria-current=true]`;
  assert.equal(
    await evaluate(
      `document.querySelector('${currentRow}').textContent.trim()`,
    ),
    await evaluate(
      `document.querySelector('${member}').selectedOptions[0].textContent.trim()`,
    ),
  );
  if (await evaluate(`!!document.querySelector('${sourceDetails} button')`)) {
    assert.equal(
      await evaluate(`document.querySelector('${sourceDetails}').open`),
      false,
    );
    await evaluate(
      `document.querySelector('${sourceDetails} summary').click()`,
    );
    assert.equal(
      await evaluate(`document.querySelector('${sourceDetails}').open`),
      true,
    );
    await click('打开来源算例', `${sourceDetails} button`);
    await until(() =>
      evaluate(
        "document.querySelector('main output')?.textContent === '已打开成员版本'",
      ),
    );
    await assertPage('case-parameters');
    assert.equal(
      await evaluate(`!!document.querySelector('${member}')`),
      false,
    );
  }

  if (process.env.RESEARCH_HOUR_CASE_ID) {
    const id = process.env.RESEARCH_HOUR_CASE_ID;
    const response = await fetch(`${api}/api/research/cases/${id}`);
    assert.ok(response.ok);
    const recorded = (await response.json()).fleet_profile;
    await open(id);
    await selectPage('case-curves');
    const pv = recorded?.pv ?? [];
    if (pv.length) {
      await click('光伏', '#case-curves button');
      const bus = pv[0].bus;
      await evaluate(`(() => {
        const input = document.querySelector('#case-curves input[type=search]');
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, ${JSON.stringify(bus)});
        input.dispatchEvent(new Event('input', {bubbles:true}));
      })()`);
      const expected = pv.filter((device) => device.bus === bus);
      await until(() =>
        evaluate(`(() => {
          const rows = [...document.querySelectorAll('#case-curves [aria-label=曲线对象] li')];
          return rows.length >= ${expected.length} && rows.every(row => row.innerText.includes(${JSON.stringify(bus)}));
        })()`),
      );
    }
    await click('按时段总览', '#case-curves button');
    const forecastRows = await evaluate(
      "document.querySelector('#case-curves [aria-label=时段总览]').innerText",
    );
    for (const device of pv) assert.ok(forecastRows.includes(device.id));
    await assertResizeSafe();
    assert.deepEqual((await layoutSignature()).nav, pages);
    assert.equal(
      await evaluate("document.getElementById('case-hour-study') === null"),
      true,
    );
    const hourStudyPath = `/api/research/cases/${id}/hour-study`;
    assert.equal(
      await evaluate(`performance.getEntriesByType('resource').some(
        (entry) => new URL(entry.name).pathname === ${JSON.stringify(hourStudyPath)}
      )`),
      false,
    );
    await selectPage('case-parameters');
    await assertResizeSafe();
  }
  console.log(
    'Fixed editor layout before and after opening a case, draft state, member selection and responsive layout verified.',
  );
} finally {
  await close();
}

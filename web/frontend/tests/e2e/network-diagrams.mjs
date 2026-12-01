import assert from 'node:assert/strict';
import {
  close,
  command,
  evaluate,
  frontend,
  until,
} from './browser-session.mjs';

const go = (path) => command('Page.navigate', { url: frontend + path });
const selectOption = (selector, value) =>
  evaluate(`(() => {
  const control = document.querySelector(${JSON.stringify(selector)});
  control.value = ${JSON.stringify(value)};
  control.dispatchEvent(new Event('change', { bubbles: true }));
})()`);

async function press(text, scope = 'document') {
  const element = `[...${scope}.querySelectorAll('button, summary')].find(item =>
    item.textContent.trim() === ${JSON.stringify(text)} && !item.disabled &&
    item.getBoundingClientRect().width > 0)`;
  await until(() => evaluate(`Boolean(${element})`));
  await evaluate(`(${element}).click()`);
}

function fit(width) {
  return command('Emulation.setDeviceMetricsOverride', {
    width,
    height: 900,
    deviceScaleFactor: 1,
    mobile: false,
  });
}

const overview = '[aria-label="微电网母线与支路接线图"]';
const draft = '[aria-label="当前草稿径向网络单线图"]';

try {
  await fit(1440);
  await go('/single-optimization?simulation=library%3Acore');
  await until(() =>
    evaluate(`document.querySelectorAll('${overview} .sld-busbar').length > 1`),
  );
  const box = () =>
    evaluate(
      `document.querySelector('${overview} svg').getAttribute('viewBox')`,
    );
  const fitted = await box();
  await press('放大', "document.querySelector('[aria-label=微电网网络拓扑]')");
  await until(async () => (await box()) !== fitted);
  await press(
    '适应视图',
    "document.querySelector('[aria-label=微电网网络拓扑]')",
  );
  await until(async () => (await box()) === fitted);
  assert.ok(
    await evaluate(
      `document.querySelectorAll('${overview} [data-branch]').length > 0`,
    ),
  );

  await go('/cluster-coordination?simulation=library%3Anormal');
  await until(() =>
    evaluate(
      "!!document.querySelector('[aria-label=SC完整径向网络] .sld-busbar')",
    ),
  );
  await press('仿真过程');
  await until(() =>
    evaluate(
      "[...document.querySelectorAll('button[aria-label]')].some(b => b.getAttribute('aria-label') === '查看 YA_B 接线')",
    ),
  );
  await evaluate(
    "[...document.querySelectorAll('button[aria-label]')].find(b => b.getAttribute('aria-label') === '查看 YA_B 接线').click()",
  );
  await until(() =>
    evaluate(`!!document.querySelector('${overview} [data-bus^=YA_B]')`),
  );
  assert.equal(
    await evaluate(`!!document.querySelector('${overview} [data-bus^=SC]')`),
    false,
  );

  await go('/research');
  await until(() =>
    evaluate("document.body.innerText.includes('仿真服务已连接')"),
  );
  await press('从零创建新区域');
  const newRegion = (index) =>
    evaluate(`[...document.querySelectorAll('summary')]
    .find(item => item.textContent === '从零创建新区域')
    .parentElement.querySelectorAll('input')[${index}].focus()`);
  await newRegion(0);
  await command('Input.insertText', { text: 'SLD_TEST' });
  await newRegion(1);
  await command('Input.insertText', { text: '单线图验证' });
  await press('创建区域算例');
  await press('接线');
  await until(() =>
    evaluate(`document.querySelectorAll('${draft} [data-bus]').length === 1`),
  );
  await press('新增母线');
  await until(() =>
    evaluate(`document.querySelectorAll('${draft} [data-bus]').length === 2`),
  );
  await evaluate("document.querySelector('#case-network details').open = true");
  await press('新增支路');
  await until(() =>
    evaluate(
      `document.querySelectorAll('${draft} [data-branch]').length === 1`,
    ),
  );
  await selectOption('#case-network figure select', 'branch-0');
  await press('定位到编辑表');
  assert.match(
    await evaluate('document.activeElement.id'),
    /^case-network-branch-/,
  );

  console.log('Single and cluster overviews and editable draft diagrams verified.');
} finally {
  await close();
}

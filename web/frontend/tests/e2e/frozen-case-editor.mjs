/** Exercise the supplied cases and independent copies on an isolated service. */
import assert from 'node:assert/strict';
import { close, command, evaluate, frontend, until } from './browser-session.mjs';

async function enter() {
  await command('Page.navigate', { url: frontend + '/research' });
  await until(() => evaluate("!!document.querySelector('option[value]:not([value=\"\"])')"));
  assert.equal(await evaluate("!!document.querySelector('#case-context')"), false);
}

async function open(revision) {
  await evaluate(`(() => {
    const option = document.querySelector('option[value="${revision}"]');
    const select = option.parentElement;
    select.value = option.value;
    select.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
  await click('打开算例');
  await until(() => evaluate("!!document.querySelector('#case-context')"));
}

async function click(label) {
  const button = `[...document.querySelectorAll('button')].find(b => b.textContent.trim() === ${JSON.stringify(label)})`;
  await until(() => evaluate(`Boolean((${button}) && !(${button}).disabled)`));
  await evaluate(`(${button}).click()`);
}

const limit = '#research-集群受电上限';
async function savedCaseId() {
  const api = process.env.RESEARCH_API_URL ?? 'http://127.0.0.1:8000';
  const title = await evaluate("document.querySelector('#case-context').textContent");
  const response = await fetch(api + '/api/research/cases');
  assert.ok(response.ok);
  const { cases } = await response.json();
  return cases.find((entry) => entry.title === title)?.case_id;
}

async function verifyRunSelection(path, revision) {
  assert.ok(revision);
  await command('Page.navigate', { url: frontend + path });
  await until(() => evaluate("document.querySelector('.topbar output[aria-label=仿真状态]')?.textContent === '待运行'"));
  await click('算例与仿真参数');
  await until(() => evaluate(`[...document.querySelectorAll('select[aria-label="选择仿真算例"] option')]
    .some(option => option.value === ${JSON.stringify(revision)})`));
  await evaluate(`(() => {
    const select = document.querySelector('select[aria-label="选择仿真算例"]');
    select.value = ${JSON.stringify(revision)};
    select.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  await until(() => evaluate("!!document.querySelector('.run-button:enabled')"));
  await until(() => evaluate(`(() => {
    const select = document.querySelector('select[aria-label="选择仿真算例"]');
    const selected = select?.selectedOptions[0];
    return select?.value === ${JSON.stringify(revision)}
      && selected && !selected.textContent.startsWith('所选算例');
  })()`));
}

async function setLimit(value) {
  await evaluate(`(() => {
    const input = document.querySelector(${JSON.stringify(limit)});
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, ${value});
    input.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
}

try {
  await enter();
  const first = await evaluate(`[...document.querySelectorAll('option[value]:not([value=""])')]
    .find(o => o.textContent.startsWith('SC 单微网算例 · SC · ')).value`);
  await open(first);
  assert.ok(await evaluate("document.querySelector('input[readonly]') !== null"));
  await click('基于此算例新建');
  await until(() => evaluate("document.querySelector('#case-context')?.textContent.includes('（副本')"));
  await command('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
  await click('设备与负荷');
  assert.ok(await evaluate(`(() => {
    const first = document.querySelector('#case-devices li');
    const bus = first.querySelector('select').getBoundingClientRect();
    const power = first.querySelector('input[type=number]').getBoundingClientRect();
    return bus.right <= power.left;
  })()`));
  await evaluate("document.querySelector('#case-devices li summary').click()");
  assert.ok(await evaluate("document.querySelector('#case-devices li textarea').matches(':enabled')"));

  const previous = Number(await evaluate(`document.querySelector('${limit}').value`));
  assert.ok(await evaluate(`(() => {
    const context = document.getElementById('case-context').closest('section');
    return [...context.querySelectorAll('button')].some(button => button.textContent.trim() === '保存算例')
      && !document.getElementById('case-review')
      && !document.querySelector('nav[aria-label="算例分区"]').textContent.includes('预检与冻结');
  })()`));
  await click('接线');
  assert.doesNotMatch(
    await evaluate("document.getElementById('case-network').textContent"),
    /检查潮流|潮流预检时段|静态潮流时段/,
  );
  await setLimit(-1);
  await click('保存算例');
  await until(() => evaluate("!!document.querySelector('#case-error')"));
  assert.equal(Number(await evaluate(`document.querySelector('${limit}').value`)), -1);
  assert.ok(await evaluate("!document.querySelector('a[href*=\"?case=\"]')"));
  await setLimit(previous + 1);
  await until(() => evaluate("!document.querySelector('a[href*=\"?case=\"]')"));
  await click('保存算例');
  await until(() => evaluate("document.querySelector('main output')?.textContent === '新算例已保存'"));
  const next = await savedCaseId();
  assert.ok(next && next !== first);
  await verifyRunSelection('/single-optimization', next);
  for (const [revision, expected] of [[next, previous + 1], [first, previous]]) {
    await enter();
    await open(revision);
    assert.equal(Number(await evaluate(`document.querySelector('${limit}').value`)), expected);
  }
  console.log('Reopened the source and independent copy after leaving the editor.');

  await command('Emulation.setDeviceMetricsOverride', {
    width: 390, height: 844, deviceScaleFactor: 1, mobile: false,
  });
  await enter();
  await evaluate("[...document.querySelectorAll('summary')].find(s => s.textContent === '组合集群算例').click()");
  await click('读取单微网算例');
  const memberSelects = "Array.from(document.querySelectorAll('select')).filter(s => s.options[0]?.text === '不加入集群')";
  await until(() => evaluate(`${memberSelects}.length >= 2`));
  for (const region of ['SC', 'YA_B']) {
    await evaluate(`(() => {
      const region = ${JSON.stringify(region)};
      const select = ${memberSelects}.find(s =>
        [...s.options].some(o => o.textContent.startsWith(region + ' · ')));
      select.value = [...select.options].find(o =>
        o.textContent.startsWith(region + ' · ' + region + ' 单微网算例')).value;
      select.dispatchEvent(new Event('change', {bubbles: true}));
    })()`);
  }
  await click('创建集群草稿（2 个区域）');
  await until(() => evaluate("!!document.querySelector('#case-context')"));
  await click('设备与负荷');
  await click('预测曲线');
  await evaluate(`(() => { const s = [...document.querySelectorAll('label')].find(l => l.textContent.includes('编辑区域')).querySelector('select');
    s.selectedIndex = 1; s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  assert.ok(await evaluate(`['case-network','case-devices'].every(id => {
    const section = document.getElementById(id);
    return section.hidden && section.querySelector('fieldset')?.disabled;
  })`));
  assert.ok(await evaluate(`(() => {
    const curves = document.querySelector('#case-curves');
    return !curves.hidden && !curves.querySelector('input[type=file]')
      && curves.textContent.includes('曲线只读');
  })()`));
  assert.ok(await evaluate(`!document.querySelector('${limit}').matches(':disabled')
    && document.querySelector('#research-时段数').matches(':disabled')`));
  assert.ok(await evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"));
  await click('设备与负荷');
  assert.ok(await evaluate(`(() => {
    const panel = document.querySelector('#case-devices');
    const first = panel.querySelector('li');
    const bus = first.querySelector('select').getBoundingClientRect();
    const power = first.querySelector('input[type=number]').getBoundingClientRect();
    return panel.scrollWidth <= panel.clientWidth && bus.bottom <= power.top;
  })()`));
  await evaluate("document.querySelector('#case-devices li summary').click()");
  assert.ok(await evaluate(`(() => {
    const source = document.querySelector('#case-devices li details[open]');
    return source.querySelector('p')?.textContent.trim().length > 0
      && !source.querySelector('textarea');
  })()`));
  await click('接线');
  assert.doesNotMatch(
    await evaluate("document.getElementById('case-network').textContent"),
    /检查潮流|潮流预检时段|静态潮流时段/,
  );
  assert.ok(await evaluate("!document.querySelector('a[href^=\"/cluster-coordination?case=\"]')"));
  await click('保存算例');
  await until(() => evaluate("document.querySelector('main output')?.textContent === '新算例已保存'"));
  await verifyRunSelection('/cluster-coordination', await savedCaseId());
  console.log('Verified narrow-screen member switching, read-only fields and cluster creation.');
} finally {
  await close();
}

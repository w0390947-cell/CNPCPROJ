/** Exercises the forecast editor against a disposable local API. */
import assert from 'node:assert/strict';
import {
  close,
  command,
  evaluate,
  frontend,
  routeApi,
  until,
} from './browser-session.mjs';

const api = process.env.RESEARCH_API_URL;
const forecast = '#case-curves';
const points = forecast + ' [data-curve-sample]';
const power = forecast + ' input[name="power"]';
const table = forecast + ' table[aria-label="时段数据"]';
const preview = forecast + ' table[aria-label="CSV 导入预览"]';

async function json(path) {
  const response = await fetch(api + '/api/research/' + path);
  assert.ok(response.ok, path + ' returned ' + response.status);
  return response.json();
}

async function press(text, selector = 'button') {
  const element =
    '[...document.querySelectorAll(' +
    JSON.stringify(selector) +
    ')].find(element => element.getClientRects().length && !element.matches(":disabled") && element.textContent.trim() === ' +
    JSON.stringify(text) +
    ')';
  await until(() => evaluate('Boolean(' + element + ')'), 15);
  await evaluate('(' + element + ').click()');
}

function choose(selector, value) {
  return evaluate(`(() => {
    const select = document.querySelector(${JSON.stringify(selector)});
    select.value = ${JSON.stringify(value)};
    select.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
}

function chooseIn(label, value) {
  return evaluate(`(() => {
    const select = [...document.querySelectorAll('#case-curves label')]
      .find(label => label.firstChild?.textContent.trim() === ${JSON.stringify(label)}).querySelector('select');
    select.value = ${JSON.stringify(value)};
    select.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
}

function fill(selector, value) {
  return evaluate(
    `document.querySelector(${JSON.stringify(selector)}).value = ${JSON.stringify(String(value))}`,
  );
}

function cells(selector, row) {
  return evaluate(`[...document.querySelector(${JSON.stringify(selector)})
    .tBodies[0].rows[${row}].cells].map(cell => cell.textContent.trim())`);
}

function upload(name, text) {
  return evaluate(`(() => {
    const input = document.querySelector('#case-curves input[type=file]');
    const transfer = new DataTransfer();
    transfer.items.add(new File([${JSON.stringify(text)}], ${JSON.stringify(name)}, {type:'text/csv'}));
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', {bubbles:true}));
  })()`);
}

function action(method, position) {
  return command('Input.dispatchMouseEvent', {
    type: method,
    ...position,
    buttons: method === 'mouseReleased' ? 0 : 1,
    ...(method !== 'mouseMoved' && { button: 'left', clickCount: 1 }),
  });
}

async function openCase(id) {
  await command('Page.navigate', { url: frontend + '/research' });
  await until(() =>
    evaluate(
      `Boolean(document.querySelector('#case-catalog option[value="${id}"]'))`,
    ),
  );
  await choose('#case-catalog select', id);
  await press('打开算例');
  await until(() => evaluate("!!document.querySelector('#case-context')"));
  await press('预测曲线');
}

try {
  assert.ok(api, 'Set RESEARCH_API_URL to a disposable local API.');
  await command('Page.enable');
  await routeApi(api);
  await command('Emulation.setDeviceMetricsOverride', {
    width: 1440,
    height: 1000,
    deviceScaleFactor: 1,
    mobile: false,
  });
  await command('Page.addScriptToEvaluateOnNewDocument', {
    source: `
      window.editorErrors = [];
      window.addEventListener('error', ({ message }) => window.editorErrors.push(message));
      const originalFetch = window.fetch.bind(window);
      const click = HTMLAnchorElement.prototype.click;
      HTMLAnchorElement.prototype.click = function () {
        if (this.download.endsWith('.csv')) {
          void originalFetch(this.href).then(response => response.text())
            .then(csv => window.exportedCurve = {name: this.download, csv});
        } else click.call(this);
      };
    `,
  });

  const { case_id: id } = (await json('cases?cluster=false')).cases.find(
    (row) => row.regions[0] === 'SC',
  );
  const original = (await json('cases/' + id)).fleet_profile;
  const [first, second] = original.pv;
  const periods = original.purchase_price.length;
  assert.equal(periods, 96);
  await openCase(id);
  await press('光伏', forecast + ' button');
  assert.match(
    await evaluate(`document.querySelector('${forecast} h3').textContent`),
    /PV1/,
  );
  assert.deepEqual(await cells(table, 0), [
    '00:00–00:15',
    String(first.available_mw[0]),
  ]);
  assert.equal(
    await evaluate(`Boolean(document.querySelector('${power}'))`),
    true,
  );
  await press('导出当前曲线 CSV（MW）', forecast + ' button');
  const exported = await until(() => evaluate('window.exportedCurve'));
  assert.match(exported.name, /SC_PV1-pv-[a-f0-9]{64}\.csv$/);
  assert.deepEqual(exported.csv.split('\n').slice(0, 2), [
    'minute,value',
    '0,' + first.available_mw[0],
  ]);
  assert.equal(exported.csv.split('\n').length, periods + 1);

  await until(() =>
    evaluate(`document.querySelectorAll('${points}').length === ${periods}`),
  );
  await command('Page.bringToFront');
  const firstPoint = `${points}[data-curve-sample="0"]`;
  const handle = await until(
    () =>
      evaluate(`(() => {
    const point = document.querySelector(${JSON.stringify(firstPoint)});
    point.scrollIntoView({ block: 'center', behavior: 'instant' });
    const rect = point.getBoundingClientRect();
    const x = rect.x + rect.width / 2;
    const y = rect.bottom - 1;
    if (document.elementFromPoint(x, y) === point) return {x, y};
  })()`),
    10,
  );
  await action('mousePressed', handle);
  await action('mouseMoved', { ...handle, y: handle.y - 20 });
  await action('mouseReleased', { ...handle, y: handle.y - 20 });
  const dragged = await until(
    async () => Number((await cells(table, 0))[1]),
    10,
  );
  assert.ok(dragged > first.available_mw[0]);
  await press('撤销', forecast + ' button');
  assert.equal(Number((await cells(table, 0))[1]), first.available_mw[0]);
  await press('重做', forecast + ' button');
  assert.equal(Number((await cells(table, 0))[1]), dragged);
  await press('00:15–00:30', table + ' button');
  await fill(power, 0.11);
  await press('修改时段', forecast + ' button');
  assert.equal(Number((await cells(table, 1))[1]), 0.11);

  await press('导入 CSV', forecast + ' summary');
  await chooseIn('CSV 采样间隔（分钟）', '5');
  await chooseIn('CSV 数值单位', 'kW');
  const csv = (sample) =>
    [
      'minute,value',
      ...Array.from({ length: periods * 3 }, (_, i) => `${i * 5},${sample(i)}`),
    ].join('\n');
  await upload(
    'over-limit.csv',
    csv(() => 999999),
  );
  await until(() =>
    evaluate(
      `document.querySelector('${forecast} [role=alert]')?.textContent.includes('额定上限')`,
    ),
  );
  assert.equal(
    await evaluate(
      `Boolean(document.querySelector(${JSON.stringify(preview)}))`,
    ),
    false,
  );
  await upload(
    'first-pv.csv',
    csv((i) => 100 + 50 * (i % 3)),
  );
  await until(() =>
    evaluate(`Boolean(document.querySelector(${JSON.stringify(preview)}))`),
  );
  assert.deepEqual(await cells(preview, 1), ['00:15–00:30', '0.11', '0.15']);
  assert.equal(Number((await cells(table, 1))[1]), 0.11);
  await press('应用到草稿', forecast + ' button');
  assert.equal(Number((await cells(table, 1))[1]), 0.15);
  await press('撤销', forecast + ' button');
  assert.equal(Number((await cells(table, 1))[1]), 0.11);
  await press('重做', forecast + ' button');
  assert.equal(Number((await cells(table, 1))[1]), 0.15);

  await press('按时段总览', forecast + ' button');
  const overview = forecast + ' table[aria-label="时段总览"]';
  await choose(forecast + ' select[aria-label="总览时段"]', '1');
  assert.ok(
    await evaluate(
      `document.querySelector(${JSON.stringify(overview)}).textContent.includes('0.15 MW')`,
    ),
  );
  await press(
    '查看曲线',
    `${overview} button[aria-label="查看 ${second.id} 光伏可用有功曲线"]`,
  );
  assert.equal(Number((await cells(table, 1))[1]), second.available_mw[1]);
  await press('负荷', forecast + ' button');
  await chooseIn('负荷分量', 'q_load_mvar');
  await press('批量调整连续时段', forecast + ' summary');
  await chooseIn('起始时段', '94');
  await chooseIn('结束时段（含）', '95');
  await fill(forecast + ' input[name=adjustment]', -0.03);
  await press('调整所选时段', forecast + ' button');
  await press('下一段', forecast + ' button');
  assert.deepEqual(await cells(table, 47), ['23:45–次日 00:00', '-0.03']);

  await command('Emulation.setDeviceMetricsOverride', {
    width: 390,
    height: 844,
    deviceScaleFactor: 1,
    mobile: false,
  });
  assert.ok(
    await evaluate(
      'document.documentElement.scrollWidth <= document.documentElement.clientWidth',
    ),
  );
  assert.deepEqual(await evaluate('window.editorErrors'), []);

  await press('保存算例');
  await press('取消', 'dialog[open] button');
  assert.deepEqual(await cells(table, 47), ['23:45–次日 00:00', '-0.03']);
  assert.deepEqual((await json('cases/' + id)).fleet_profile, original);
  await press('保存算例');
  await press('保存为新算例', 'dialog[open] button');
  await until(() =>
    evaluate(
      "document.querySelector('main output')?.textContent === '新算例已保存'",
    ),
  );
  const savedTitle = await evaluate(
    "document.querySelector('#case-context').textContent",
  );
  const { cases } = await json('cases?cluster=false');
  const savedId = cases.find((entry) => entry.title === savedTitle)?.case_id;
  assert.ok(savedId);
  assert.notEqual(savedId, id);
  const saved = (await json('cases/' + savedId)).fleet_profile;
  assert.deepEqual(saved.pv[0].available_mw, Array(periods).fill(0.15));
  assert.deepEqual(saved.pv[1], second);
  assert.deepEqual(saved.p_load_mw, original.p_load_mw);
  assert.equal(saved.q_load_mvar[95][0], -0.03);
  assert.deepEqual((await json('cases/' + id)).fleet_profile, original);
  await openCase(savedId);
  await press('光伏', forecast + ' button');
  assert.deepEqual(await cells(table, 0), ['00:00–00:15', '0.15']);

  await openCase(id);
  await press('光伏', forecast + ' button');
  await fill(power, 0.17);
  await press('修改时段', forecast + ' button');
  await press('保存算例');
  await press('修改原有算例', 'dialog[open] button');
  await until(() =>
    evaluate(
      "document.querySelector('main output')?.textContent === '原算例已更新'",
    ),
  );
  assert.equal(
    (await json('cases/' + id)).fleet_profile.pv[0].available_mw[0],
    0.17,
  );
  assert.equal(
    (await json('cases/' + savedId)).fleet_profile.pv[0].available_mw[0],
    0.15,
  );
  console.log(
    'Verified curve editing directly from a saved case, cancel, Save as new, and updating the preset under its original ID.',
  );
} finally {
  await close();
}

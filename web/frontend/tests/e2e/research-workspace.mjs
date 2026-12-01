/** Real browser, HTTP server, solver and job directory. Run against an isolated test service. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { close, command, evaluate, frontend, until } from './browser-session.mjs';

const api = process.env.RESEARCH_API_URL ?? 'http://127.0.0.1:8000';
async function press(label) {
  const expr =
    "[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===" +
    JSON.stringify(label) +
    ')';
  await until(() =>
    evaluate('Boolean(' + expr + ') && !(' + expr + ').disabled'),
  );
  await evaluate('(' + expr + ').click()');
}
async function selectLast(selector) {
  await evaluate(
    '(()=>{const s=[...document.querySelectorAll(' +
      JSON.stringify(selector) +
      ")].at(-1);s.value=s.options[s.options.length-1].value;s.dispatchEvent(new Event('change',{bubbles:true}))})()",
  );
}
async function upload(quantity) {
  await evaluate(
    "(()=>{const s=[...document.querySelectorAll('label')].find(l=>l.textContent.startsWith('物理量')).querySelector('select');s.value=" +
      JSON.stringify(quantity) +
      ";s.dispatchEvent(new Event('change',{bubbles:true}))})()",
  );
  await evaluate(
    "(()=>{const s=[...document.querySelectorAll('label')].find(l=>l.textContent.startsWith('对象')).querySelector('select');s.value=s.options[s.options.length-1].value;s.dispatchEvent(new Event('change',{bubbles:true}))})()",
  );
  const filename = quantity + '.csv';
  const body = 'minute,value\n0,0\n15,0.02\n30,0.03\n45,0.04\n';
  await evaluate(`(() => {
    const input = document.querySelector('#case-curves input[type=file]');
    const file = new File([${JSON.stringify(body)}], ${JSON.stringify(filename)}, {type:'text/csv'});
    const read = file.arrayBuffer.bind(file);
    file.arrayBuffer = async () => {
      await new Promise(resolve => { window.finishCurveRead = resolve; });
      return read();
    };
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', {bubbles:true}));
  })()`);
  assert.ok(await evaluate(`[...document.querySelectorAll('button')]
    .find(button => button.textContent.trim() === '保存算例').matches(':disabled')`));
  await evaluate('window.finishCurveRead()');
  await until(() =>
    evaluate(
      'document.body?.innerText.includes(' + JSON.stringify(filename) + ')',
    ),
  );
}
async function get(path) {
  const res = await fetch(api + path);
  assert.ok(res.ok, String(res.status));
  return res.json();
}
try {
  const seedCase = await get('/api/research/template?region=SC');
  const saved = await fetch(api + '/api/research/preflight?publish=true', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(seedCase),
  });
  assert.ok(saved.ok, String(saved.status));
  const { revision } = await saved.json();
  await command('Page.navigate', { url: frontend + '/research' });
  const option = 'option[value="' + revision + '"]';
  await until(() => evaluate('!!document.querySelector(' + JSON.stringify(option) + ')'));
  await evaluate(`(() => { const option = document.querySelector(${JSON.stringify(option)});
    const select = option.parentElement; select.value = option.value;
    select.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  await press('打开算例');
  await until(() => evaluate("!!document.querySelector('#case-context')"));
  await press('基于此算例新建');
  await until(() => evaluate("document.querySelector('#case-context')?.textContent.includes('（副本')"));
  await press('接线');
  await press('新增母线');
  await evaluate("document.querySelector('#case-network > fieldset details > summary').click()");
  await press('新增支路');
  await press('设备与负荷');
  await press('新增负荷');
  await selectLast('select[aria-label="负荷母线"]');
  await press('新增光伏');
  await selectLast('select[aria-label$="接入母线"]');
  await press('预测曲线');
  assert.ok(await evaluate("document.getElementById('case-network').hidden && document.getElementById('case-devices').hidden && !document.getElementById('case-curves').hidden"));
  for (const quantity of ['load_p', 'load_q', 'wind_available', 'pv_available'])
    await upload(quantity);
  await press('保存算例');
  await until(() =>
    evaluate("document.body?.innerText.includes('算例已保存')"),
  );
  await press('接线');
  assert.doesNotMatch(
    await evaluate("document.getElementById('case-network').textContent"),
    /检查潮流|潮流预检时段|静态潮流时段/,
  );
  assert.equal(
    await evaluate("document.body.innerText.includes('提交冻结算例运行')"),
    false,
  );
  const title = await evaluate("document.querySelector('#case-context').textContent");
  const catalog = await get('/api/research/cases?cluster=false');
  const savedCaseId = catalog.cases.find((entry) => entry.title === title)?.case_id;
  assert.ok(savedCaseId);
  await until(() =>
    evaluate(`Array.from(document.querySelectorAll('select option'))
      .some(option => option.value === ${JSON.stringify(savedCaseId)})`),
  );
  await command('Page.navigate', { url: frontend + '/settings' });
  await until(() => evaluate("document.querySelector('input[name=time_limit_seconds]')?.matches(':enabled')"));
  const budget = Number(process.env.RESEARCH_SOLVER_SECONDS ?? 3);
  assert.ok(Number.isFinite(budget) && budget > 0 && budget <= 1800);
  await evaluate(`document.querySelector('input[name=time_limit_seconds]').value = ${budget}`);
  await press('保存设置');
  await until(() => evaluate("document.querySelector('output')?.textContent.includes('已保存')"));
  await command('Page.navigate', { url: frontend + '/single-optimization' });
  await until(() => evaluate("document.querySelector('.topbar output[aria-label=仿真状态]')?.textContent === '待运行'"));
  await press('算例与仿真参数');
  const caseSelect = 'select[aria-label="选择仿真算例"]';
  await until(() => evaluate(`[...document.querySelectorAll(${JSON.stringify(caseSelect + ' option')})]
    .some(option => option.value === ${JSON.stringify(savedCaseId)})`));
  await evaluate(`(() => {
    const select = document.querySelector(${JSON.stringify(caseSelect)});
    select.value = ${JSON.stringify(savedCaseId)};
    select.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  await press('运行');
  await until(() => evaluate("!document.querySelector('[data-slot=sheet-content]')"));
  const id = await until(() =>
    evaluate("new URLSearchParams(location.search).get('simulation')"),
  );
  await command('Page.reload');
  const input = await get('/api/research/runs/' + id + '/input');
  assert.equal(input.case.curves.length, 4);
  assert.equal(
    createHash('sha256').update(input.case_source_json).digest('hex'),
    input.revision,
  );
  assert.ok(input.runtime_versions.pyscipopt && input.runtime_versions.python);
  console.log('Submitted and restored research run', id, input.revision);
  const state = await until(async () => {
    const s = await get('/api/simulations/' + id);
    return !['running', 'queued'].includes(s.state) && s;
  }, 3700);
  assert.equal(state.state, 'succeeded', state.error_message);
  const result = await get('/api/simulations/' + id + '/result');
  assert.equal(result.metadata.dataset_sha256, input.revision);
  const leaf = input.case.regions[0].network.buses.at(-1).bus_id;
  assert.ok(result.topology_nodes.some((n) => n.id === leaf));
  assert.ok(result.topology_edges.some((e) => e.target === leaf));
  assert.equal(
    result.single_execution.input_forecast.start,
    input.case.regions[0].start,
  );
  const origin = await until(() =>
    evaluate("document.querySelector('#run-history a[aria-current]')?.textContent.includes(" +
      JSON.stringify(id) + ")"),
  );
  assert.ok(origin);
  await command('Page.navigate', { url: frontend + '/research?simulation=' + id });
  await until(() => evaluate("location.pathname === '/single-optimization' && !!document.querySelector('#run-history a[aria-current]')"));
  await press('证据与结论');
  await until(() => evaluate("document.body.innerText.includes('导出实验报告')"));
  assert.ok(await evaluate("document.body?.innerText.includes('导出实验报告')"));
  console.log(
    'Verified frozen topology and recorded execution',
    result.single_execution.status,
    result.single_execution.completed_minutes,
  );
} finally {
  await close();
}

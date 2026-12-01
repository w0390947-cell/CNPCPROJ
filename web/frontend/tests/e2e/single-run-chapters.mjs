/** Submit two single-grid cases through the same Web workflow and compare their result structure. */
import assert from 'node:assert/strict';
import { close, command, evaluate, frontend, until } from './browser-session.mjs';
import { defaults } from '../../shared/lib/simulation-preferences.ts';

const api = process.env.RESEARCH_API_URL ?? 'http://127.0.0.1:8000';
const historyPath = '/api/simulations/history?scenario=single_microgrid';
const workspace = '[aria-label="单微网仿真过程与结果"]';
const chapters = 'nav[aria-label="单微网结果视图"] button';
const selector = '[aria-label="选择仿真算例"]';
const labels = ['共同条件', '仿真过程', '专项任务', '证据与结论'];
const planningModel = 'single-pq-planning-v4';
const preferenceKey = 'simulation.modelPreferences.v1';
let originalPreferences;
const q = (selector) => 'document.querySelector(' + JSON.stringify(selector) + ')';

async function read(path) {
  const response = await fetch(api + path);
  assert.ok(response.ok, path + ': ' + response.status);
  return response.json();
}

async function openChapter(index) {
  const button = `document.querySelectorAll(${JSON.stringify(chapters)})[${index}]`;
  await evaluate(button + '.click()');
  await until(() => evaluate(button + "?.getAttribute('aria-current') === 'step'"));
}

async function selectCase(id, frozenProfile) {
  await command('Page.navigate', { url: frontend + '/single-optimization' });
  await until(() => evaluate(`location.origin === ${JSON.stringify(frontend)}`));
  if (originalPreferences === undefined) {
    originalPreferences = await evaluate(`localStorage.getItem(${JSON.stringify(preferenceKey)})`);
  }
  const saved = originalPreferences ? JSON.parse(originalPreferences) : defaults;
  const preferences = {
    ...saved,
    ...(process.env.RESEARCH_SAMPLE_SECONDS && {
      sample_step_seconds: Number(process.env.RESEARCH_SAMPLE_SECONDS),
    }),
    ...(frozenProfile && { load_fraction: 0, renewable_fraction: 0 }),
  };
  await evaluate(`(() => {
    const key = ${JSON.stringify(preferenceKey)};
    localStorage.setItem(key, ${JSON.stringify(JSON.stringify(preferences))});
    window.dispatchEvent(new Event(key));
  })()`);
  const option = q(selector + ' option[value="' + id + '"]');
  await until(async () => {
    if (await evaluate('Boolean(' + option + ')')) return true;
    if (!await evaluate(`Boolean(${q(selector)})`))
      await evaluate(`[...document.querySelectorAll('button')].find(
        b => b.textContent.includes('算例与仿真参数') && b.getAttribute('aria-expanded') !== 'true'
      )?.click()`);
    return false;
  });
  await evaluate(`(() => {
    const field = ${q(selector)};
    field.value = ${JSON.stringify(id)};
    field.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
}

async function start(caseId, frozenProfile = false) {
  await selectCase(caseId, frozenProfile);
  const ready = `[...document.querySelectorAll('button.run-button')].find(
    button => !button.disabled && button.getClientRects().length && button.textContent.trim() === '运行'
  )`;
  await until(() => evaluate('Boolean(' + ready + ')'));
  await evaluate(ready + '.click()');
  const id = await until(() => evaluate("new URL(location.href).searchParams.get('simulation')"), 30);
  console.log('Submitted through Web', caseId, id);
  await until(async () => {
    const job = await read('/api/simulations/' + id);
    if (['failed', 'interrupted', 'cancelled'].includes(job.state))
      throw Error(JSON.stringify(job));
    if (job.state === 'succeeded') return true;
  }, 450);
  assert.ok((await read(historyPath)).some((r) => r.simulation_id === id && r.state === 'succeeded'));
  const result = await read('/api/simulations/' + id + '/result');
  assert.equal(result.single_execution.completed_minutes, 60);
  await until(() => evaluate(`[...document.querySelectorAll('#simulation-settings dd code')].some(
    code => code.textContent === ${JSON.stringify(id)}
  )`));
  return { id, result };
}

async function restore(id) {
  await command('Page.navigate', { url: frontend + '/single-optimization?simulation=' + id });
  const result = await read('/api/simulations/' + id + '/result');
  assert.equal(result.single_execution.completed_minutes, 60);
  await until(() => evaluate(`[...document.querySelectorAll('#simulation-settings dd code')].some(
    code => code.textContent === ${JSON.stringify(id)}
  )`));
  return { id, result };
}

async function checkChapters() {
  assert.deepEqual(await evaluate(`[...document.querySelectorAll(${JSON.stringify(chapters)})].map(b => b.textContent)`), labels);
  for (let i = 0; i < labels.length; i++) {
    await openChapter(i);
    assert.ok(await evaluate(`Boolean(document.querySelector(${JSON.stringify(workspace)}))`));
  }
  await openChapter(1);
  assert.ok(await evaluate(`Boolean(document.querySelector('[aria-label="仿真时间回放"]'))`));
  await openChapter(2);
  assert.ok(await evaluate(`Boolean(document.querySelector('[aria-label="单微网专项任务"]'))`));
}

try {
  const catalog = (await read('/api/research/cases?cluster=false')).cases;
  const fleet = catalog.find((row) => row.fixed_profile && row.regions.includes('XINZHAI'));
  const regular = catalog.find((row) => row.regions.includes('QUICK_ONE') && row.intervals === 4);
  assert.ok(fleet && regular, 'requires the two stored one-hour cases');
  const field = process.env.RESEARCH_FLEET_JOB_ID
    ? await restore(process.env.RESEARCH_FLEET_JOB_ID)
    : await start(fleet.case_id, true);
  await checkChapters();
  const terminal = field.result.single_execution.last_completed_state;
  assert.equal(field.result.single_execution.policy.second_inputs.load_fraction, 0);
  assert.equal(field.result.single_execution.policy.second_inputs.renewable_fraction, 0);
  assert.equal(Object.keys(terminal.storage_energy_by_id_mwh).length, 3);
  const pcsSelector = q('[aria-label="单微网专项任务"] select');
  await until(() => evaluate(pcsSelector + '?.options.length === 3'));
  const actualDevices = await evaluate(`[...document.querySelector('[aria-label="单微网专项任务"] select').options].map(o => o.value)`);
  assert.deepEqual(actualDevices.toSorted(), Object.keys(terminal.storage_energy_by_id_mwh).toSorted());
  console.log('Field result opened with three independent PCS:', field.id);
  const ordinary = process.env.RESEARCH_STANDARD_JOB_ID
    ? await restore(process.env.RESEARCH_STANDARD_JOB_ID)
    : await start(regular.case_id);
  await checkChapters();
  console.log('Regular result opened with the same Web components:', ordinary.id);

  for (const { result } of [field, ordinary]) {
    assert.equal(result.solver.baseline.planning_model_version, planningModel);
    assert.equal(result.solver.optimized.planning_model_version, planningModel);
    const proposals = result.single_execution.unified.economic_proposals;
    assert.ok(proposals.some((proposal) => proposal.pq_witness));
    for (const proposal of proposals.filter((entry) => entry.pq_witness))
      assert.equal(proposal.pq_witness.inputs.version, planningModel);
  }

  const archived = (await read(historyPath)).find((r) => r.result_kind === 'hourly_dispatch' && r.state === 'succeeded');
  if (archived) {
    await command('Page.navigate', { url: frontend + '/single-optimization?simulation=' + archived.simulation_id });
    const record = await read('/api/simulations/' + archived.simulation_id + '/result');
    assert.equal(record.single_execution.status, 'not_computed');
    assert.equal(record.single_execution.unified, null);
    assert.equal(record.timeseries.length, 4);
    await until(() => evaluate(`[...document.querySelectorAll('#simulation-settings dd code')].some(code => code.textContent === ${JSON.stringify(archived.simulation_id)})`));
    await until(() => evaluate("document.body.innerText.includes('分钟闭环未记录')"));
    await checkChapters();
    console.log('Archive uses the same workspace and keeps its four recorded intervals.');
  }
} finally {
  if (originalPreferences !== undefined) {
    await evaluate(`(() => {
      const key = ${JSON.stringify(preferenceKey)};
      const saved = ${JSON.stringify(originalPreferences)};
      if (saved === null) localStorage.removeItem(key);
      else localStorage.setItem(key, saved);
    })()`);
  }
  await close();
}

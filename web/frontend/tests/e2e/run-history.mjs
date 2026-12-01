/** Run on an isolated service. Creates one short research run per scenario. */
import assert from 'node:assert/strict';
import {
  close,
  command,
  evaluate,
  frontend,
  until,
} from './browser-session.mjs';

const api = process.env.RESEARCH_API_URL ?? 'http://localhost:8000';
async function request(path, body) {
  const response = await fetch(
    api + '/api/' + path,
    body && {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
  );
  if (!response.ok)
    throw Error(`${response.status} ${(await response.text()).slice(0, 300)}`);
  return response.json();
}
async function click(expression) {
  await until(() => evaluate(`Boolean(${expression})`));
  await evaluate(`(${expression}).click()`);
}
const ids = [];
try {
  for (const [scenario, path] of [
    ['single_microgrid', '/single-optimization'],
    ['cluster_coordination', '/cluster-coordination'],
  ]) {
    const draft = await request(
      'research/template?cluster=' + (scenario === 'cluster_coordination'),
    );
    const { revision } = await request(
      'research/preflight?publish=true',
      draft,
    );
    const { simulation_id: id } = await request('research/runs', {
      revision,
      request: {
        name: draft.title,
        region: 'SC',
        steps: 4,
        sample_step_seconds: 10,
        scenario_type: scenario,
        solver: { time_limit_seconds: 3 },
      },
    });
    ids.push(id);
    await command('Page.navigate', { url: frontend + path });
    const row = `document.querySelector('#run-history a[href$="${id}"]')`;
    const selected = `document.querySelector('#run-history a[aria-current="true"][href$="${id}"]')`;
    await click(row);
    await until(() => evaluate(`location.search === '?simulation=${id}'`));
    const status = await until(async () => {
      const job = await request('simulations/' + id);
      return !['queued', 'running'].includes(job.state) && job;
    }, 400);
    assert.equal(status.state, 'succeeded', status.error_message);
    await until(() => evaluate(`Boolean(${selected})`));
    await command('Page.reload');
    await until(() => evaluate(`Boolean(${selected})`));
    await command('Page.navigate', {
      url: frontend + '/research?simulation=' + id,
    });
    await until(() =>
      evaluate(
        `location.pathname === '${path}' && Boolean(${selected})`,
      ),
    );
    const tab = (label) => click(`[...document.querySelectorAll('button')].find(b => b.textContent.trim() === "${label}")`);
    await tab('证据与结论');
    const report = "[...document.querySelectorAll('[aria-label=实验报告] button')].find(b => b.textContent === '导出实验报告')";
    await until(() => evaluate('!!(' + report + ')'));
    assert.equal(
      await evaluate("document.querySelector('#run-history input[type=file]')"),
      null,
    );
    assert.doesNotMatch(
      await evaluate("document.getElementById('run-history').textContent"),
      /记录详情|导出实验报告|并排复核/,
    );
    await tab('共同条件');
    await until(() =>
      evaluate(`document.querySelector('[aria-label=仿真设置] dl')?.textContent.includes(${JSON.stringify(draft.title)})`),
    );
    assert.equal(await evaluate("!!document.querySelector('[aria-label=仿真设置] a')"), false);
    await command('Page.navigate', { url: frontend + '/research?derive=' + id });
    await until(() => evaluate(
      "[...document.querySelectorAll('label')].find(label => label.textContent.includes('按名称选择算例'))?.querySelector('select')?.options.length > 1",
    ));
    assert.equal(await evaluate(
      `performance.getEntriesByType('resource').some(entry => new URL(entry.name).pathname === '/api/research/runs/${id}/input')`,
    ), false);
    assert.equal(await evaluate("!!document.getElementById('case-context')"), false);
    console.log('Restored', scenario, id);
  }
  const single = await request('simulations/history?scenario=single_microgrid');
  assert.ok(single.some((item) => item.simulation_id === ids[0]));
  assert.ok(!single.some((item) => item.simulation_id === ids[1]));
} finally {
  await close();
}

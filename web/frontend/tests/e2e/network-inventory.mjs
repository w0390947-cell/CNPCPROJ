/** Verify installed network cases through the same picker as numerical studies. */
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
async function read(path) {
  const reply = await fetch(api + '/api/research/cases' + path);
  assert.ok(reply.ok);
  return reply.json();
}

async function openFromPicker(entry) {
  await command('Page.navigate', { url: frontend + '/research' });
  const option = JSON.stringify('option[value="' + entry.case_id + '"]');
  await until(() =>
    evaluate('Boolean(document.querySelector(' + option + '))'),
  );
  await evaluate(`(() => {
    const item = document.querySelector(${option});
    const select = item.parentElement;
    select.value = item.value;
    select.dispatchEvent(new Event('change', {bubbles:true}));
  })()`);
  const open =
    "[...document.querySelectorAll('button')].find(b => b.textContent === '打开算例' && !b.disabled)";
  await until(() => evaluate('Boolean(' + open + ')'));
  await evaluate(open + '.click()');
  await until(() =>
    evaluate(
      "document.querySelector('#case-context')?.textContent === " +
        JSON.stringify(entry.title),
    ),
  );
}

async function showPage(id) {
  const button = `document.querySelector(${JSON.stringify(`nav[aria-label="算例分区"] button[aria-controls="${id}"]`)})`;
  await evaluate(`${button}.click()`);
  await until(() =>
    evaluate(
      `${button}.getAttribute('aria-current') === 'page' && !document.getElementById(${JSON.stringify(id)}).hidden`,
    ),
  );
}

async function checkRegion(region) {
  await showPage('case-network');
  const diagram = '#case-network [aria-label="' + region.title + '接线单线图"]';
  await checkDiagram(
    diagram,
    region.nodes.map((node) => node.id),
    region.branches.map((branch) => [branch.start, branch.end]),
  );
  assert.equal(
    await evaluate("document.querySelector('#case-network img')"),
    null,
  );
  await showPage('case-devices');
  const rows =
    await evaluate(`[...Array.from(document.querySelectorAll('#case-devices h3'))
    .find(title => title.textContent === '设备接入明细').nextElementSibling.querySelector('table').tBodies[0].rows]
    .map(row => [...row.cells].map(cell => cell.textContent))`);
  assert.equal(rows.length, region.resources.length);
  const nodes = new Map(
    region.nodes.map((n) => [n.id, n.station + ' · ' + n.name]),
  );
  const units = { wind: 'MW', pv: 'kWp', storage: 'MW', svg: 'Mvar' };
  for (const [i, resource] of region.resources.entries()) {
    const [name, , node, capacity, source] = rows[i];
    assert.equal(name, resource.name);
    assert.equal(node, nodes.get(resource.node));
    const [power, energy] = capacity.replaceAll(',', '').split(' / ');
    assert.equal(power, resource.capacity + ' ' + units[resource.kind]);
    assert.equal(
      energy,
      resource.energy_mwh == null ? undefined : resource.energy_mwh + ' MWh',
    );
    assert.equal(source, resource.source);
  }
  await showPage('case-network');
  const branches =
    await evaluate(`[...Array.from(document.querySelectorAll('#case-network details > summary'))
    .find(title => title.textContent.startsWith('支路、主变与母联')).parentElement.querySelector('table').tBodies[0].rows]
    .map(row => [...row.cells].slice(0, 3).map(cell => cell.textContent))`);
  assert.deepEqual(
    branches,
    region.branches.map((b) => [b.name, nodes.get(b.start), nodes.get(b.end)]),
  );
}

async function checkDiagram(selector, nodes, edges) {
  const diagram = 'document.querySelector(' + JSON.stringify(selector) + ')';
  await until(() => evaluate('Boolean(' + diagram + '?.querySelector("svg"))'));
  assert.deepEqual(
    await evaluate(
      `[...${diagram}.querySelectorAll('svg [data-bus]')].map(node => node.dataset.bus)`,
    ),
    nodes,
  );
  assert.deepEqual(
    await evaluate(
      `[...${diagram}.querySelectorAll('svg [data-branch]')].map(node => [node.dataset.parent, node.dataset.child])`,
    ),
    edges,
  );
  assert.equal(
    await evaluate(`${diagram}.querySelectorAll('.sld-busbar').length`),
    nodes.length,
  );
  assert.equal(
    await evaluate(`${diagram}.querySelectorAll('.sld-connection').length`),
    edges.length,
  );
}

async function checkLocate(region) {
  const figure = `document.querySelector(${JSON.stringify('#case-network [aria-label="' + region.title + '接线单线图"]')}).closest('figure')`;
  await evaluate(`(() => {
    const select = ${figure}.querySelector('select');
    select.value = 'bus-0';
    select.dispatchEvent(new Event('change', {bubbles:true}));
  })()`);
  await evaluate(
    `[...${figure}.querySelectorAll('button')].find(b => b.textContent === '定位到接线明细').click()`,
  );
  assert.equal(
    await evaluate('document.activeElement.id'),
    'case-network-bus-' + region.nodes[0].id,
  );
}

async function checkTieEndpoint(region, tie) {
  const firstSide = tie.first_region === region.id;
  const endpoint = firstSide ? tie.first_node : tie.second_node;
  const diagram = '#case-network [aria-label="' + region.title + '接线单线图"]';
  const figure = `document.querySelector(${JSON.stringify(diagram)}).closest('figure')`;
  const index = region.nodes.findIndex((node) => node.id === endpoint);
  await evaluate(`(() => {
    const select = ${figure}.querySelector('select');
    select.value = 'bus-${index}';
    select.dispatchEvent(new Event('change', {bubbles:true}));
  })()`);
  await until(() =>
    evaluate(
      `${figure}.querySelector('p')?.textContent.includes(${JSON.stringify(tie.source)})`,
    ),
  );
}

try {
  await command('Page.enable');
  if (process.env.RESEARCH_API_URL) await routeApi(api);
  const catalog = (await read('')).cases;
  const numeric = catalog.find((row) => 'intervals' in row);
  if (numeric) {
    await openFromPicker(numeric);
    await showPage('case-network');
    await until(() =>
      evaluate("Boolean(document.querySelector('#case-network .sld-busbar'))"),
    );
  }
  const entries = catalog.filter((row) => !('intervals' in row));
  const cluster = entries.find((row) => row.regions.length > 1);
  assert.ok(
    cluster,
    'Install the network cases before running the browser check',
  );
  const saved = await read('/' + cluster.case_id);
  const members = saved.member_cases.map((pin) => {
    const row = entries.find((item) => item.case_id === pin.case_id);
    assert.equal(row?.input_sha256, pin.input_sha256);
    return row;
  });
  for (const [index, member] of members.entries()) {
    await openFromPicker(member);
    const region = saved.network.regions[index];
    await checkRegion(region);
    if (index === 0) {
      await checkLocate(region);
      await showPage('case-parameters');
      await evaluate(
        "[...document.querySelectorAll('#case-parameters details summary')].find(summary => summary.textContent === '原始资料与 SHA-256').click()",
      );
      await evaluate(
        "document.querySelector('#case-parameters img').scrollIntoView()",
      );
      await until(() =>
        evaluate(
          "document.querySelector('#case-parameters img')?.naturalWidth > 0",
        ),
      );
    }
  }
  await openFromPicker(cluster);
  await showPage('case-network');
  const overview = '#case-network [aria-label="集群接线总览"]';
  await checkDiagram(
    overview,
    saved.network.members,
    saved.network.ties.map((tie) => [tie.first_region, tie.second_region]),
  );
  const canvas = 'document.querySelector(' + JSON.stringify(overview) + ')';
  const drawnLabels = await evaluate(
    `[...${canvas}.querySelectorAll('svg text')].map(el => el.textContent)`,
  );
  for (const label of [
    ...saved.network.regions.map((r) => r.title),
    ...saved.network.ties.map((t) => t.name),
  ]) {
    assert.ok(drawnLabels.includes(label), label);
  }
  const box = () =>
    evaluate(`${canvas}.querySelector('svg').getAttribute('viewBox')`);
  const fitted = await box();
  await evaluate(
    `${canvas}.closest('figure').querySelector('[aria-label="放大单线图"]').click()`,
  );
  await until(async () => (await box()) !== fitted);
  await evaluate(
    `${canvas}.closest('figure').querySelector('[aria-label="适应单线图视图"]').click()`,
  );
  await until(async () => (await box()) === fitted);
  for (const tie of saved.network.ties) {
    assert.ok(
      await evaluate(
        "document.querySelector('#case-network').textContent.includes(" +
          JSON.stringify(tie.source) +
          ')',
      ),
    );
  }
  for (const [index, region] of saved.network.regions.entries()) {
    await evaluate(`(() => {
      const select = document.querySelector('[aria-labelledby="case-context"] select');
      select.value = '${index}';
      select.dispatchEvent(new Event('change', {bubbles:true}));
    })()`);
    await checkRegion(region);
    for (const tie of saved.network.ties) {
      if ([tie.first_region, tie.second_region].includes(region.id)) {
        await checkTieEndpoint(region, tie);
      }
    }
  }
  await showPage('case-parameters');
  assert.equal(
    await evaluate("document.querySelector('#case-member-source').open"),
    false,
  );
  await evaluate(
    "document.querySelector('#case-member-source summary').click()",
  );
  await evaluate(
    "document.querySelector('#case-member-source button').click()",
  );
  await until(() =>
    evaluate(
      "document.querySelector('#case-context')?.textContent === " +
        JSON.stringify(members.at(-1).title),
    ),
  );
  console.log(
    'Verified the saved cluster and all ' +
      members.length +
      ' members through the ordinary case picker.',
  );
} finally {
  await close();
}

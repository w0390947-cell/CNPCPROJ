/** Run with the same browser and local frontend as research-workspace.mjs. Read-only. */
import assert from 'node:assert/strict';
import {
  close,
  command,
  evaluate,
  frontend,
  until,
} from './browser-session.mjs';

async function visit(path) {
  const target = new URL(path, frontend);
  const aliasTargets = {
    '/single-microgrid': '/single-optimization',
    '/patent2': '/cluster-coordination',
  };
  const expected = aliasTargets[target.pathname] ?? target.pathname;
  await command('Page.navigate', { url: target.href });
  await until(() =>
    evaluate(
      `location.pathname === ${JSON.stringify(expected)} &&
        location.search === ${JSON.stringify(target.search)} &&
        document.readyState === 'complete' &&
        !!document.querySelector('.workspace[aria-label]')`,
    ),
  );
  assert.equal(
    await evaluate("document.querySelector('.workspace h1')"),
    null,
    path,
  );
  assert.equal(
    await evaluate("document.querySelector('.topbar h1')?.textContent"),
    '多层级微电网集群控制系统仿真平台',
    path,
  );
}
async function appearance() {
  return evaluate(`(() => {
    const bg = selector => getComputedStyle(document.querySelector(selector)).backgroundColor;
    const body = getComputedStyle(document.body);
    return {
      canvas: bg('.control-room'),
      toolbar: bg('.topbar'),
      sidebar: bg('.sidebar'),
      selected: document.querySelector('.sidebar [aria-current]')
        ? bg('.sidebar [aria-current]') : null,
      text: getComputedStyle(document.querySelector('.workspace')).color,
      font: body.fontFamily,
      fontSize: parseFloat(body.fontSize),
      lineHeight: parseFloat(body.lineHeight),
    };
  })()`);
}

async function waitForCaseEditor() {
  await until(() =>
    evaluate(
      "location.pathname === '/research' && document.body?.innerText.includes('算例目录')",
    ),
  );
}

try {
  for (const width of [1280, 1440, 390]) {
    await command('Emulation.setDeviceMetricsOverride', {
      width,
      height: 900,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await visit('/single-microgrid');
    const reference = await appearance();
    assert.ok(reference.fontSize >= 16, width);
    assert.ok(reference.lineHeight / reference.fontSize >= 1.5, width);
    for (const path of [
      '/patent2',
      '/single-optimization',
      '/cluster-coordination',
      '/settings',
      '/research?scenario=single_microgrid',
    ]) {
      await visit(path);
      assert.deepEqual(
        await appearance(),
        reference,
        path,
      );
      assert.ok(
        await evaluate(
          'document.documentElement.scrollWidth <= document.documentElement.clientWidth',
        ),
        path,
      );
    }
    assert.equal(
      await evaluate("document.querySelector('.workspace header a').pathname"),
      '/single-optimization',
    );
    assert.equal(
      await evaluate(
        "document.querySelector('.sidebar [aria-current]').textContent.trim()",
      ),
      '编辑研发算例',
    );
    assert.equal(
      await evaluate(
        "document.querySelector('nav[aria-label=算例分区] button[aria-current=page]')?.textContent.trim()",
      ),
      '算例目录',
    );
    await visit('/research');
    await waitForCaseEditor();
    assert.equal(await evaluate('location.search'), '');
    assert.equal(
      await evaluate("document.querySelector('.workspace header a')"),
      null,
    );
    assert.equal(
      await evaluate(
        "document.querySelector('.sidebar [aria-current]').textContent.trim()",
      ),
      '编辑研发算例',
    );
    assert.equal(
      await evaluate("!!document.querySelector('#case-context')"),
      false,
    );

    await visit('/cluster-coordination');
    await evaluate("document.querySelector('.config-button').click()");
    await until(() => evaluate("!!document.querySelector('[role=dialog]')"));
    assert.equal(
      await evaluate("getComputedStyle(document.querySelector('[role=dialog]')).backgroundColor"),
      reference.toolbar,
    );
  }
  for (const [path, label, scenario] of [
    ['/single-optimization', '单微网优化', 'single_microgrid'],
    ['/cluster-coordination', '集群协调', 'cluster_coordination'],
  ]) {
    const query = new URLSearchParams({ scenario });
    await visit('/research?' + query);
    await waitForCaseEditor();
    assert.equal(
      await evaluate("!!document.querySelector('#case-context')"),
      false,
    );
    assert.equal(
      await evaluate(
        "document.querySelector('.workspace header a').textContent.trim()",
      ),
      '返回' + label,
    );
    await evaluate("document.querySelector('.workspace header a').click()");
    await until(() =>
      evaluate('location.pathname === ' + JSON.stringify(path)),
    );
  }
  console.log(
    'Workspace titles, themes, research navigation and portal controls verified.',
  );
} finally {
  await close();
}

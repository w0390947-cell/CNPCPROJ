import assert from 'node:assert/strict';
import { close, command, evaluate, frontend, until } from './browser-session.mjs';

const privateNames = /山城|延安|化子坪|榆树|油鲍|化镰|旦榆|西榆|shancheng|yan['’ -]?an|huaziping|yushu|hualian/i;
try {
  for (const route of ['/', '/single-optimization', '/patent2', '/single-microgrid', '/cluster-coordination', '/research']) {
    await command('Page.navigate', { url: frontend + route });
    const expected = route === '/patent2' ? '/cluster-coordination' :
      ['/', '/single-microgrid'].includes(route) ? '/single-optimization' : route;
    await until(() => evaluate(
      'location.pathname === ' + JSON.stringify(expected) +
      ' && document.readyState === "complete" && !!document.querySelector("h1") && !!document.querySelector("nav")',
    ));
    assert.doesNotMatch(await evaluate('document.body.innerHTML'), privateNames, route);
    console.log(route, 'passed');
  }
} finally {
  await close();
}

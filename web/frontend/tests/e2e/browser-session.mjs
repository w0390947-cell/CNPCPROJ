import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';

const debuggerUrl = process.env.RESEARCH_CHROME_URL;
if (!debuggerUrl)
  throw Error('Set RESEARCH_CHROME_URL to the test browser debugging origin.');
export const frontend = process.env.RESEARCH_WEB_URL ?? 'http://localhost:3000';
const tab = await (
  await fetch(debuggerUrl + '/json/new?about:blank', { method: 'PUT' })
).json();
const socket = new WebSocket(tab.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener('open', resolve, { once: true });
  socket.addEventListener('error', reject, { once: true });
});
let sequence = 0;
const pending = new Map();
socket.addEventListener('message', ({ data }) => {
  const message = JSON.parse(data);
  const handler = pending.get(message.id);
  if (handler) {
    pending.delete(message.id);
    handler(message);
  }
});
export async function command(method, params = {}) {
  const id = ++sequence;
  const answer = new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(Error('Chrome timed out: ' + method));
    }, 30000);
    pending.set(id, (m) => {
      clearTimeout(timer);
      if (m.error) reject(Error(m.error.message));
      else resolve(m.result);
    });
  });
  socket.send(JSON.stringify({ method, params, id }));
  return answer;
}
export async function evaluate(expression) {
  const r = await command('Runtime.evaluate', {
    expression,
    returnByValue: true,
  });
  assert.ok(
    !r.exceptionDetails,
    r.exceptionDetails?.exception?.description ?? r.exceptionDetails?.text,
  );
  return r.result.value;
}
export function routeApi(origin) {
  return command('Page.addScriptToEvaluateOnNewDocument', {
    source: `(() => {
      const localFetch = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const url = new URL(input instanceof Request ? input.url : input, location.href);
        return url.pathname.startsWith('/api/')
          ? localFetch(${JSON.stringify(origin)} + url.pathname + url.search, init)
          : localFetch(input, init);
      };
    })();`,
  });
}
export async function until(fn, seconds = 90) {
  const end = Date.now() + seconds * 1000;
  while (Date.now() < end) {
    const value = await fn();
    if (value) return value;
    await delay(250);
  }
  throw Error(
    'Timed out: ' + (await evaluate('document.body.innerText.slice(0,600)')),
  );
}
export async function close() {
  socket.close();
  await fetch(debuggerUrl + '/json/close/' + tab.id);
}

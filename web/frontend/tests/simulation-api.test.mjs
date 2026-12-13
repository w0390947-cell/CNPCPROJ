import test from 'node:test';
import assert from 'node:assert/strict';
import {
  getHealth,
  getSimulation,
  getSimulationResult,
  createSimulation,
  waitForSimulation,
  SimulationCancelledError,
} from '../lib/simulation-api.ts';
import { httpOperations } from '../shared/api/generated/http-operations.ts';
import { readResearchResponse } from '../shared/api/research-transport.ts';

const status = (state = 'running') => ({
  simulation_id: 'job-1',
  name: 'Test simulation',
  state,
  created_at: '2026-12-09T00:00:00+00:00',
  updated_at: '2026-12-09T00:01:00+00:00',
});

const recordedResult = () => ({
    metadata: {
      schema_version: '4.0.0',
      generated_at: '2026-12-09T00:00:00+00:00',
      scenario_type: 'single_microgrid',
      region: 'SC',
      steps: 4,
      dt_hours: 0.25,
      formulation: 'misocp',
    },
    request: {
      region: 'SC', steps: 4, storage_enabled: true, admm_max_iterations: 220,
      events: [], solver: { time_limit_seconds: 60 },
    },
    executive_summary: {
      overall_passed: false, headline: '执行待核', optimized_economic_cost_cny: null,
      optimized_peak_import_mw: null, total_active_loss_mwh: null, minimum_power_factor: null,
      minimum_voltage_pu: null, maximum_voltage_pu: null,
    },
    topology_nodes: [], topology_edges: [], validation_items: [], timeseries: [],
    comparison: {}, solver: {}, cluster_timeseries: [], admm_history: [], communication: null,
});

test('the result endpoint uses the generated dashboard contract', async (t) => {
  const result = recordedResult();
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.match(url, /\/api\/simulations\/job-1\/result$/);
    assert.equal(options.method, 'GET');
    return new Response(JSON.stringify(result));
  });
  assert.deepEqual(await getSimulationResult('job-1'), result);
  delete result.request.solver.time_limit_seconds;
  await assert.rejects(() => getSimulationResult('job-1'), /\$\.request\.solver/);
});

test('new cluster tasks normalize old grids without changing other scenarios or the source configuration', async (t) => {
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.match(url, /\/api\/simulations$/);
    assert.equal(options.method, 'POST');
    requests.push(JSON.parse(options.body));
    return new Response(JSON.stringify(status('queued')));
  });
  for (const scenario of [
    'cluster_coordination',
    'single_microgrid',
  ]) {
    for (const steps of [4, 8, 24, 96, 48]) {
      const configuration = Object.freeze({
        region: 'SC',
        steps,
        storageEnabled: true,
      });
      await createSimulation(scenario, configuration);
      const request = requests.at(-1);
      const expected = scenario === 'cluster_coordination' ? 96 : steps;
      assert.equal(request.steps, expected);
      assert.equal(request.name, `SC ${expected}点${scenario}网页仿真`);
      assert.equal(configuration.steps, steps);
      assert.equal(request.solver.quality_policy, 'quality-first-v1');
      assert.equal(request.solver.time_limit_seconds, undefined);
      assert.equal(request.admm_max_iterations, undefined);
      assert.ok(Object.keys(request).every(key => !key.startsWith('communication_')));
    }
  }
});

test('research updates use the generated PUT operation and preserve revision checks', async (t) => {
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.match(url, /\/api\/research\/cases\/case%2Ftest\?expected_revision=rev%2F1$/);
    assert.equal(options.method, 'PUT');
    assert.equal(options.body, '{"title":"Case"}');
    return new Response('{"detail":"revision mismatch"}', { status: 409 });
  });
  await assert.rejects(
    readResearchResponse(
      httpOperations.update_case('case/test'),
      '{"title":"Case"}',
      undefined,
      '?expected_revision=rev%2F1',
    ),
    /revision mismatch/,
  );
});

for (const transport of ['stream', 'poll']) {
  test(`${transport} transports restored rolling counts and terminal evidence unchanged`, async (t) => {
    const initial = {
      ...status(),
      rolling: {
        current_window: 2, completed_windows: 1, total_windows: 3,
        start_minute: 15, end_minute: 30, total_minutes: 45, phase: 'executing',
      },
    };
    const update = {
      ...initial,
      rolling: { ...initial.rolling, completed_windows: 2 },
    };
    const terminal = { ...update, state: 'succeeded', result_available: true };
    class Socket {
      constructor() {
        queueMicrotask(() => {
          if (transport === 'poll') this.onerror();
          else {
            this.onmessage({ data: JSON.stringify(update) });
            this.onmessage({ data: JSON.stringify(terminal) });
          }
        });
      }
      close() {}
    }
    const originalSocket = globalThis.WebSocket;
    globalThis.WebSocket = Socket;
    t.after(() => {
      globalThis.WebSocket = originalSocket;
    });
    const queued = [update, terminal];
    const result = recordedResult();
    t.mock.method(
      globalThis,
      'fetch',
      async (url) =>
        new Response(
          JSON.stringify(
            String(url).endsWith('/result')
              ? result
              : queued.shift(),
          ),
        ),
    );
    const received = [];
    assert.deepEqual(
      await waitForSimulation(initial, (s) => received.push(s), 1),
      result,
    );
    assert.deepEqual(received, [initial, update, terminal]);
  });
}

test('non-JSON and structured API failures preserve usable error details', async (t) => {
  t.mock.method(
    globalThis,
    'fetch',
    async () => new Response('service unavailable', { status: 503 }),
  );
  await assert.rejects(getHealth(), /503: service unavailable/);
  t.mock.method(
    globalThis,
    'fetch',
    async () =>
      new Response(JSON.stringify({ detail: [{ msg: 'invalid steps' }] }), {
        status: 422,
      }),
  );
  await assert.rejects(getHealth(), /invalid steps/);
});

test('already-completed job fetches result without opening a status socket', async (t) => {
  const result = recordedResult();
  t.mock.method(
    globalThis,
    'fetch',
    async () => new Response(JSON.stringify(result)),
  );
  t.mock.method(globalThis, 'WebSocket', () => {
    throw new Error('must not create socket');
  });
  assert.deepEqual(await waitForSimulation(status('succeeded'), () => {}), result);
});

test('complete result download has the archive deadline and can be aborted on navigation', async (t) => {
  const controller = new AbortController();
  const timeout = t.mock.method(AbortSignal, 'timeout', () => new AbortController().signal);
  t.mock.method(globalThis, 'fetch', (_url, { signal }) => {
    assert.deepEqual(timeout.mock.calls.map(({ arguments: [ms] }) => ms), [90_000]);
    return new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), { once: true });
      controller.abort();
    });
  });
  await assert.rejects(
    waitForSimulation(status('succeeded'), () => {}, 1, controller.signal),
    { name: 'AbortError' },
  );
});

test('already-cancelled job has explicit cancellation semantics', async () => {
  await assert.rejects(
    waitForSimulation(status('cancelled'), () => {}),
    SimulationCancelledError,
  );
});

for (const [description, payload] of [
  ['invalid JSON', 'invalid JSON'],
  ['JSON null', 'null'],
  ['incomplete status', JSON.stringify({ simulation_id: 'job-1', state: 'succeeded' })],
]) {
  test(`${description} in the stream falls back to polling and closes the old socket`, async (t) => {
    let closed = false;
    class BrokenSocket {
      constructor() {
        queueMicrotask(() => this.onmessage({ data: payload }));
      }
      close() {
        closed = true;
      }
    }
    const originalSocket = globalThis.WebSocket;
    globalThis.WebSocket = BrokenSocket;
    t.after(() => {
      globalThis.WebSocket = originalSocket;
    });
    let polled = 0;
    const result = recordedResult();
    t.mock.method(globalThis, 'fetch', async (url) => {
      if (String(url).endsWith('/result')) {
        return new Response(JSON.stringify(result));
      }
      polled++;
      return new Response(JSON.stringify(status('succeeded')));
    });
    const states = [];
    assert.deepEqual(
      await waitForSimulation(status(), (s) => states.push(s.state), 1),
      result,
    );
    assert.equal(closed, true);
    assert.deepEqual(states, ['running', 'succeeded']);
    assert.equal(polled, 1);
  });
}

test('HTTP status lookup rejects a result without the recorded task fields', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify({ state: 'succeeded' })));
  await assert.rejects(getSimulation('job-1'), /响应数据不符合契约/);
});

test('aborting a subscription closes socket but does not cancel server job', async (t) => {
  let closed = false;
  const controller = new AbortController();
  class QuietSocket {
    constructor() {
      queueMicrotask(() => controller.abort());
    }
    close() {
      closed = true;
    }
  }
  const originalSocket = globalThis.WebSocket;
  globalThis.WebSocket = QuietSocket;
  t.after(() => {
    globalThis.WebSocket = originalSocket;
  });
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    calls.push(url);
    return new Response('{}');
  });
  await assert.rejects(
    waitForSimulation(status(), () => {}, 1, controller.signal),
    { name: 'AbortError' },
  );
  assert.equal(closed, true);
  assert.deepEqual(calls, []);
});

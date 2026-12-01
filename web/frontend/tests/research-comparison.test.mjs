import test from 'node:test';
import assert from 'node:assert/strict';
import { sameRequest } from '../features/research-lab/comparison.ts';

test('evidence verifies all request fields regardless of serialized key order', () => {
  const request = { name: 'A', events: [], solver: { time_limit_seconds: 2 } };
  const { solver, name, events } = request;
  assert.equal(sameRequest(request, { ...request, disturbance: null, regional_plan_workers: null }), true);
  assert.equal(sameRequest(request, { ...request, disturbance: { seed: 12 } }), false);
  assert.equal(sameRequest(request, { solver, name, events }), true);
  assert.equal(sameRequest(request, { ...request, sample_step_seconds: 1 }), true);
  assert.equal(sameRequest(request, { ...request, sample_step_seconds: 10 }), false);
  assert.equal(
    sameRequest(request, { solver, name, events: [{ start: 2 }] }),
    false,
  );
});

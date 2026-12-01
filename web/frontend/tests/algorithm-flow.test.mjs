import assert from 'node:assert/strict';
import test from 'node:test';
import {
  formatElapsed,
  mergeTrace,
  traceAt,
  visibleTrace,
} from '../features/algorithm-flow/model.ts';

const event = (sequence, fields, elapsed = sequence * 100) => ({
  version: 'algorithm-trace-v1',
  sequence,
  elapsed_ms: elapsed,
  ...fields,
});

test('replay keeps concurrent spans and highlights only a recorded handoff', () => {
  const events = [
    event(1, { kind: 'start', node: 'scip', operation_id: 1 }),
    event(2, { kind: 'start', node: 'scip', operation_id: 2 }),
    event(3, {
      kind: 'transfer',
      source: 'misocp',
      target: 'scip',
      data: 'optimization_model',
    }),
    event(4, {
      kind: 'finish',
      node: 'scip',
      operation_id: 1,
      outcome: 'returned',
    }),
    event(5, {
      kind: 'finish',
      node: 'scip',
      operation_id: 2,
      outcome: 'error',
    }),
  ];
  assert.equal(traceAt(events, 2).transfer, undefined);
  assert.deepEqual(traceAt(events, 4).states.get('scip'), {
    running: 1,
    result: 'returned',
  });
  assert.equal(traceAt(events, 4).transfer.sequence, 3);
  assert.deepEqual(traceAt(events, 5).states.get('scip'), {
    running: 0,
    result: 'error',
  });
  assert.equal(formatElapsed(3601025), '1:00:01.025');
});

test('pages are ordered within a stream and a retry cannot mix attempts', () => {
  const first = event(1, { kind: 'start', node: 'baseline', operation_id: 1 });
  const later = event(2, { kind: 'start', node: 'scip', operation_id: 2 });
  const a = { stream: 'a', cursor: 1, more: true, events: [first] };
  const b = { stream: 'a', cursor: 2, more: false, events: [later] };
  assert.deepEqual(mergeTrace(a, b).events, [first, later]);
  assert.throws(() => mergeTrace(a, { ...b, events: [first] }), /顺序/);
  assert.throws(
    () => mergeTrace(a, { ...b, events: [{ ...later, elapsed_ms: 30 }] }),
    /时间/,
  );
  assert.deepEqual(mergeTrace(a, { ...a, stream: 'b' }).events, [first]);
});

test('archived replay hides the retired baseline and its solver calls', () => {
  const events = [
    event(1, { kind: 'start', node: 'inputs', operation_id: 1 }),
    event(2, { kind: 'start', node: 'baseline', operation_id: 2 }),
    event(3, { kind: 'transfer', source: 'baseline', target: 'misocp', data: 'model_inputs' }),
    event(4, { kind: 'start', node: 'scip', operation_id: 3 }),
    event(5, { kind: 'finish', node: 'scip', operation_id: 3, outcome: 'returned' }),
    event(6, { kind: 'finish', node: 'baseline', operation_id: 2, outcome: 'returned' }),
    event(7, { kind: 'start', node: 'reference', operation_id: 4 }),
    event(8, { kind: 'start', node: 'scip', operation_id: 5 }),
  ];
  assert.deepEqual(visibleTrace(events).map((item) => item.sequence), [1, 7, 8]);
  assert.deepEqual(visibleTrace(events.slice(0, 5)).map((item) => item.sequence), [1]);
});

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { validate } from '../shared/api/schema.ts';

const schema = JSON.parse(
  readFileSync(new URL('../shared/api/generated/job-status.schema.json', import.meta.url)),
);

test('research job status validates the retained rolling evidence', () => {
  const status = {
    simulation_id: 'a'.repeat(32),
    name: 'Scheduled run',
    state: 'running',
    created_at: '2026-11-29T08:00:00Z',
    updated_at: '2026-11-29T08:01:00Z',
    rolling: {
      current_window: 1,
      completed_windows: 0,
      total_windows: 4,
      start_minute: 0,
      end_minute: 15,
      total_minutes: 60,
      phase: 'executing',
    },
  };
  validate(status, schema);
  validate({ ...status, state: 'succeeded', rolling: null }, schema);
  assert.throws(() => validate({ ...status, state: 'unknown' }, schema));
  assert.throws(() => validate({
    ...status,
    rolling: { ...status.rolling, completed_windows: '0' },
  }, schema));
});

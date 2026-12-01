import test from 'node:test';
import assert from 'node:assert/strict';
import {
  clockLabel, referencePeriod, numberLabel,
  profileFrames,
} from '../lib/simulation-presentation.ts';

const sample = (hour, wind = 4, pv = 2) => ({
  time_hour: hour, load_mw: 9, p_grid_optimized_mw: 3,
  wind_used_mw: wind, pv_used_mw: pv, storage_charge_mw: 1,
  storage_discharge_mw: 0, svg_q_mvar: 1.5,
});
const result = { timeseries: [sample(0), sample(.25, 2, 3)], cluster_timeseries: [] };

test('no result means no invented numbers, curve, or passing verdict', () => {
  assert.deepEqual(profileFrames(null), []);
  for (const value of [null, undefined, NaN, Infinity, -Infinity]) assert.equal(numberLabel(value), '—');
  assert.equal(numberLabel(0), '0.00');
  assert.equal(numberLabel(-1.2), '-1.20');
});

test('quarter-hour and final-point labels preserve actual timestamps', () => {
  assert.equal(clockLabel(15), '00:15');
  assert.equal(clockLabel(1425), '23:45');
  assert.deepEqual(profileFrames(result).map(p => p.time), ['00:00', '00:15']);
});

test('wind and PV remain separate; storage discharge and capacitive Q are positive', () => {
  const [frame] = profileFrames(result);
  assert.equal(frame.wind, 4); assert.equal(frame.pv, 2);
  assert.equal(frame.renewable, 6); assert.equal(frame.storage, -1); assert.equal(frame.svg, 1.5);
});

test('simulation minutes select the recorded reference period, including the closing minute', () => {
  const points = [8, 8.25, 8.75].map(time_hour => ({ time_hour }));
  const period = minute => referencePeriod(points, 0.25, minute);
  assert.deepEqual(period(0), { end: 60, time: '08:00', index: 0 });
  assert.equal(period(14).index, 0);
  assert.deepEqual(period(15), { end: 60, time: '08:15', index: 1 });
  assert.equal(period(30).index, -1);
  assert.equal(period(60).index, 2);
  assert.equal(period(61).index, -1);
  assert.deepEqual(referencePeriod([], 0.25, 0), { end: 0, time: '', index: -1 });
});

test('cluster power does not acquire made-up per-device values', () => {
  const combined = { ...result, cluster_timeseries: [{ time_hour: .5, aggregate_import_mw: 8,
    aggregate_load_mw: 20, aggregate_renewable_mw: 12 }] };
  assert.equal(profileFrames(combined)[0].import, 8);
  assert.equal(profileFrames(combined)[0].pv, null);
  assert.equal(profileFrames(combined, true)[0].pv, 2);
});

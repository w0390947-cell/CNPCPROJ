import assert from 'node:assert/strict';
import test from 'node:test';
import {
  curveCsv,
  readCurveSamples,
  sampleCount,
  validateSample,
} from '../features/research-lab/curve-samples.ts';

test('reads existing quoted CSV in its original signed time grid', () => {
  const csv =
    '\uFEFF"minute","value"\r\n"0","-1.25"\r\n"15","0"\r\n"30","1e-3"\r\n"45","2"\r\n';
  const samples = readCurveSamples(csv, 15, sampleCount(60, 15));
  assert.deepEqual(samples, [-1.25, 0, 0.001, 2]);
  assert.equal(
    curveCsv(samples, 15),
    'minute,value\n0,-1.25\n15,0\n30,0.001\n45,2',
  );
  assert.equal(validateSample(samples[0]), '');
  assert.match(validateSample(samples[0], 0), /大于或等于/);
  assert.match(validateSample(10.1, 0, 10), /上限/);
});

test('round-trips a full day of minute intervals without a closing sample', () => {
  const count = sampleCount(1440, 1);
  assert.equal(count, 1440);
  const samples = Array.from({ length: count }, (_, i) => i / 1000);
  const csv = curveCsv(samples, 1);
  assert.deepEqual(readCurveSamples(csv, 1, count), samples);
  assert.throws(() => readCurveSamples(csv + '\n1440,0', 1, count), /区间数/);
});

test('rejects inconsistent sampling and invalid values', () => {
  assert.equal(sampleCount(75, 30), 0);
  assert.throws(
    () => readCurveSamples('minute,value\n0,1\n14,4', 15, 2),
    /15 分钟/,
  );
  assert.throws(
    () => readCurveSamples('minute,value\n0,1\n15,Infinity', 15, 2),
    /功率无效/,
  );
});

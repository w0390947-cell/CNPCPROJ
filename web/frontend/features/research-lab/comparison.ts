import type { Draft, RunInput } from './client';

function fields(a: unknown, b: unknown, path: string, found: string[]) {
  if (Object.is(a, b)) return;
  if (
    a !== null &&
    b !== null &&
    typeof a === 'object' &&
    typeof b === 'object' &&
    Array.isArray(a) === Array.isArray(b)
  ) {
    const left = a as Record<string, unknown>,
      right = b as Record<string, unknown>;
    for (const k of new Set([...Object.keys(left), ...Object.keys(right)]))
      fields(left[k], right[k], path + '.' + k, found);
  } else found.push(path);
}
export function changedFields(source: Draft, current: Draft) {
  const changes: string[] = [];
  fields(source, current, 'case', changes);
  return changes;
}
// Early recordings always used the one-second grid and omitted the field.
function comparableRequest(request: object) {
  const activeFields = Object.fromEntries(
    Object.entries(request).filter(([key]) => !key.startsWith('communication_')),
  );
  return { sample_step_seconds: 1, disturbance: null, regional_plan_workers: null, ...activeFields };
}
export function sameRequest(left: RunInput['request'], right: unknown) {
  const differences: string[] = [];
  if (!right || typeof right !== 'object') return false;
  fields(comparableRequest(left), comparableRequest(right), 'request', differences);
  return differences.length === 0;
}

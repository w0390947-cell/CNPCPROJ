import schema from './generated/job-status.schema.json' with { type: 'json' };
import type { JobStatus } from './generated/job-status';
import { validate } from './schema.ts';

export function readJobStatus(value: unknown): JobStatus {
  validate(value, schema);
  return value as JobStatus;
}

export function readJobStatuses(value: unknown): JobStatus[] {
  if (!Array.isArray(value)) throw new Error('任务目录格式不匹配');
  return value.map(readJobStatus);
}

import { API_BASE } from './origin.ts';
import type { HttpOperation } from './generated/http-operations.ts';

export async function readResearchResponse(
  operation: HttpOperation,
  body?: string,
  abort?: AbortSignal,
  query = '',
): Promise<unknown> {
  const timeout = AbortSignal.timeout(90000);
  const signal = abort ? AbortSignal.any([timeout, abort]) : timeout;
  const response = await fetch(
    `${API_BASE}${operation.path}${query}`,
    body === undefined
      ? { method: operation.method, cache: 'no-store', signal }
      : {
          method: operation.method,
          signal,
          headers: { 'Content-Type': 'application/json' },
          body,
        },
  );
  if (!response.ok) {
    const message = await response.text();
    let detail: unknown;
    try {
      detail = JSON.parse(message).detail;
    } catch {
      /* plain transport error */
    }
    throw new Error(
      typeof detail === 'string'
        ? detail
        : `HTTP ${response.status} · ${message.slice(0, 400)}`,
    );
  }
  return response.json();
}

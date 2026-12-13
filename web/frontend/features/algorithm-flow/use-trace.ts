import { useEffect, useRef, useState } from 'react';
import { getAlgorithmTrace } from '@/shared/api/simulation-client';
import type { AlgorithmTraceBatch } from '../../shared/api/generated/algorithm-trace';
import { mergeTrace } from './model';

type TraceState = {
  id: string;
  batch: AlgorithmTraceBatch | null;
  ready: boolean;
  error?: string;
};

export function useAlgorithmTrace(id: string | undefined, live: boolean) {
  const last = useRef<TraceState | null>(null);
  const [state, setState] = useState<TraceState | null>(null);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let batch = last.current?.id === id ? last.current.batch : null;
    function publish(ready: boolean, error?: string) {
      const next = { id: id!, batch, ready, error };
      last.current = next;
      setState(next);
    }
    async function poll() {
      try {
        const page = await getAlgorithmTrace(
          id!,
          batch?.cursor ?? 0,
          batch?.stream ?? null,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        if (
          !batch ||
          page.stream !== batch.stream ||
          page.cursor !== batch.cursor ||
          page.events.length ||
          batch.more !== page.more
        ) {
          batch = mergeTrace(batch, page);
        }
        if (batch !== last.current?.batch || last.current?.error || !live)
          publish(!page.more);
        if (page.more || live) timer = setTimeout(poll, page.more ? 0 : 350);
      } catch {
        if (controller.signal.aborted) return;
        publish(false, '读取算法过程记录失败。');
        if (live) timer = setTimeout(poll, 1500);
      }
    }
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [id, live, revision]);
  return {
    state: state?.id === id ? state : null,
    retry: () => setRevision((value) => value + 1),
  };
}

'use client';
import { useState, type ReactNode } from 'react';
import type { SimulationResult } from '@/shared/api/simulation-client';
import type { SingleInitialPreview } from '@/shared/api/generated/research-case';
import type { LiveCycle, LiveInitial } from '../../shared/api/simulation-live';
import { ConditionsNetwork } from './conditions-network';
import {
  initialConditionsFromRecord,
  recordedInitialConditions,
} from './initial-network-details';

export type InitialPreviewState = {
  data?: SingleInitialPreview;
  error?: string;
  loadBuses?: ReadonlySet<string>;
};

export function SingleInitialNetwork({
  result,
  current,
  firstCycle,
  preview,
  loadBuses,
  hasRun,
  topology,
}: {
  result?: SimulationResult | null;
  current?: LiveInitial;
  firstCycle?: LiveCycle;
  preview?: InitialPreviewState;
  loadBuses?: ReadonlySet<string>;
  hasRun: boolean;
  topology: ReactNode;
}) {
  const [preferPreview, setPreferPreview] = useState(false);
  const showPreview = !!preview && (!hasRun || preferPreview);
  const data = showPreview ? preview.data : undefined;
  const networkState = showPreview ? data : current;
  const evidence = showPreview
    ? data && initialConditionsFromRecord(data.initial_network)
    : recordedInitialConditions(current, result, firstCycle);
  let fallback = topology;
  if (showPreview) {
    fallback = preview.error ? (
      <p role="alert">初态预览加载失败。{preview.error}</p>
    ) : (
      <output>正在计算所选算例的初态预览。</output>
    );
  } else if (!current && !result) {
    fallback = (
      <p>
        {hasRun
          ? '本次运行尚未返回初态记录。'
          : '请选择仿真算例以查看初态预览。'}
      </p>
    );
  }
  return (
    <>
      {hasRun && preview && (
        <label>
          查看初态{' '}
          <select
            value={showPreview ? 'preview' : 'run'}
            onChange={(event) =>
              setPreferPreview(event.target.value === 'preview')
            }
          >
            <option value="run">本次运行采用的初态</option>
            <option value="preview">所选算例的初态预览</option>
          </select>
        </label>
      )}
      <ConditionsNetwork
        key={data ? `preview:${data.revision}` : 'run'}
        current={networkState}
        evidence={evidence}
        loadBuses={showPreview ? preview?.loadBuses : loadBuses}
        preview={showPreview}
        result={showPreview ? undefined : result}
        referenceDiagram={fallback}
      />
    </>
  );
}

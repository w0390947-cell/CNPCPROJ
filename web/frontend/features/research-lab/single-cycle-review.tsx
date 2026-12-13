import type { SimulationResult } from '@/shared/api/simulation-client';
import { EvidenceJson } from '@/shared/ui/evidence-json';
import panel from '@/shared/ui/result-panel.module.css';
import type { RunInput } from './client';
import { recipeForRun } from './run-input-view.ts';
import { SingleReplay } from './replay';

export function SingleCycleReview({
  result,
  input,
  minute,
  onSelect,
}: {
  result: SimulationResult;
  input?: RunInput;
  minute: number;
  onSelect: (minute: number) => void;
}) {
  const execution = result.single_execution?.unified;
  const steps = execution?.steps ?? [];
  const step = steps[minute - 1];
  const first = steps.find(
    (row) =>
      row.external_failure ||
      (row.tracking_committed !== false && row.step + 1 >= row.deadline_step && !row.tracking_certified),
  );
  const region = recipeForRun(input)?.regions.find(
    ({ region_id }) => region_id === result.single_execution?.region,
  );
  if (!execution || !steps.length) return <p>本次结果未记录执行周期采样。</p>;
  return (
    <section className={panel.assumptions} aria-label="执行周期复核">
      {first && (
        <button type="button" onClick={() => onSelect(first.step + 1)}>
          定位首个跟踪未获证或执行异常周期 {first.step + 1}
        </button>
      )}
      {step ? (
        <>
          <EvidenceJson
            label="该周期输入、命令、实测轨迹及判定原文"
            value={step}
          />
          {step.simulation?.network.length || region ? (
            <SingleReplay
              edges={result.topology_edges}
              region={region}
              step={step}
              domain={execution.domain}
            />
          ) : (
            <p>所选周期未记录秒级网络采样。</p>
          )}
        </>
      ) : (
        <p>选择一个已完成周期以查看采样与原文。</p>
      )}
    </section>
  );
}

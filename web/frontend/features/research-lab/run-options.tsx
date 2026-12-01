import type { SavedCase } from '@/shared/api/generated/research-case';
import { defaults } from '@/shared/lib/simulation-preferences';
import { NumberBox } from './network';
import type { RunOptions } from './client';
import type { ResearchScenario } from './navigation';

export type RunFormOptions = Omit<RunOptions, 'storage_enabled'>;

export function defaultRunFormOptions(
  selectedCase: SavedCase,
  scenario: ResearchScenario,
): RunFormOptions {
  return {
    name: selectedCase.title.slice(0, 80),
    region: selectedCase.regions[0],
    scenario_type: scenario,
    steps: selectedCase.intervals,
    sample_step_seconds: defaults.sample_step_seconds,
    solver: {
      formulation: 'misocp',
      time_limit_seconds: defaults.time_limit_seconds,
      ...(scenario === 'single_microgrid' && !selectedCase.operating_rules && { quality_policy: 'quality-first-v1' }),
    },
    admm_max_iterations: defaults.admm_max_iterations,
  };
}
export function RunOptionsForm({
  selectedCase,
  run,
  setRun,
}: {
  selectedCase: SavedCase;
  run: RunFormOptions;
  setRun: (r: RunFormOptions) => void;
}) {
  return (
    <>
      {(selectedCase.regions.length > 1 || !selectedCase.operating_rules) && <h3>计算配置</h3>}
      {selectedCase.regions.length > 1 && (
        <label>
          关注区域
          <select
            value={run.region}
            onChange={(e) => setRun({ ...run, region: e.target.value })}
          >
            {selectedCase.regions.map((region) => (
              <option key={region}>{region}</option>
            ))}
          </select>
        </label>
      )}
      {run.scenario_type === 'single_microgrid' && !selectedCase.operating_rules && (
        <>
          <label>
            <input
              type="checkbox"
              checked={!!run.target}
              onChange={(e) =>
                setRun({
                  ...run,
                  target: e.target.checked ? [1, 0] : undefined,
                  single_boundary: undefined,
                })
              }
            />
            指定外部 PCC 目标
          </label>
          {run.target && (
            <>
              <p>
                仿真根据全时域预测和秒级扰动幅度计算负荷范围与风光可用出力下界，再检验控制器能否接纳指定的
                PCC
                目标，并在保证时段内跟踪该目标。可在「共同条件」中核对本次采用的扰动边界。
              </p>
              <label htmlFor="research-受电目标">
                受电目标 MW
                <NumberBox
                  id="research-受电目标"
                  label="受电目标"
                  value={run.target[0]}
                  change={(v) =>
                    setRun({ ...run, target: [v, run.target?.[1] ?? 0] })
                  }
                />
              </label>
              <label htmlFor="research-无功目标">
                无功目标 Mvar
                <NumberBox
                  id="research-无功目标"
                  label="无功目标"
                  value={run.target[1]}
                  change={(v) =>
                    setRun({ ...run, target: [run.target?.[0] ?? 0, v] })
                  }
                />
              </label>
            </>
          )}
        </>
      )}
    </>
  );
}

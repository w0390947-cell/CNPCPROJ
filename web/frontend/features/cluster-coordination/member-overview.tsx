import { useMemo, useState } from 'react';
import { Zap } from 'lucide-react';
import type { SimulationResult } from '@/shared/api/simulation-client';
import type {
  ADMMHistoryPoint,
  ClusterTimeSeriesPoint,
} from '@/shared/api/generated/coordination';
import { SingleMicrogridTopology } from '@/features/network-topology';
import { regionDisplayName } from '@/shared/lib/region-presentation';
import { informationStatus, powerLabel } from './presentation';
import { recordedMemberTopology } from './recorded-members';
import styles from './style.module.css';

export function ClusterMemberOverview({
  result,
  regionIds,
  process,
  trace,
  slot,
  planPoint,
}: {
  result: SimulationResult | null;
  regionIds: string[];
  process: boolean;
  trace?: ADMMHistoryPoint['coordination'];
  slot: number;
  planPoint?: ClusterTimeSeriesPoint;
}) {
  const [selection, setSelection] = useState<string>();
  const region =
    selection && regionIds.includes(selection) ? selection : undefined;
  const topology = useMemo(
    () => (result && region ? recordedMemberTopology(result, region) : null),
    [result, region],
  );

  return (
    <section className={styles.memberOverview} aria-label="集群成员与 PCC 总览">
      <div className={styles.aggregate}>
        <Zap size={18} aria-hidden="true" />
        <span>{process ? '协调层' : '集群 PCC 计划受电'}</span>
        <b>
          {process ? 'ADMM' : powerLabel(planPoint?.aggregate_import_mw, 'MW')}
        </b>
      </div>
      {regionIds.length ? (
        <>
          <h4>成员微网 · {regionIds.length} 个区域</h4>
          <div className={styles.regions}>
            {regionIds.map((id) => {
              const entry = trace?.regions.find((row) => row.region === id);
              return (
                <article
                  className={styles.memberSummary}
                  key={id}
                  data-region={id}
                >
                  <h5>{regionDisplayName(id)}</h5>
                  {process && <p>{informationStatus(entry)}</p>}
                  <dl>
                    <dt>{process ? '协调器参考 P' : 'PCC 计划'}</dt>
                    <dd>
                      {powerLabel(
                        process
                          ? entry?.reference_p_mw[slot]
                          : planPoint?.regional_import_mw[id],
                        'MW',
                      )}
                    </dd>
                  </dl>
                  {!process && (
                    <button
                      type="button"
                      className={styles.memberButton}
                      aria-label={`查看 ${regionDisplayName(id)} 接线`}
                      aria-pressed={region === id}
                      onClick={() => setSelection(id)}
                    >
                      查看接线
                    </button>
                  )}
                </article>
              );
            })}
          </div>
          {!process && region && topology && (
            <section className={styles.memberNetwork} aria-label="成员微网接线">
              <h4>{regionDisplayName(region)} · 母线与支路</h4>
              <SingleMicrogridTopology key={region} result={topology} />
            </section>
          )}
        </>
      ) : (
        <p className={styles.note}>
          {result ? '该结果缺少成员记录。' : '运行后显示本次集群的成员与接线。'}
        </p>
      )}
    </section>
  );
}

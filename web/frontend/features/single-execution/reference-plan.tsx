import type { ReactNode } from 'react';
import type { SimulationPoint } from '@/shared/api/simulation-client';
import { clockLabel, numberLabel } from '@/lib/simulation-presentation';
import { RunReferencePlan } from '../../shared/ui/run-result-layout';
import styles from '../../shared/ui/result-panel.module.css';

export function SingleReferencePlan({
  point,
  hasPoints,
  chart,
  details,
}: {
  point?: SimulationPoint;
  hasPoints: boolean;
  chart: ReactNode;
  details?: ReactNode;
}) {
  return (
    <RunReferencePlan
      period={point && clockLabel(point.time_hour * 60)}
      hasPoints={hasPoints}
      metrics={[
        {
          label: '微网负荷',
          value: numberLabel(point?.load_mw),
          unit: 'MW',
          note: '当前计划时段总有功负荷',
        },
        {
          label: '新能源出力',
          value: numberLabel(point && point.wind_used_mw + point.pv_used_mw),
          unit: 'MW',
          note: '风电与光伏合计',
        },
        {
          label: 'PCC 受电',
          value: numberLabel(point?.p_grid_optimized_mw),
          unit: 'MW',
          note: '正值受电 · 负值倒送',
        },
      ]}
      chart={chart}
      details={
        <>
          {details}
          <dl
            className={`${styles.facts} ${styles.reactive}`}
            aria-label="当前计划时段无功"
          >
            <div>
              <dt>风电计划无功</dt>
              <dd>{numberLabel(point?.wind_q_mvar)} Mvar</dd>
            </div>
            <div>
              <dt>SVG 计划无功</dt>
              <dd>{numberLabel(point?.svg_q_mvar)} Mvar</dd>
            </div>
          </dl>
        </>
      }
    />
  );
}

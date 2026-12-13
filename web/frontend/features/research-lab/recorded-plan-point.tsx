import type { SimulationPoint } from '@/shared/api/simulation-client';

export function RecordedPlanPoint({ point }: { point?: SimulationPoint }) {
  if (!point) return null;
  return (
    <p aria-label="原始参考计划时点">
      {point.time_hour.toFixed(2)} h · PCC {point.p_grid_optimized_mw} MW · 电压{' '}
      {point.minimum_voltage_pu} 至 {point.maximum_voltage_pu} pu · 网损{' '}
      {point.active_loss_mw} MW
    </p>
  );
}

import type { SimulationResult } from './simulation-api';

export function numberLabel(value: number | null | undefined, digits = 2): string {
  return value == null || !Number.isFinite(value) ? '—' : value.toFixed(digits);
}

export function clockLabel(minute: number): string {
  const rounded = Math.max(0, Math.round(minute));
  return `${String(Math.floor(rounded / 60)).padStart(2, '0')}:${String(rounded % 60).padStart(2, '0')}`;
}

export type ProfileFrame = {
  time: string; minute: number;
  import: number | null; load: number | null; renewable: number | null;
  wind: number | null; pv: number | null; storage: number | null; svg: number | null;
  windQ: number | null;
};
export const emptyFrame: ProfileFrame = {
  time: '—', minute: 0, import: null, load: null, renewable: null,
  wind: null, windQ: null, pv: null, storage: null, svg: null,
};

/** Map elapsed simulation minutes to recorded planning intervals, including the final endpoint. */
export function referencePeriod(
  points: readonly { time_hour: number }[],
  dtHours: number,
  elapsed: number,
) {
  const origin = points[0]?.time_hour;
  if (origin == null || !(dtHours > 0)) return { end: 0, index: -1, time: '' };
  const offset = (hour: number) => Math.round((hour - origin) * 60);
  const end = offset(points[points.length - 1].time_hour + dtHours);
  const index = points.findLastIndex((p) => offset(p.time_hour) <= elapsed);
  const point = points[index];
  const covered = point && (elapsed < offset(point.time_hour + dtHours) || elapsed === end);
  return { end, index: covered ? index : -1, time: clockLabel(origin * 60 + elapsed) };
}

/** 原始计划点：不补造任何曲线，也不把风光总和当作光伏。 */
export function profileFrames(result: Pick<SimulationResult, 'cluster_timeseries' | 'timeseries'> | null, single = false): ProfileFrame[] {
  if (!result) return [];
  if (!single && result.cluster_timeseries.length) return result.cluster_timeseries.map(p => ({
    ...emptyFrame, time: clockLabel(p.time_hour * 60), minute: p.time_hour * 60,
    import: p.aggregate_import_mw, load: p.aggregate_load_mw, renewable: p.aggregate_renewable_mw,
  }));
  return result.timeseries.map(p => ({
    time: clockLabel(p.time_hour * 60), minute: p.time_hour * 60,
    import: p.p_grid_optimized_mw, load: p.load_mw, renewable: p.wind_used_mw + p.pv_used_mw,
    wind: p.wind_used_mw, pv: p.pv_used_mw,
    windQ: p.wind_q_mvar ?? null,
    storage: p.storage_discharge_mw - p.storage_charge_mw, svg: p.svg_q_mvar,
  }));
}

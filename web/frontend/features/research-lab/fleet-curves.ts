import type {
  InventoryRegion,
  SingleFleetProfile,
} from '@/shared/api/generated/research-case';
import {
  readCurveSamples,
  unitScale,
  validateSample,
  type CurveStep,
  type CurveUnit,
} from './curve-samples';

export const fleetCurveLabels = {
  wind: '风机可用有功',
  pv: '光伏可用有功',
  p_load_mw: '有功负荷',
  q_load_mvar: '无功负荷',
  purchase_price: '购电电价',
} as const;

export type FleetCurveKind = keyof typeof fleetCurveLabels;
export type FleetCurve = {
  id: string;
  name: string;
  bus?: { id: string; name: string };
  kind: FleetCurveKind;
  column: number;
  unit: 'MW' | 'Mvar' | 'CNY/MWh';
  values: number[];
  minimum?: number;
  maximum?: number;
};

export const profileCurveSource = '算例现有数据';

export function fleetCurves(
  profile: SingleFleetProfile,
  region: InventoryRegion,
): Record<FleetCurveKind, FleetCurve[]> {
  const nodes = new Map(region.nodes.map((node) => [node.id, node.name]));
  const resources = new Map(
    region.resources.map((resource) => [resource.id, resource]),
  );
  const buses = Array.isArray(profile.network.buses)
    ? profile.network.buses
    : [];
  function generation(kind: 'wind' | 'pv'): FleetCurve[] {
    return (profile[kind] ?? []).map((device, column) => {
      const resource = resources.get(device.id);
      return {
        id: device.id,
        name: resource?.name ?? device.id,
        bus: { id: device.bus, name: nodes.get(device.bus) ?? device.bus },
        kind,
        column,
        unit: 'MW',
        values: device.available_mw,
        minimum: 0,
        maximum: resource && resource.capacity / (kind === 'pv' ? 1000 : 1),
      };
    });
  }
  function load(kind: 'p_load_mw' | 'q_load_mvar'): FleetCurve[] {
    return buses.map((bus, column) => {
      const id =
        bus &&
        typeof bus === 'object' &&
        !Array.isArray(bus) &&
        typeof bus.bus_id === 'string'
          ? bus.bus_id
          : `母线 ${column + 1}`;
      return {
        id,
        name: nodes.get(id) ?? id,
        kind,
        column,
        unit: kind === 'p_load_mw' ? 'MW' : 'Mvar',
        values: profile[kind].map((row) => row[column]),
        minimum: kind === 'p_load_mw' ? 0 : undefined,
      };
    });
  }
  return {
    wind: generation('wind'),
    pv: generation('pv'),
    p_load_mw: load('p_load_mw'),
    q_load_mvar: load('q_load_mvar'),
    purchase_price: [
      {
        id: '购电电价',
        name: '购电电价',
        kind: 'purchase_price',
        column: 0,
        unit: 'CNY/MWh',
        values: profile.purchase_price,
        minimum: 0,
      },
    ],
  };
}

function sourceKey(curve: FleetCurve) {
  return `${fleetCurveLabels[curve.kind]} · ${curve.id}`;
}

export function fleetCurveSource(
  profile: SingleFleetProfile,
  curve: FleetCurve,
) {
  return profile.assumptions?.[sourceKey(curve)] ?? profileCurveSource;
}

export function fleetCurvePatch(
  profile: SingleFleetProfile,
  curve: FleetCurve,
  values: number[],
  source: string,
): Partial<SingleFleetProfile> {
  const { kind, column } = curve;
  const assumptions = { ...profile.assumptions };
  const key = sourceKey(curve);
  if (source === profileCurveSource) delete assumptions[key];
  else assumptions[key] = source;
  if (kind === 'purchase_price') return { purchase_price: values, assumptions };
  if (kind === 'p_load_mw' || kind === 'q_load_mvar') {
    return {
      [kind]: profile[kind].map((row, period) =>
        row.map((value, i) => (i === column ? values[period] : value)),
      ),
      assumptions,
    };
  }
  return {
    [kind]: (profile[kind] ?? []).map((row, i) =>
      i === column ? { ...row, available_mw: values } : row,
    ),
    assumptions,
  };
}

export function importFleetCurve(
  text: string,
  curve: FleetCurve,
  step: CurveStep,
  unit: CurveUnit,
): number[] {
  const duration = curve.values.length * 15;
  if (duration % step !== 0) throw Error('CSV 采样间隔须完整覆盖算例时域。');
  const label = fleetCurveLabels[curve.kind];
  const samples = readCurveSamples(text, step, duration / step, label).map(
    (value) => value / unitScale(unit),
  );
  for (const [i, sample] of samples.entries()) {
    const error = validateSample(sample, curve.minimum, undefined, label);
    if (error) throw Error(`CSV 第 ${i + 2} 行 · ${error}`);
  }
  return curve.values.map((_, period) => {
    const start = Math.floor((period * 15) / step);
    const points = samples.slice(start, start + Math.max(1, 15 / step));
    const value =
      points.length === 1
        ? points[0]
        : Math.min(
            Math.max(...points),
            points.reduce((total, sample) => total + sample, 0) / points.length,
          );
    const error = validateSample(value, curve.minimum, curve.maximum, label);
    if (error) throw Error(`第 ${period + 1} 个时段 · ${error}`);
    return value;
  });
}

import type {
  CurveFile,
  TariffCurve,
} from '@/shared/api/generated/research-case';

export const curveLabels = {
  load_p: '负荷有功',
  load_q: '负荷无功',
  wind_available: '风电可用有功',
  pv_available: '光伏可用有功',
} satisfies Record<CurveFile['quantity'], string>;

export const curveSteps = [1, 5, 15, 30, 60] as const;
export type CurveStep = (typeof curveSteps)[number];
export type CurveUnit = CurveFile['unit'] | NonNullable<TariffCurve['unit']>;
export type CurveQuantity = CurveFile['quantity'];

export function displayCurveUnit(unit: CurveUnit): string {
  return unit === 'CNY/MWh' ? '元/MWh' : unit;
}

export async function readCurveFile(file: File): Promise<string> {
  if (file.size > 120000) throw Error('单文件上限 120000 字节。');
  return new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(
    await file.arrayBuffer(),
  );
}

export function sampleCount(duration: number, step: CurveStep): number {
  return Number.isInteger(duration) &&
    duration >= 60 &&
    duration <= 1440 &&
    duration % step === 0
    ? duration / step
    : 0;
}

export function bindingUnit(
  quantity: CurveQuantity,
  kilo: boolean,
): CurveFile['unit'] {
  if (quantity === 'load_q') return kilo ? 'kvar' : 'Mvar';
  return kilo ? 'kW' : 'MW';
}

export function unitScale(unit: CurveUnit): number {
  return unit.startsWith('k') ? 1000 : 1;
}

export function sampleNumber(text: string): number {
  const literal = text.trim().replace(/(?<=\d)_(?=\d)/g, '');
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(literal))
    return NaN;
  return Number(literal);
}

export function readCurveSamples(
  csv: string,
  step: CurveStep,
  count: number,
  quantity = '功率',
): number[] {
  const input = csv.replace(/^\uFEFF+/, '');
  const rowPattern =
    /(?:"([^"]*)"|([^",\r\n]*)),(?:"([^"]*)"|([^",\r\n]*))(?:\r\n|\n|\r|$)/y;
  const readRow = () => {
    const match = rowPattern.exec(input);
    return match && [match[1] ?? match[2], match[3] ?? match[4]];
  };
  const header = readRow();
  if (header?.[0] !== 'minute' || header[1] !== 'value')
    throw Error('CSV 首行应为 minute,value。');
  const samples: number[] = [];
  for (let index = 0; index < count; index++) {
    const row = readRow();
    if (row?.[0].trim() !== String(index * step)) {
      throw Error(`CSV 第 ${index + 2} 行应对应第 ${index * step} 分钟。`);
    }
    const value = sampleNumber(row[1]);
    if (!Number.isFinite(value))
      throw Error(`CSV 第 ${index + 2} 行${quantity}无效。`);
    samples.push(value);
  }
  if (rowPattern.lastIndex !== input.length)
    throw Error('CSV 的采样区间数与当前算例时域不一致。');
  return samples;
}

export function curveCsv(values: readonly number[], step: CurveStep): string {
  return [
    'minute,value',
    ...values.map((value, index) => `${index * step},${value}`),
  ].join('\n');
}

export function validateSample(
  value: number,
  minimum?: number,
  maximum?: number,
  quantity = '功率',
): string {
  if (!Number.isFinite(value)) return `请输入有限的${quantity}值。`;
  if (minimum !== undefined && value < minimum)
    return `${quantity}须大于或等于 ${minimum}。`;
  if (maximum !== undefined && value > maximum)
    return `功率超过设备额定上限 ${maximum}。`;
  return '';
}

export function curveClockLabel(start: string, minutes: number): string {
  const clock = start.match(/T(\d{2}):(\d{2})/);
  if (!clock || Number(clock[1]) > 23 || Number(clock[2]) > 59)
    return `${minutes} min`;
  const total = Number(clock[1]) * 60 + Number(clock[2]) + Math.round(minutes);
  const hh = String(Math.floor(total / 60) % 24).padStart(2, '0');
  const mm = String(total % 60).padStart(2, '0');
  return `${total >= 1440 ? '次日 ' : ''}${hh}:${mm}`;
}

export function intervalLabel(
  index: number,
  step: CurveStep,
  start?: string,
): string {
  if (start)
    return `${curveClockLabel(start, index * step)}–${curveClockLabel(start, (index + 1) * step)}`;
  return `${index * step}–${(index + 1) * step} 分钟`;
}

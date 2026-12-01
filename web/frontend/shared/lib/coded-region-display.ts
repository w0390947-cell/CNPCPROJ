import {
  initialUnits,
  longestMatch,
  matches,
} from '../api/generated/public-matches';

const cache = new Map<string, string>();

/** Local drafts and imports can predate the public API. Match longest alias first. */
export function codedRegionText(text: string, region = ''): string {
  const cacheKey = region + '\0' + text;
  if (text.length < 160 && cache.has(cacheKey)) return cache.get(cacheKey)!;
  let out = '';
  for (let i = 0; i < text.length; i++) {
    let code: string | undefined;
    let end = i;
    const firstUnit = text[i].toLowerCase().charCodeAt(0);
    if (initialUnits.has(firstUnit)) {
      let first = 2166136261,
        second = 5381;
      for (let j = i; j < Math.min(i + longestMatch, text.length); j++) {
        const unit = text[j].toLowerCase().charCodeAt(0);
        first = Math.imul(first ^ unit, 16777619) >>> 0;
        second = (Math.imul(second, 33) ^ unit) >>> 0;
        const match = matches[first + ':' + second];
        if (match) {
          code = match;
          end = j;
        }
      }
    }
    out +=
      code === 'REGION_TBD' && (region === 'YA_B' || region === 'YA_C')
        ? region
        : (code ?? text[i]);
    i = end;
  }
  if (text.length < 160) {
    if (cache.size >= 8192) cache.clear();
    cache.set(cacheKey, out);
  }
  return out;
}

/** Map identifiers and references together. Frozen JSON strings are verified by the importer. */
export function codedRegionDisplay<T>(value: T, region = ''): T {
  if (typeof value === 'string') return codedRegionText(value, region) as T;
  if (!value || typeof value !== 'object') return value;
  if (Array.isArray(value)) {
    const next = value.map((item) => codedRegionDisplay(item, region));
    return (next.some((item, i) => item !== value[i]) ? next : value) as T;
  }
  const row = value as Record<string, unknown>;
  const local = row.region_id ?? row.region ?? row.name;
  if (local === 'YA_B' || local === 'YA_C' || local === 'SC') region = local;
  let changed = false;
  const keys = new Set<string>();
  const entries = Object.entries(value).map(([key, item]) => {
    const nextKey = codedRegionText(key, region);
    if (keys.has(nextKey))
      throw Error('代号转换后存在重复字段，请核对对象身份');
    keys.add(nextKey);
    // The embedded input file is an opaque replay artifact, not display text.
    const childRegion = ['SC', 'YA_B', 'YA_C'].includes(nextKey)
      ? nextKey
      : region;
    const next =
      key === 'input_snapshot_json' || key === 'case_source_json'
        ? item
        : codedRegionDisplay(item, childRegion);
    changed ||= nextKey !== key || next !== item;
    return [nextKey, next];
  });
  return changed ? (Object.fromEntries(entries) as T) : value;
}

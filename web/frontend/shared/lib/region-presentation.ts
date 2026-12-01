/** Stable presentation names for the synthetic regions used across Web features. */
export const REGION_DEFINITIONS = [
  {
    id: 'SC',
    displayName: 'SC',
  },
  {
    id: 'YA_B',
    displayName: 'YA_B',
  },
  {
    id: 'YA_C',
    displayName: 'YA_C',
  },
] as const;

export type RegionDefinition = (typeof REGION_DEFINITIONS)[number];
export type RegionCode = RegionDefinition['id'];

export function isPackagedRegion(code: string): code is RegionCode {
  return REGION_DEFINITIONS.some((region) => region.id === code);
}

/** Returns the raw code when a newer backend region is not registered yet. */
export function regionDisplayName(code: string): string {
  return (
    REGION_DEFINITIONS.find((region) => region.id === code)?.displayName ?? code
  );
}

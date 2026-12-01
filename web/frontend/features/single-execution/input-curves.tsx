import { useMemo } from 'react';
import {
  InputCurves,
  type InputCurvesProps,
} from '../../shared/ui/input-curves';
import { singleInputRegion } from '../../shared/lib/input-series';
import type {
  PlantInputs,
  UnifiedDomain,
} from '../../shared/api/generated/single-execution';
import type { LiveCycle } from '../../shared/api/simulation-live';
import { panelClassName } from '../../shared/ui/result-panel';
import styles from '../../shared/ui/result-panel.module.css';

export type SingleInputPlayback = Omit<
  InputCurvesProps,
  'regions' | 'panelClassName' | 'titleClassName'
> & {
  rows?: LiveCycle['row'][];
};

export function SingleInputCurves({
  domain,
  total,
  forecast,
  rows,
  region,
  ...playback
}: SingleInputPlayback & {
  domain?: UnifiedDomain;
  total: number;
  forecast?: PlantInputs | null;
  region?: string;
}) {
  const regions = useMemo(
    () =>
      domain ? [singleInputRegion(domain, total, forecast, rows, region)] : [],
    [domain, total, forecast, rows, region],
  );
  return (
    <InputCurves
      regions={regions}
      panelClassName={panelClassName}
      titleClassName={styles.title}
      {...playback}
    />
  );
}

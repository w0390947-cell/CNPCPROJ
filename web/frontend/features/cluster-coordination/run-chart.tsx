'use client';

import { EvidenceChart, type Curve } from '../../shared/ui/evidence-chart';

export function Chart({
  title,
  curves,
  minute,
  onSelect,
  markers = [],
}: {
  title: string;
  curves: Curve[];
  minute: number;
  onSelect: (minute: number) => void;
  markers?: number[];
}) {
  const count = Math.max(2, ...curves.map(({ values }) => values.length));
  return (
    <EvidenceChart
      title={title}
      controlLabel={`${title}，当前 ${minute} min，左右键切换分钟`}
      minutes={Array.from({ length: count }, (_, i) => i)}
      curves={curves}
      selected={minute}
      onSelect={onSelect}
      markers={markers.map((minute) => ({ minute }))}
    />
  );
}

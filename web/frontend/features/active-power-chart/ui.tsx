'use client';

import { useId, useMemo } from 'react';
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { TimeSeriesPoint } from '../../shared/api/generated/timeseries';
import { activePowerPoints, powerDetails, powerLabel } from './presentation';
import styles from './style.module.css';
import { ReferenceChartFrame } from '../../shared/ui/result-panel';

const series = [
  { label: '负荷', color: 'var(--plot-slate)', kind: 'line' },
  { label: 'PCC 受电', color: 'var(--plot-blue)', kind: 'line' },
  { label: '风电', color: 'var(--plot-green)', kind: 'area' },
  { label: '光伏', color: 'var(--plot-orange)', kind: 'area' },
  { label: '储能放电', color: 'var(--plot-purple)', kind: 'area' },
  { label: '储能充电（零轴下方）', color: 'var(--plot-red)', kind: 'area' },
] as const;

export function ActivePowerChart({
  points,
  mounted,
  running,
  emptyLabel,
  selectedIndex,
}: {
  points: readonly TimeSeriesPoint[];
  mounted: boolean;
  running: boolean;
  emptyLabel?: string;
  selectedIndex?: number;
}) {
  const data = useMemo(() => activePowerPoints(points), [points]);
  const noteId = useId();
  const incomplete = data.some((p) =>
    powerDetails(p).some((item) => item.value === null),
  );
  return (
    <ReferenceChartFrame
      title="负荷、风光储与 PCC 受电"
      series={series}
      descriptionId={noteId}
      note={
        <>
          <p className={styles.note} id={noteId}>
            堆叠面积表示风电、光伏与储能放电的本地供电构成；储能充电向下绘制。
            悬停查看各项功率及网损。曲线为优化计划采样点连线。
          </p>
          {incomplete && (
            <p className={styles.missing} role="note">
              部分计划数据缺失，明细显示“—”；本地供电分项不完整时，该时刻堆叠面积留空。
            </p>
          )}
        </>
      }
    >
      {mounted && data.length > 0 ? (
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart
            accessibilityLayer
            data={data}
            margin={{ top: 20, right: 12, bottom: 4, left: 0 }}
          >
            <CartesianGrid
              stroke="var(--plot-grid)"
              strokeDasharray="4 6"
              vertical={false}
            />
            <XAxis
              dataKey="time"
              stroke="var(--science-muted)"
              tickLine={false}
              axisLine={false}
              minTickGap={28}
            />
            <YAxis
              stroke="var(--science-muted)"
              tickLine={false}
              axisLine={false}
              width={56}
              domain={['auto', 'auto']}
              label={{
                value: 'MW',
                position: 'insideTopLeft',
                dy: -18,
                fill: 'var(--science-muted)',
              }}
            />
            <ReferenceLine
              y={0}
              stroke="var(--plot-slate)"
              strokeDasharray="3 3"
            />
            {selectedIndex != null && data[selectedIndex] && (
              <ReferenceLine x={data[selectedIndex].time} stroke="var(--science-text)" strokeDasharray="4 4" />
            )}
            <Tooltip
              filterNull={false}
              content={({ active, label }) => {
                const point = active
                  ? data.find((p) => p.time === label)
                  : undefined;
                if (!point) return null;
                return (
                  <div className={styles.tooltip}>
                    <strong>{point.time} · 有功计划</strong>
                    <dl>
                      {powerDetails(point).map((item) => (
                        <div key={item.label}>
                          <dt>{item.label}</dt>
                          <dd>{powerLabel(item.value)}</dd>
                        </div>
                      ))}
                    </dl>
                    <p>充电数值为吸收功率，图中向下绘制。</p>
                  </div>
                );
              }}
            />
            <Area
              name="风电"
              type="linear"
              dataKey="windArea"
              stackId="localSupply"
              stroke="var(--plot-green)"
              fill="var(--plot-green)"
              fillOpacity={0.25}
              connectNulls={false}
              isAnimationActive={false}
            />
            <Area
              name="光伏"
              type="linear"
              dataKey="pvArea"
              stackId="localSupply"
              stroke="var(--plot-orange)"
              fill="var(--plot-orange)"
              fillOpacity={0.25}
              connectNulls={false}
              isAnimationActive={false}
            />
            <Area
              name="储能放电"
              type="linear"
              dataKey="dischargeArea"
              stackId="localSupply"
              stroke="var(--plot-purple)"
              fill="var(--plot-purple)"
              fillOpacity={0.3}
              connectNulls={false}
              isAnimationActive={false}
            />
            <Area
              name="储能充电"
              type="linear"
              dataKey="chargeBelowZero"
              baseValue={0}
              stroke="var(--plot-red)"
              fill="var(--plot-red)"
              fillOpacity={0.25}
              connectNulls={false}
              isAnimationActive={false}
            />
            <Line
              name="负荷"
              type="linear"
              dataKey="load"
              stroke="var(--plot-slate)"
              strokeWidth={2}
              strokeDasharray="6 3"
              dot={data.length === 1}
              connectNulls={false}
              isAnimationActive={false}
            />
            <Line
              name="PCC 受电"
              type="linear"
              dataKey="import"
              stroke="var(--plot-blue)"
              strokeWidth={2.5}
              dot={data.length === 1}
              connectNulls={false}
              isAnimationActive={false}
            />
          </ComposedChart>
        </ResponsiveContainer>
      ) : (
        <div className={styles.empty}>
          <strong>
            {emptyLabel ?? (running ? '正在计算本场景' : '运行后呈现算法轨迹')}
          </strong>
          {!emptyLabel && <p>完成仿真后显示负荷、风光储与受电计划。</p>}
        </div>
      )}
    </ReferenceChartFrame>
  );
}

'use client';

import type { ReactNode } from 'react';
import { Activity } from 'lucide-react';
import {
  Area,
  ComposedChart,
  CartesianGrid,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { SimulationResult } from '@/shared/api/simulation-client';
import type { ProfileFrame } from '@/lib/simulation-presentation';
import { panelClassName, ReferenceChartFrame } from '@/shared/ui/result-panel';
import panelStyles from '@/shared/ui/result-panel.module.css';

export function CoordinationChart({
  chartData,
  result,
  iterationRecord,
  isIterationView,
  mounted,
  empty,
  children,
  selectedTime,
  layout = 'dashboard',
}: {
  chartData: ProfileFrame[];
  result: SimulationResult | null;
  iterationRecord?: SimulationResult['admm_history'][number];
  isIterationView: boolean;
  mounted: boolean;
  empty: ReactNode;
  children?: ReactNode;
  selectedTime?: string;
  layout?: 'dashboard' | 'embedded' | 'reference';
}) {
  const admmChartData = isIterationView
    ? (result?.admm_history.map((item) => ({
        ...item,
        primal_residual: Math.max(item.primal_residual, 1e-9),
        dual_residual: Math.max(item.dual_residual, 1e-9),
        primal_tolerance: Math.max(item.primal_tolerance, 1e-9),
        dual_tolerance: Math.max(item.dual_tolerance, 1e-9),
      })) ?? [])
    : [];
  const title = isIterationView
    ? '分布式协调收敛过程'
    : '负荷、新能源与 PCC 受电';
  const plot =
    mounted && isIterationView && admmChartData.length ? (
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart
          accessibilityLayer
          data={admmChartData}
          margin={{ top: 14, right: 16, bottom: 0, left: 0 }}
        >
          <CartesianGrid
            stroke="var(--plot-grid)"
            strokeDasharray="4 6"
            vertical={false}
          />
          <XAxis
            dataKey="iteration"
            stroke="var(--science-muted)"
            tickLine={false}
            axisLine={false}
            minTickGap={16}
          />
          <YAxis
            scale="log"
            domain={['auto', 'auto']}
            stroke="var(--science-muted)"
            tickLine={false}
            axisLine={false}
          />
          <Tooltip
            contentStyle={{
              background: 'var(--science-surface)',
              border: '1px solid var(--science-border)',
              borderRadius: 8,
              color: 'var(--science-text)',
            }}
          />
          <Line
            name="原始残差"
            type="linear"
            dataKey="primal_residual"
            stroke="var(--plot-purple)"
            dot={false}
            strokeWidth={1.8}
          />
          <Line
            name="对偶残差"
            type="linear"
            dataKey="dual_residual"
            stroke="var(--plot-orange)"
            dot={false}
            strokeWidth={1.8}
          />
          <Line
            name="原始容差"
            type="linear"
            dataKey="primal_tolerance"
            stroke="var(--plot-blue)"
            dot={false}
            strokeDasharray="4 4"
            strokeWidth={1.3}
          />
          <Line
            name="对偶容差"
            type="linear"
            dataKey="dual_tolerance"
            stroke="var(--plot-green)"
            dot={false}
            strokeDasharray="4 4"
            strokeWidth={1.3}
          />
          <ReferenceLine
            x={iterationRecord?.iteration}
            stroke="var(--plot-slate)"
            strokeDasharray="3 3"
          />
        </ComposedChart>
      </ResponsiveContainer>
    ) : mounted && !isIterationView && chartData.length ? (
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart
          accessibilityLayer
          data={chartData}
          margin={{ top: 14, right: 16, bottom: 0, left: 0 }}
        >
          <defs>
            <linearGradient id="powerFill" x1="0" y1="0" x2="0" y2="1">
              <stop
                offset="0%"
                stopColor="var(--plot-blue)"
                stopOpacity={0.32}
              />
              <stop
                offset="100%"
                stopColor="var(--plot-blue)"
                stopOpacity={0}
              />
            </linearGradient>
          </defs>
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
            minTickGap={20}
          />
          <YAxis
            stroke="var(--science-muted)"
            tickLine={false}
            axisLine={false}
          />
          <Tooltip
            contentStyle={{
              background: 'var(--science-surface)',
              border: '1px solid var(--science-border)',
              borderRadius: 8,
              color: 'var(--science-text)',
            }}
          />
          {selectedTime && <ReferenceLine x={selectedTime} stroke="var(--science-text)" strokeDasharray="4 4" />}
          <Area
            name="PCC 受电 (MW)"
            type="linear"
            dataKey="import"
            stroke="var(--plot-blue)"
            fill="url(#powerFill)"
            strokeWidth={2}
          />
          <Line
            name="负荷 (MW)"
            type="linear"
            dataKey="load"
            stroke="var(--plot-purple)"
            dot={false}
            strokeWidth={1.8}
          />
          <Line
            name="新能源 (MW)"
            type="linear"
            dataKey="renewable"
            stroke="var(--plot-orange)"
            dot={false}
            strokeWidth={1.8}
          />
        </ComposedChart>
      </ResponsiveContainer>
    ) : (
      <div className="chart-empty">
        <Activity size={32} />
        {empty}
      </div>
    );
  if (layout === 'reference') {
    return (
      <ReferenceChartFrame
        title={title}
        series={[
          { label: '负荷', color: 'var(--plot-purple)', kind: 'line' },
          { label: '新能源', color: 'var(--plot-orange)', kind: 'line' },
          { label: 'PCC 受电', color: 'var(--plot-blue)', kind: 'area' },
        ]}
      >
        {plot}
      </ReferenceChartFrame>
    );
  }
  const embedded = layout === 'embedded';
  return (
    <section
      className={
        embedded ? `${panelClassName} chart-panel` : 'panel chart-panel'
      }
    >
      <div className={embedded ? panelStyles.referenceHeader : 'panel-title'}>
        <h3 className={embedded ? panelStyles.title : undefined}>{title}</h3>
        <div className="chart-legend">
          {isIterationView ? (
            <>
              <span>
                <i className="load" />
                原始残差
              </span>
              <span>
                <i className="renewable" />
                对偶残差
              </span>
              <span>
                <i className="power" />
                原始容差
              </span>
              <span>
                <i className="dual" />
                对偶容差
              </span>
            </>
          ) : (
            <>
              <span>
                <i className="load" />
                负荷
              </span>
              <span>
                <i className="renewable" />
                新能源
              </span>
              <span>
                <i className="power" />
                PCC 受电
              </span>
            </>
          )}
        </div>
      </div>
      <div className={embedded ? panelStyles.referencePlot : 'chart-wrap'}>
        {plot}
      </div>

      {children}
    </section>
  );
}

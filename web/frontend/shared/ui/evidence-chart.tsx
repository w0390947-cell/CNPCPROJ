'use client';

import { useId, useRef } from 'react';
import { usePlotWidth } from './plot-width';
import styles from './evidence-chart.module.css';

export type Curve = {
  label: string;
  color: string;
  values: Array<number | null>;
  dashed?: boolean;
};
export function EvidenceChart({
  title,
  minutes,
  curves,
  selected,
  onSelect,
  bounds = [],
  markers = [],
  headingId,
  controlLabel,
}: {
  title: string;
  minutes: number[];
  curves: Curve[];
  selected: number;
  onSelect: (minute: number) => void;
  bounds?: number[];
  markers?: Array<{ minute: number; label?: string }>;
  headingId?: string;
  controlLabel?: string;
}) {
  const id = useId();
  const plot = useRef<HTMLButtonElement>(null);
  const values = [
    ...bounds,
    ...curves.flatMap((c) =>
      c.values.filter((v): v is number => v != null && Number.isFinite(v)),
    ),
  ];
  const hasValues = values.length > 0;
  const width = usePlotWidth(plot, hasValues, 960, 960);
  const figureClassName = headingId
    ? styles.plot
    : `${styles.plot} ${styles.card}`;
  if (!hasValues)
    return (
      <figure className={figureClassName}>
        {!headingId && <figcaption>{title}</figcaption>}
        <p>未记录可绘制数据。</p>
      </figure>
    );
  let low = Math.min(...values),
    high = Math.max(...values);
  const margin = Math.max((high - low) * 0.08, 0.01);
  low -= margin;
  high += margin;
  const compact = width < 450;
  const height = compact ? 192 : 255;
  const left = 72,
    right = width - 36,
    top = 24,
    bottom = height - 40;
  const end = Math.max(1, minutes.at(-1) ?? 1);
  const x = (minute: number) => left + (minute / end) * (right - left);
  const y = (v: number) => bottom - ((v - low) / (high - low)) * (bottom - top);
  const ticks = compact ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1];
  return (
    <figure className={figureClassName}>
      {!headingId && <figcaption id={id}>{title}</figcaption>}
      <button
        type="button"
        ref={plot}
        aria-label={controlLabel ?? `${title}，左右方向键定位周期`}
        onKeyDown={(event) => {
          if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
            event.preventDefault();
            onSelect(
              Math.max(
                0,
                Math.min(end, selected + (event.key === 'ArrowLeft' ? -1 : 1)),
              ),
            );
          }
        }}
        onClick={(event) => {
          if (!event.detail) return;
          const rect = event.currentTarget.getBoundingClientRect();
          if (!rect.width) return;
          const target = Math.max(
            0,
            Math.min(
              end,
              ((((event.clientX - rect.left) / rect.width) * width - left) /
                (right - left)) *
                end,
            ),
          );
          const nearest = minutes.reduce(
            (a, b) => (Math.abs(b - target) < Math.abs(a - target) ? b : a),
            minutes[0] ?? 0,
          );
          onSelect(nearest);
        }}
      >
        <svg
          viewBox={`0 0 ${width} ${height}`}
          aria-labelledby={headingId ?? id}
        >
          {ticks.map((v) => (
            <g key={v}>
              <line
                x1={left}
                x2={right}
                y1={top + v * (bottom - top)}
                y2={top + v * (bottom - top)}
                stroke="var(--plot-grid, #294256)"
              />
              <text
                x={left - 8}
                y={top + v * (bottom - top) + 4}
                textAnchor="end"
              >
                {(high - v * (high - low)).toFixed(3)}
              </text>
            </g>
          ))}
          {[
            ...new Set(ticks.map((fraction) => Math.round(fraction * end))),
          ].map((minute) => (
            <text
              key={minute}
              x={x(minute)}
              y={height - 15}
              textAnchor="middle"
            >
              {minute} min
            </text>
          ))}
          {curves.map((c) => {
            let pen = false;
            const path = c.values
              .map((v, i) => {
                if (v == null || !Number.isFinite(v)) {
                  pen = false;
                  return '';
                }
                const cmd = pen ? 'L' : 'M';
                pen = true;
                return `${cmd}${x(minutes[i]).toFixed(2)},${y(v).toFixed(2)}`;
              })
              .join(' ');
            return (
              <path
                key={c.label}
                d={path}
                fill="none"
                stroke={c.color}
                strokeWidth="2"
                strokeDasharray={c.dashed ? '6 4' : undefined}
              >
                <title>{c.label}</title>
              </path>
            );
          })}
          <line
            x1={x(selected)}
            x2={x(selected)}
            y1={top}
            y2={bottom}
            stroke="var(--plot-cursor, #fff)"
            strokeDasharray="3 3"
          />
          {markers
            .filter((m) => m.minute <= end)
            .map((m, i) => (
              <g key={`${m.minute}:${m.label ?? ''}`}>
                <line
                  x1={x(m.minute)}
                  x2={x(m.minute)}
                  y1={top}
                  y2={bottom}
                  stroke="var(--plot-orange, #ffbf79)"
                  strokeDasharray="8 4"
                />
                {m.label && (
                  <text
                    className={styles.markerLabel}
                    x={Math.min(right - 8, Math.max(left + 8, x(m.minute)))}
                    y={top + 12 + i * 16}
                    textAnchor={
                      (
                        compact
                          ? x(m.minute) > right - 105
                          : m.minute / end > 0.8
                      )
                        ? 'end'
                        : 'start'
                    }
                  >
                    {m.label} {m.minute}
                  </text>
                )}
              </g>
            ))}
        </svg>
      </button>
      <ul className={styles.legend}>
        {curves.map((c) => (
          <li key={c.label}>
            <i
              style={
                c.dashed
                  ? { height: 0, borderTop: `2px dashed ${c.color}` }
                  : { background: c.color }
              }
            />
            {c.label}
          </li>
        ))}
      </ul>
    </figure>
  );
}

'use client';
import { useId, useRef, useState } from 'react';
import type { InputMetric, InputRange, InputRegion } from '../lib/input-series';
import { usePlotWidth } from './plot-width';
import styles from './input-curves.module.css';

export const inputCurvesTitle = '外部输入';

const format = (v: number) =>
  v.toLocaleString('zh-CN', { maximumFractionDigits: 3 });
const rangeText = (v?: InputRange | null) =>
  v == null
    ? '未记录'
    : v.low === v.high
      ? format(v.low)
      : `${format(v.low)}—${format(v.high)}`;

function InputChart({
  metric,
  total,
  minute,
  completed,
  fitWidth,
  price = false,
  onSelect,
}: {
  metric: InputMetric;
  total: number;
  minute: number;
  completed: number;
  fitWidth: boolean;
  price?: boolean;
  onSelect?: (n: number) => void;
}) {
  const id = useId();
  const plot = useRef<HTMLButtonElement>(null);
  const width = usePlotWidth(plot, fitWidth, 640, price ? 1120 : 640);
  const compact = width < 400;
  const height = price ? 145 : compact ? 178 : 225;
  const left = 68;
  const right = width - 36;
  const observed = metric.observed.map((v, i) => (i < completed ? v : null));
  const values = [
    ...metric.forecast.filter((v): v is number => v != null),
    ...[...metric.declared, ...observed].flatMap((v) =>
      v ? [v.low, v.high] : [],
    ),
  ];
  const low = Math.min(0, ...values),
    high = Math.max(0.01, ...values);
  const pad = Math.max((high - low) * 0.1, 0.01);
  const x = (t: number) => left + (t / Math.max(1, total)) * (right - left);
  const y = (v: number) =>
    height - 40 - ((v - low + pad) / (high - low + pad * 2)) * (height - 65);
  const current = Math.min(total - 1, Math.max(0, minute - 1));
  const line = (rows: (number | null)[]) =>
    rows
      .map((v, i) =>
        v == null
          ? ''
          : `${i > 0 && rows[i - 1] != null ? 'L' : 'M'}${x(i)},${y(v)} H${x(i + 1)}`,
      )
      .join(' ');
  const band = (rows: (InputRange | null)[]) => {
    let path = '',
      start = 0;
    while (start < rows.length) {
      if (!rows[start]) {
        start++;
        continue;
      }
      let end = start;
      while (end + 1 < rows.length && rows[end + 1]) end++;
      path += `M${x(start)},${y(rows[start]!.low)} `;
      for (let i = start; i <= end; i++)
        path += `L${x(i)},${y(rows[i]!.low)} H${x(i + 1)} `;
      for (let i = end; i >= start; i--)
        path += `L${x(i + 1)},${y(rows[i]!.high)} H${x(i)} `;
      path += 'Z ';
      start = end + 1;
    }
    return path;
  };
  const select = (step: number) =>
    onSelect?.(Math.max(0, Math.min(completed, step)));
  const currentValue = metric.forecast[current];
  const interactive = !!onSelect && completed > 0;
  return (
    <figure
      className={price ? `${styles.chart} ${styles.priceChart}` : styles.chart}
      aria-label={`${metric.title}输入曲线`}
    >
      <figcaption id={id}>
        {metric.title} <span>/ {metric.unit}</span>
      </figcaption>
      <button
        type="button"
        ref={plot}
        className={styles.plot}
        disabled={!interactive}
        aria-label={`${metric.title}输入曲线，当前完成节点 ${minute} min，左右键选择已完成区间`}
        onKeyDown={(e) => {
          if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
            e.preventDefault();
            select(minute + (e.key === 'ArrowLeft' ? -1 : 1));
          }
        }}
        onClick={(e) => {
          if (!e.detail) return;
          const rect = e.currentTarget.getBoundingClientRect();
          if (!rect.width) return;
          const t =
            ((((e.clientX - rect.left) / rect.width) * width - left) /
              (right - left)) *
            total;
          select(t < 0 ? 0 : Math.floor(t) + 1);
        }}
      >
        <svg viewBox={`0 0 ${width} ${height}`} aria-labelledby={id}>
          {[0, 0.5, 1].map((f) => (
            <g key={f}>
              <line
                x1={left}
                x2={right}
                y1={y(low + (high - low) * f)}
                y2={y(low + (high - low) * f)}
                className={styles.grid}
              />
              <text
                x={left - 8}
                y={y(low + (high - low) * f) + 4}
                textAnchor="end"
              >
                {format(low + (high - low) * f)}
              </text>
            </g>
          ))}
          {(compact ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]).map((f) => (
            <text key={f} x={x(total * f)} y={height - 15} textAnchor="middle">
              {format(total * f)} min
            </text>
          ))}
          {completed < total && (
            <rect
              x={x(completed)}
              y="20"
              width={x(total) - x(completed)}
              height={height - 55}
              className={styles.future}
            />
          )}
          {!price && !metric.lowerOnly && (
            <>
              <path
                d={band(metric.declared)}
                className={styles.band}
                data-series="declared-range"
              />
              <path
                d={line(metric.declared.map((v) => v?.low ?? null))}
                className={styles.bandBoundary}
                vectorEffect="non-scaling-stroke"
                data-series="declared-lower"
              />
              <path
                d={line(metric.declared.map((v) => v?.high ?? null))}
                className={styles.bandBoundary}
                vectorEffect="non-scaling-stroke"
                data-series="declared-upper"
              />
            </>
          )}
          {metric.lowerOnly && (
            <path
              d={line(metric.declared.map((v) => v?.low ?? null))}
              className={styles.lower}
              data-series="declared-minimum"
            />
          )}
          <path
            d={line(metric.forecast)}
            className={price ? styles.recordedPrice : styles.forecast}
            data-series={price ? 'price' : 'forecast'}
          />
          {!price && (
            <>
              <path d={band(observed)} className={styles.observedBand} />
              <path
                d={line(observed.map((v) => v?.low ?? null))}
                className={styles.observed}
                data-series="observed"
              />
              <path
                d={line(observed.map((v) => v?.high ?? null))}
                className={styles.observed}
              />
            </>
          )}
          {minute > 0 && (
            <>
              <rect
                x={x(current)}
                y="20"
                width={Math.max(1, x(current + 1) - x(current))}
                height={height - 55}
                className={styles.selection}
              />
              <line
                x1={x(minute)}
                x2={x(minute)}
                y1="20"
                y2={height - 35}
                className={styles.cursor}
              />
            </>
          )}
        </svg>
      </button>
      {price ? (
        <p className={styles.priceValue}>
          {minute === 0 ? '首个时段' : '所选时段'} ·{' '}
          <strong>
            {currentValue == null
              ? '未记录'
              : `${format(currentValue)} ${metric.unit}`}
          </strong>
        </p>
      ) : (
        <dl className={styles.values}>
          <div>
            <dt>预测</dt>
            <dd>
              {metric.forecast[current] == null
                ? '未记录'
                : format(metric.forecast[current]!)}
            </dd>
          </div>
          <div>
            <dt>{metric.lowerOnly ? '声明最低可用' : '声明范围'}</dt>
            <dd>
              {metric.lowerOnly && metric.declared[current]
                ? `≥ ${format(metric.declared[current]!.low)}`
                : rangeText(metric.declared[current])}
            </dd>
          </div>
          <div>
            <dt>观测</dt>
            <dd>{minute === 0 ? '尚未执行' : rangeText(observed[current])}</dd>
          </div>
        </dl>
      )}
    </figure>
  );
}

type InputField = { label: string; value: string };

export type InputContext = {
  total?: number;
  prices?: (number | null)[];
  timing: InputField[];
  model: InputField[];
  control: (minute: number) => InputField[];
};

function InputFields({
  fields,
  className,
}: {
  fields: InputField[];
  className?: string;
}) {
  return (
    <dl className={className}>
      {fields.map(({ label, value }) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export type InputCurvesProps = {
  regions: InputRegion[];
  context?: InputContext;
  emptyLabel?: string;
  panelClassName?: string;
  titleClassName?: string;
  minute?: number;
  completed?: number;
  onSelect?: (n: number) => void;
};
export function InputCurves({
  regions,
  context,
  emptyLabel = '当前记录未提供输入曲线数据。',
  panelClassName,
  titleClassName,
  minute = 0,
  completed = 0,
  onSelect,
}: InputCurvesProps) {
  const [name, setName] = useState('');
  const region = regions.find((r) => r.name === name) ?? regions[0];
  const total = region?.total || context?.total || 0;
  const cursor = Math.max(0, Math.min(minute, completed, total));
  const metrics = region?.metrics ?? [];
  const hasForecast = metrics.some((m) => m.forecast.some((v) => v != null));
  const hasLoadRange = metrics.some(
    (m) => !m.lowerOnly && m.declared.some((v) => v != null),
  );
  const hasGenerationMinimum = metrics.some(
    (m) => m.lowerOnly && m.declared.some((v) => v != null),
  );
  // Match the plotted history, including zero values, rather than the cursor's
  // current sample. Future or missing observations must not create a legend.
  const hasObserved = metrics.some((m) =>
    m.observed.some((v, i) => i < completed && v != null),
  );
  return (
    <section
      className={
        panelClassName ? `${panelClassName} ${styles.embedded}` : styles.panel
      }
      aria-label={inputCurvesTitle}
    >
      <div className={styles.heading}>
        <h2 className={titleClassName ?? styles.title}>{inputCurvesTitle}</h2>
        {region && regions.length > 1 && (
          <label>
            区域{' '}
            <select
              aria-label="输入曲线区域"
              value={region.name}
              onChange={(e) => setName(e.target.value)}
            >
              {regions.map((r) => (
                <option key={r.name} value={r.name}>
                  {r.name}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {context && (
        <InputFields fields={context.timing} className={styles.timing} />
      )}
      {region ? (
        <div className={styles.legend} aria-label="输入曲线公共图例">
          {hasForecast && (
            <span>
              <i className={styles.forecastKey} />
              预测值
            </span>
          )}
          {hasLoadRange && (
            <span>
              <i className={styles.bandKey} />
              负荷声明范围
            </span>
          )}
          {hasGenerationMinimum && (
            <span>
              <i className={styles.lowerKey} />
              风光最低保证量
            </span>
          )}
          {hasObserved && (
            <span>
              <i className={styles.observedKey} />
              观测值
            </span>
          )}
        </div>
      ) : (
        <p>{emptyLabel}</p>
      )}
      {(region || context) && (
        <div className={styles.inputGrid}>
          {metrics.map((metric) => (
            <InputChart
              key={`${region?.name}:${metric.key}`}
              metric={metric}
              total={total}
              minute={cursor}
              completed={completed}
              fitWidth={Boolean(panelClassName)}
              onSelect={onSelect}
            />
          ))}
          {context && (
            <>
              {context.prices?.some((price) => price != null) ? (
                <InputChart
                  metric={{
                    key: 'price',
                    title: '分时购电电价',
                    unit: '元/MWh',
                    lowerOnly: false,
                    forecast: context.prices,
                    declared: [],
                    observed: [],
                  }}
                  total={total}
                  minute={cursor}
                  completed={completed}
                  fitWidth
                  price
                  onSelect={onSelect}
                />
              ) : (
                <div className={`${styles.chart} ${styles.priceChart}`}>
                  <h3>分时购电电价</h3>
                  <p className={styles.priceValue}>未记录</p>
                </div>
              )}
              <div className={styles.summary}>
                <h3>算例模型与初始条件</h3>
                <InputFields fields={context.model} />
              </div>
              <div className={styles.summary}>
                <h3>控制与扰动设置</h3>
                <InputFields fields={context.control(cursor)} />
              </div>
            </>
          )}
        </div>
      )}
      {region && (
        <>
          {!hasForecast && (
            <p className={styles.note}>
              本记录未保存原始预测曲线。功率图展示已有的声明条件和观测，不从区间中点反推预测。
            </p>
          )}
          {hasForecast && !hasLoadRange && !hasGenerationMinimum && (
            <p className={styles.note}>
              执行声明范围将在实际执行域可用后展示。
            </p>
          )}
        </>
      )}
    </section>
  );
}

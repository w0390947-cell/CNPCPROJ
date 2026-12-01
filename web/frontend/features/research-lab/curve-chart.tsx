import {
  useEffect,
  useRef,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import {
  CartesianGrid,
  DefaultZIndexes,
  Line,
  LineChart,
  ResponsiveContainer,
  XAxis,
  YAxis,
  ZIndexLayer,
  useXAxisScale,
  useYAxisInverseScale,
  useYAxisScale,
} from 'recharts';
import {
  curveClockLabel,
  displayCurveUnit,
  type CurveStep,
  type CurveUnit,
} from './curve-samples';
import styles from './curves.module.css';

type Sample = { minute: number; value: number; index: number };
type DragHandlers = {
  start: (index: number) => void;
  move: (index: number, value: number) => void;
  finish: () => void;
  cancel: () => void;
};

function Handles({
  samples,
  step,
  current,
  drag,
  from,
  through,
}: {
  samples: Sample[];
  step: CurveStep;
  current: number;
  drag: DragHandlers;
  from: number;
  through: number;
}) {
  const xScale = useXAxisScale();
  const yScale = useYAxisScale();
  const yInverse = useYAxisInverseScale();
  const gesture = useRef<AbortController | null>(null);
  useEffect(() => () => gesture.current?.abort(), []);

  function start(event: ReactPointerEvent<SVGEllipseElement>, index: number) {
    const svg = event.currentTarget.ownerSVGElement;
    if (event.button !== 0 || gesture.current || !svg || !yInverse) return;
    event.preventDefault();
    const pointerId = event.pointerId;
    const controller = new AbortController();
    const options = { signal: controller.signal };
    gesture.current = controller;

    function finish(next: PointerEvent) {
      if (next.pointerId !== pointerId) return;
      controller.abort();
      gesture.current = null;
      if (next.type === 'pointerup') drag.finish();
      else drag.cancel();
    }

    // The chart surface stays mounted when Recharts updates its drawing layers.
    svg.setPointerCapture(pointerId);
    svg.addEventListener(
      'pointermove',
      (next) => {
        if (next.pointerId !== pointerId) return;
        const transform = svg.getScreenCTM();
        if (!transform) return;
        const point = new DOMPoint(next.clientX, next.clientY);
        const value = yInverse(point.matrixTransform(transform.inverse()).y);
        if (typeof value === 'number' && Number.isFinite(value))
          drag.move(index, value);
      },
      options,
    );
    svg.addEventListener('pointerup', finish, options);
    svg.addEventListener('pointercancel', finish, options);
    svg.addEventListener('lostpointercapture', finish, options);
    drag.start(index);
  }

  if (!xScale || !yScale) return null;
  const firstMinute = samples[0].minute;
  const left = xScale(firstMinute);
  const right = xScale(firstMinute + step);
  if (left === undefined || right === undefined) return null;
  const halfStep = Math.abs(right - left) / 2;
  return (
    <g aria-hidden="true">
      {samples.map(({ minute, value, index }) => (
        <ellipse
          key={index}
          cx={xScale(minute + step / 2)}
          cy={yScale(value)}
          rx={Math.min(halfStep, index === current ? 6 : 4.5)}
          ry={index === current ? 6 : 4.5}
          className={styles.handle}
          data-curve-sample={index}
          data-selected={index === current || undefined}
          data-in-range={(index >= from && index <= through) || undefined}
          onPointerDown={(event) => start(event, index)}
        />
      ))}
    </g>
  );
}

export function CurveChart({
  values,
  scaleValues,
  step,
  unit,
  first,
  count,
  current,
  minimum,
  maximum,
  drag,
  from,
  through,
  startClock,
}: {
  values: number[];
  scaleValues: number[];
  step: CurveStep;
  unit: CurveUnit;
  first: number;
  count: number;
  current: number;
  minimum?: number;
  maximum?: number;
  drag?: DragHandlers;
  from: number;
  through: number;
  startClock?: string;
}) {
  const end = Math.min(values.length, first + count);
  const samples = values.slice(first, end).map((value, offset) => ({
    value,
    minute: (first + offset) * step,
    index: first + offset,
  }));
  const final = samples.at(-1);
  if (!final) return null;
  // A drawing endpoint closes the last interval but is not a sample.
  const data = [...samples, { ...final, minute: end * step }];
  const visible = scaleValues.slice(first, end);
  const low = Math.min(0, minimum ?? 0, ...visible);
  const high = Math.max(0, maximum ?? 0, ...visible);
  // Leave room for the handles at physical limits, away from axis hit targets.
  const padding = Math.max(0.01, (high - low) * 0.15);
  const tickIntervals = Math.min(4, samples.length);
  const clockTicks = startClock
    ? Array.from(
        { length: tickIntervals + 1 },
        (_, i) =>
          (first + Math.round((i * samples.length) / tickIntervals)) * step,
      )
    : undefined;

  return (
    <div
      className={styles.chart}
      aria-label={unit === 'CNY/MWh' ? '电价曲线阶梯图' : '预测曲线阶梯图'}
    >
      <ResponsiveContainer
        width="100%"
        height={260}
        initialDimension={{ width: 640, height: 260 }}
      >
        <LineChart
          data={data}
          margin={{ left: 4, right: 16, top: 16, bottom: 12 }}
        >
          <CartesianGrid vertical={false} stroke="var(--science-border)" />
          <XAxis
            type="number"
            dataKey="minute"
            domain={[first * step, end * step]}
            tickCount={7}
            ticks={clockTicks}
            interval={startClock ? 'preserveStartEnd' : undefined}
            unit={startClock ? undefined : ' min'}
            tickFormatter={
              startClock
                ? (minute: number) => curveClockLabel(startClock, minute)
                : undefined
            }
          />
          <YAxis
            type="number"
            width={64}
            allowDataOverflow
            domain={[low - padding, high + padding]}
            unit={` ${displayCurveUnit(unit)}`}
          />
          <Line
            dataKey="value"
            type="stepAfter"
            dot={false}
            isAnimationActive={false}
            strokeWidth={2}
            stroke="var(--science-accent)"
          />
          {drag && (
            <ZIndexLayer zIndex={DefaultZIndexes.scatter}>
              <Handles
                samples={samples}
                step={step}
                current={current}
                drag={drag}
                from={from}
                through={through}
              />
            </ZIndexLayer>
          )}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

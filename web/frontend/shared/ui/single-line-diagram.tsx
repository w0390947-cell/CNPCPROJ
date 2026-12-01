'use client';

import { FlowOverlay, SldCanvas, type SldCanvasHandle } from '@sld-kit/react';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  busKey,
  singleLineModel,
  type DiagramTopology,
} from './single-line-model';
import styles from './single-line-diagram.module.css';

type Model = ReturnType<typeof singleLineModel>;
type Direction = 1 | -1;
type ElementSelection = { kind: 'bus' | 'branch'; id: string };

export function SingleLineCanvas({
  model,
  label,
  heading,
  selected,
  onSelect,
  visible = true,
  directions,
  animateFlow = true,
  emptyMessage,
  children,
}: {
  model: Model;
  label: string;
  heading?: ReactNode;
  selected?: string;
  onSelect: (key: string) => void;
  visible?: boolean;
  directions?: ReadonlyMap<string, Direction>;
  animateFlow?: boolean;
  emptyMessage?: string;
  children?: ReactNode;
}) {
  const canvas = useRef<SldCanvasHandle>(null);
  const fitted = useRef('');
  const empty = Boolean(emptyMessage);
  const { width, height } = model.layout.size;
  const extent = `${width}:${height}`;
  useEffect(() => {
    const svg = canvas.current?.getSvgElement();
    if (!visible || empty || !svg || fitted.current === extent) return;
    const fit = () => {
      if (fitted.current === extent || !svg.clientWidth || !svg.clientHeight)
        return;
      canvas.current?.zoomToFit();
      fitted.current = extent;
    };
    fit();
    if (fitted.current === extent || typeof ResizeObserver === 'undefined')
      return;
    const observer = new ResizeObserver(fit);
    observer.observe(svg);
    return () => observer.disconnect();
  }, [extent, visible, empty]);

  const selectedIds = useMemo(
    () => new Set(selected ? [selected] : []),
    [selected],
  );
  const inactive = useMemo(
    () =>
      new Set(
        model.routes
          .filter(({ branch }) => branch.outOfService)
          .map(({ key }) => key),
      ),
    [model],
  );
  const flowing = model.routes.flatMap((route) => {
    const direction = directions?.get(route.branch.id);
    return direction && !route.branch.outOfService
      ? [{ ...route, direction }]
      : [];
  });
  const flowByKey = new Map(
    flowing.map(({ key, direction }) => [key, direction]),
  );
  return (
    <>
      <header className={styles.bar}>
        {heading}
        <div className={styles.zoom}>
          <button
            type="button"
            aria-label="缩小单线图"
            disabled={Boolean(emptyMessage)}
            onClick={() => canvas.current?.zoomOut()}
          >
            缩小
          </button>
          <button
            type="button"
            aria-label="适应单线图视图"
            disabled={Boolean(emptyMessage)}
            onClick={() => canvas.current?.zoomToFit()}
          >
            适应视图
          </button>
          <button
            type="button"
            aria-label="放大单线图"
            disabled={Boolean(emptyMessage)}
            onClick={() => canvas.current?.zoomIn()}
          >
            放大
          </button>
        </div>
      </header>
      <section className={styles.canvas} aria-label={label}>
        {emptyMessage ? (
          <p className={styles.emptyCanvas}>{emptyMessage}</p>
        ) : (
          <SldCanvas
            ref={canvas}
            doc={model.doc}
            layout={model.layout}
            selectedIds={selectedIds}
            busBarHitSlop={6}
            colorClass={styles.conductors}
            formatResolver={(element) =>
              inactive.has(element.id)
                ? {
                    stroke: 'var(--science-muted)',
                    dashArray: '6 5',
                  }
                : undefined
            }
            onSelect={({ id }) => onSelect(id)}
            onClearSelection={() => onSelect('')}
          >
            {model.routes.map(({ branch, key }) => (
              <g
                key={key}
                data-branch={branch.id}
                data-parent={branch.from}
                data-child={branch.to}
                data-out-of-service={branch.outOfService || undefined}
              />
            ))}
            {animateFlow && flowing.length > 0 && (
              <g className={styles.flow}>
                <FlowOverlay
                  lines={flowing}
                  resolveFlow={(key) => ({
                    active: true,
                    direction: flowByKey.get(key),
                    colorClass: styles.flowColor,
                  })}
                  dotSize={4}
                  dotSpacing={38}
                  lineWidth={1.4}
                />
              </g>
            )}
            {flowing.map(({ branch, key, middle, direction }) => (
              <path
                key={key}
                className={styles.arrow}
                data-flow-branch={branch.id}
                data-flow-direction={direction}
                d="M-6,-4 L3,0 L-6,4 Z"
                transform={`translate(${middle.x},${middle.y}) rotate(${middle.angle + (direction === -1 ? 180 : 0)}) translate(${branch.transformer ? 17 : 0},0)`}
              />
            ))}
            {children}
          </SldCanvas>
        )}
      </section>
    </>
  );
}

export function SingleLineDiagram({
  topology,
  label,
  directions,
  busReadings,
  branchReadings,
  highlightedBus,
  onLocate,
  locateLabel = '定位到编辑表',
  elementLabels = { bus: '母线', branch: '支路' },
  showBranchLabels = false,
  showSelectionControls = true,
  emptyMessage,
}: {
  topology: DiagramTopology;
  label: string;
  directions?: ReadonlyMap<string, Direction>;
  busReadings?: ReadonlyMap<string, string>;
  branchReadings?: ReadonlyMap<string, string>;
  highlightedBus?: string;
  onLocate?: (selection: ElementSelection) => void;
  locateLabel?: string;
  elementLabels?: Record<ElementSelection['kind'], string>;
  showBranchLabels?: boolean;
  showSelectionControls?: boolean;
  emptyMessage?: string;
}) {
  const model = useMemo(() => singleLineModel(topology), [topology]);
  const [picked, setPicked] = useState<ElementSelection>();
  const { buses, pcc } = topology;
  const busIndex = buses.findIndex(
    ({ id }) => id === (picked?.kind === 'bus' ? picked.id : highlightedBus),
  );
  const route =
    picked?.kind === 'branch'
      ? model.routes.find(({ branch }) => branch.id === picked.id)
      : undefined;
  const selected = route?.key ?? (busIndex >= 0 ? busKey(busIndex) : '');
  const select = (key: string) => {
    const members = model.routes.find((line) => line.key === key);
    const bus = buses.find((_, i) => busKey(i) === key);
    setPicked(
      members
        ? { kind: 'branch', id: members.branch.id }
        : bus
          ? { kind: 'bus', id: bus.id }
          : undefined,
    );
  };
  const { bus: busLabel, branch: branchLabel } = elementLabels;
  if (!buses.length && !emptyMessage)
    return <p>当前没有可绘制的{busLabel}记录。</p>;
  const placeholder = buses.length ? undefined : emptyMessage;
  const bus = busIndex >= 0 ? buses[busIndex] : undefined;
  const details = route
    ? [
        route.branch.detail,
        branchReadings?.get(route.branch.id),
        route.branch.outOfService && '停用',
      ]
    : bus
      ? [bus.detail, busReadings?.get(bus.id)]
      : [];
  return (
    <figure className={styles.diagram}>
      <figcaption>
        {placeholder
          ? '—'
          : `${buses.length} 个${busLabel} · ${model.routes.length} 条${branchLabel}`}
      </figcaption>
      <SingleLineCanvas
        model={model}
        label={label}
        selected={selected}
        onSelect={select}
        directions={directions}
        emptyMessage={placeholder}
      >
        <g className={styles.annotations}>
          {buses.map(({ id, detail }, index) => {
            const { x, y } = model.ports[index];
            const measurement = busReadings?.get(id);
            return (
              <g key={id} data-bus={id} transform={`translate(${x + 9},${y})`}>
                <title>
                  {[id, detail, measurement].filter(Boolean).join(' · ')}
                </title>
                {detail && (
                  <text y={15}>
                    {detail.length > 23 ? detail.slice(0, 22) + '…' : detail}
                  </text>
                )}
                {measurement && <text y={detail ? 31 : 15}>{measurement}</text>}
              </g>
            );
          })}
          {showBranchLabels &&
            model.routes.map(({ branch, key, middle }) =>
              branch.label ? (
                <text key={key} x={middle.x + 8} y={middle.y - 7}>
                  {branch.label}
                </text>
              ) : null,
            )}
        </g>
      </SingleLineCanvas>
      {model.routes.length < topology.branches.length && (
        <p>
          {topology.branches.length - model.routes.length} 条{branchLabel}
          的端点记录不完整。
        </p>
      )}
      {showSelectionControls && (
        <div className={styles.details}>
          <label>
            查看网络元件{' '}
            <select
              value={selected}
              disabled={Boolean(placeholder)}
              onChange={(event) => select(event.target.value)}
            >
              <option value="">
                选择{busLabel}或{branchLabel}
              </option>
              <optgroup label={busLabel}>
                {buses.map(({ id, label }, index) => (
                  <option key={id} value={busKey(index)}>
                    {label ?? id}
                    {id === pcc ? ' · PCC' : ''}
                  </option>
                ))}
              </optgroup>
              <optgroup label={branchLabel}>
                {model.routes.map(({ key, branch }) => (
                  <option key={key} value={key}>
                    {branch.label ??
                      `${branch.id} · ${branch.from} — ${branch.to}`}
                  </option>
                ))}
              </optgroup>
            </select>
          </label>
          {((picked && selected) || emptyMessage) && onLocate && (
            <button
              type="button"
              disabled={!picked || !selected}
              onClick={() => {
                if (picked) onLocate(picked);
              }}
            >
              {locateLabel}
            </button>
          )}
          {selected && details.some(Boolean) && (
            <p>{details.filter(Boolean).join(' · ')}</p>
          )}
        </div>
      )}
    </figure>
  );
}

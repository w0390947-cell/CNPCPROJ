'use client';

import { useEffect, useRef, useState } from 'react';
import styles from './result-panel.module.css';

export function PlanWindowSlider({
  label,
  windows,
  selected,
  onSelect,
}: {
  label: string;
  windows: readonly { start: number; text: string }[];
  selected?: number;
  onSelect: (start: number) => void;
}) {
  const range = useRef<HTMLInputElement>(null);
  const [preview, setPreview] = useState<number>();
  const selectedOrdinal = windows.findIndex(({ start }) => start === selected) + 1;
  const previewOrdinal = windows.findIndex(({ start }) => start === preview) + 1;
  const ordinal = previewOrdinal || selectedOrdinal;
  const option = windows[ordinal - 1];
  const description = option
    ? `第 ${ordinal} / ${windows.length} 个窗口 · ${option.text}`
    : '拖动滑条定位窗口';

  useEffect(() => {
    const input = range.current;
    if (!input) return;

    // React's change handler fires during a drag. The native change event
    // commits a completed gesture or a keyboard step.
    const commit = () => {
      const choice = windows[input.valueAsNumber - 1];
      setPreview(undefined);
      if (choice && choice.start !== selected) onSelect(choice.start);
    };
    input.addEventListener('change', commit);
    return () => input.removeEventListener('change', commit);
  }, [onSelect, selected, windows]);

  if (!windows.length) return null;
  if (windows.length === 1) {
    const [only] = windows;
    return (
      <div className={styles.windowNavigation}>
        <span>第 1 / 1 个窗口 · {only.text}</span>
        {selectedOrdinal === 0 && (
          <button type="button" onClick={() => onSelect(only.start)}>查看此窗口</button>
        )}
      </div>
    );
  }
  return (
    <label className={styles.windowNavigation}>
      <span className={styles.windowCaption}>
        {previewOrdinal && previewOrdinal !== selectedOrdinal ? '预览' : '规划窗口'}
      </span>
      <strong>{description}</strong>
      <input
        ref={range}
        className={styles.windowRange}
        type="range"
        min={selectedOrdinal === 0 ? 0 : 1}
        max={windows.length}
        step={1}
        value={ordinal}
        aria-label={label}
        aria-valuetext={option ? description : '当前回放位置没有对应窗口'}
        onInput={(event) => setPreview(windows[event.currentTarget.valueAsNumber - 1]?.start)}
        onBlur={() => setPreview(undefined)}
        onPointerCancel={() => setPreview(undefined)}
      />
    </label>
  );
}

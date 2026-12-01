import type { ReactNode } from 'react';
import { ResultPanel } from './result-panel';
import controls from './execution-controls.module.css';
import styles from './execution-workspace.module.css';

const speeds = [
  [1200, '慢速'],
  [600, '标准'],
  [250, '快速'],
] as const;

export function RunExecutionPlayback({
  position,
  selected,
  completed,
  end,
  playing,
  speed,
  onSelect,
  onPlayingChange,
  onFollow,
  onSpeedChange,
  tools,
  navigation,
  children,
}: {
  position: string;
  selected: number | null;
  completed: number;
  end: number;
  playing: boolean;
  speed: number;
  onSelect: (position: number) => void;
  onPlayingChange: (playing: boolean) => void;
  onFollow: () => void;
  onSpeedChange: (speed: number) => void;
  tools?: ReactNode;
  navigation?: {
    slider: ReactNode;
    previous: number | undefined;
    next: number | undefined;
    unit: string;
  };
  children?: ReactNode;
}) {
  const current = selected ?? completed;
  const previous = navigation
    ? navigation.previous
    : current > 0
      ? current - 1
      : undefined;
  const next = navigation
    ? navigation.next
    : current < end
      ? current + 1
      : undefined;
  const unit = navigation?.unit ?? '周期';
  return (
    <ResultPanel
      title="仿真时间回放"
      label="仿真时间回放"
      className={controls.player}
    >
      {tools}
      <fieldset
        className={`${controls.controls} ${controls.playbackControls}`}
        aria-label="仿真回放控制"
      >
        <button
          type="button"
          className={controls.primary}
          disabled={!end}
          onClick={() => {
            if (!playing) onSelect(current >= end ? 0 : current);
            onPlayingChange(!playing);
          }}
        >
          {playing ? '暂停轨迹播放' : '播放轨迹'}
        </button>
        <button
          type="button"
          disabled={previous == null}
          onClick={() => previous != null && onSelect(previous)}
        >
          查看上一{unit}
        </button>
        <button
          type="button"
          disabled={next == null}
          onClick={() => next != null && onSelect(next)}
        >
          查看下一{unit}
        </button>
        <button
          type="button"
          disabled={selected == null || !completed}
          onClick={onFollow}
        >
          跟随最新周期
        </button>
        <label>
          播放速度{' '}
          <select
            value={speed}
            disabled={!end}
            onChange={(event) => onSpeedChange(Number(event.target.value))}
          >
            {speeds.map(([value, name]) => (
              <option key={value} value={value}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <strong aria-label="当前仿真时间">{position}</strong>
      </fieldset>
      {navigation ? (
        navigation.slider
      ) : (
        <input
          className={styles.slider}
          aria-label="选择仿真分钟"
          type="range"
          min={0}
          max={Math.max(end, current)}
          value={current}
          disabled={!end && !current}
          onInput={(event) => onSelect(Number(event.currentTarget.value))}
        />
      )}
      {children}
    </ResultPanel>
  );
}

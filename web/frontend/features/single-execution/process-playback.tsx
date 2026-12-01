'use client';

import { useState, type ComponentProps } from 'react';
import controls from '@/shared/ui/execution-controls.module.css';
import { PlanWindowSlider } from '../../shared/ui/plan-window-slider';
import { RunExecutionPlayback } from '@/shared/ui/run-execution-playback';

export function SingleProcessPlayback({
  windows,
  windowStart,
  ...playback
}: Omit<ComponentProps<typeof RunExecutionPlayback>, 'tools' | 'navigation'> & {
  windows: readonly { start: number; text: string }[];
  windowStart?: number;
}) {
  const [windowMode, setWindowMode] = useState(false);
  const minute = playback.selected ?? playback.completed;
  const byWindow = windowMode && windows.length > 0;
  const index = windows.findIndex(({ start }) => start === windowStart);
  const previous =
    index >= 0
      ? windows[index - 1]
      : windows.findLast(({ start }) => start + 1 <= minute);
  const next =
    index >= 0
      ? windows[index + 1]
      : windows.find(({ start }) => start + 1 > minute);
  function selectMode(byWindow: boolean) {
    if (byWindow === windowMode) return;
    playback.onPlayingChange(false);
    setWindowMode(byWindow);
  }

  return (
    <RunExecutionPlayback
      {...playback}
      tools={
        <fieldset
          className={`${controls.controls} ${controls.playbackControls}`}
          aria-label="回放定位方式"
        >
          <button
            type="button"
            aria-pressed={!byWindow}
            disabled={!windows.length}
            onClick={() => selectMode(false)}
          >
            按分钟
          </button>
          <button
            type="button"
            aria-pressed={byWindow}
            disabled={!windows.length}
            title={windows.length ? undefined : '暂无滚动窗口记录'}
            onClick={() => selectMode(true)}
          >
            按窗口
          </button>
        </fieldset>
      }
      navigation={
        byWindow
          ? {
              unit: '窗口',
              previous:
                windows.length > 1 && previous ? previous.start + 1 : undefined,
              next: windows.length > 1 && next ? next.start + 1 : undefined,
              slider: (
                <PlanWindowSlider
                  label="选择滚动规划窗口"
                  windows={windows}
                  selected={windowStart}
                  onSelect={(start) => playback.onSelect(start + 1)}
                />
              ),
            }
          : undefined
      }
      onPlayingChange={(playing) => {
        if (playing) setWindowMode(false);
        playback.onPlayingChange(playing);
      }}
    />
  );
}

'use client';

import { FastForward, Pause, Play, RotateCcw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Slider } from '@/components/ui/slider';

export function TimelinePlayback({
  label,
  positionLabel,
  nextLabel,
  basis,
  inline = false,
  playbackData,
  cursor,
  busy,
  playing,
  speed,
  onPositionChange,
  onPlayingChange,
  onSpeedChange,
}: {
  label?: string;
  positionLabel: string;
  nextLabel: string;
  basis: string;
  inline?: boolean;
  playbackData: readonly { time: string }[];
  cursor: number;
  busy: boolean;
  playing: boolean;
  speed: number;
  onPositionChange: (cursor: number) => void;
  onPlayingChange: (playing: boolean) => void;
  onSpeedChange: (speed: number) => void;
}) {
  const playbackActive = playing && cursor < playbackData.length - 1;
  return (
    <footer
      className={inline ? 'playback-bar playback-bar-inline' : 'playback-bar'}
      aria-label={label}
    >
      <div className="playback-controls">
        <Button
          disabled={!playbackData.length}
          aria-label="回到起点"
          variant="ghost"
          size="icon"
          onClick={() => {
            onPositionChange(0);
            onPlayingChange(false);
          }}
        >
          <RotateCcw />
        </Button>
        <Button
          disabled={playbackData.length < 2 || busy}
          aria-label={playbackActive ? '暂停回放' : '开始回放'}
          className="play-button"
          size="icon"
          onClick={() => {
            if (cursor >= playbackData.length - 1) onPositionChange(0);
            onPlayingChange(!playbackActive);
          }}
        >
          {playbackActive ? <Pause /> : <Play />}
        </Button>
        <Button
          disabled={!playbackData.length || cursor >= playbackData.length - 1}
          aria-label={nextLabel}
          variant="ghost"
          size="icon"
          onClick={() => {
            onPlayingChange(false);
            onPositionChange(Math.min(cursor + 1, playbackData.length - 1));
          }}
        >
          <FastForward />
        </Button>
        <button
          className="speed-button"
          aria-label={`回放速度 ${speed} 倍，点击切换`}
          type="button"
          disabled={!playbackData.length}
          onClick={() =>
            onSpeedChange(
              speed === 1 ? 5 : speed === 5 ? 15 : speed === 15 ? 60 : 1,
            )
          }
        >
          {speed}×
        </button>
      </div>
      <div className="timeline">
        <span>{playbackData[0]?.time ?? '—'}</span>
        <div className="timeline-track">
          <Slider
            aria-label={positionLabel}
            disabled={playbackData.length < 2}
            min={0}
            max={Math.max(1, playbackData.length - 1)}
            step={1}
            value={[Math.min(cursor, Math.max(0, playbackData.length - 1))]}
            onValueChange={(value) => {
              onPositionChange(typeof value === 'number' ? value : value[0]);
              onPlayingChange(false);
            }}
          />
        </div>
        <span>{playbackData.at(-1)?.time ?? '—'}</span>
      </div>
      <div className="current-time">
        <span>{basis}</span>
        <strong>{playbackData[cursor]?.time ?? '—'}</strong>
      </div>
    </footer>
  );
}

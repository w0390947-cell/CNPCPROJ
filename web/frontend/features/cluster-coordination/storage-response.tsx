'use client';

import { useMemo } from 'react';
import type { StorageEnergyEventResult } from '@/shared/api/generated/storage-energy-events';
import {
  storageDevices,
  storageEnergy,
  type DeviceState,
} from '@/shared/lib/device-energy';
import { EvidenceChart, type Curve } from '../../shared/ui/evidence-chart';
import plots from '../../shared/ui/evidence-chart.module.css';
import panel from '../../shared/ui/result-panel.module.css';
import {
  keyMinutes,
  recordedDeviceEnergy,
  type ExecutionView,
} from './run-model';

const colors = [
  'var(--plot-green, #53d8c1)',
  'var(--plot-blue, #82acff)',
  'var(--plot-orange, #f7bc73)',
];

function memberColor(index: number) {
  return colors[index] ?? `hsl(${Math.round(index * 137.508) % 360} 65% 45%)`;
}

export type ClusterStorageSelection = {
  id?: string;
  onSelect: (id: string | undefined) => void;
  events?: readonly StorageEnergyEventResult[] | null;
};

export function ClusterStorageResponse({
  execution,
  member,
  storage,
  minute,
  onSelect,
}: {
  execution: ExecutionView;
  member?: string;
  storage: ClusterStorageSelection;
  minute: number;
  onSelect: (minute: number) => void;
}) {
  const safety = execution.safety;
  const { series, minutes } = useMemo(() => {
    const steps = safety?.steps ?? [];
    return {
      minutes: [0, ...steps.map((step) => step.minute + 1)],
      series: (safety?.domain.regions ?? []).map((region, index) => ({
        region,
        samples: [region.initial, ...steps.map((step) => step.after[index])],
      })),
    };
  }, [safety]);
  const active = series.find(({ region }) => region.region === member);
  const events =
    storage.events?.filter((event) => event.region === member) ?? [];
  const name = (id: string) =>
    events.find((event) => event.device_id === id)?.device_name ?? id;
  const choices = active
    ? storageDevices(active.region.devices).filter(({ resource_id }) =>
        active.samples.some(
          (state) =>
            recordedDeviceEnergy(state, active.region.devices, resource_id) !=
            null,
        ),
      )
    : [];
  const device = choices.find(({ resource_id }) => resource_id === storage.id);
  const id = device?.resource_id;
  const deadlines = [
    ...new Set(
      events
        .filter(({ device_id }) => device_id === id)
        .map(({ deadline_minute }) => deadline_minute),
    ),
  ].sort((a, b) => a - b);
  const lastMinute = minutes.at(-1) ?? 0;
  const outsideReplay = deadlines.filter((deadline) => deadline > lastMinute);

  const aggregated = (
    sampleValue: (
      state: DeviceState | undefined,
      indices: number[],
    ) => number | null,
  ): Curve[] =>
    series.map(({ region, samples }, index) => {
      const indices = region.devices.resources.flatMap(({ kind }, i) =>
        kind === 'storage' ? [i] : [],
      );
      return {
        label: region.region,
        color: memberColor(index),
        values: samples.map((state) => sampleValue(state, indices)),
      };
    });
  const single = active && device && id != null;
  const powerIndex = single
    ? active.region.devices.resources.findIndex(
        ({ resource_id }) => resource_id === id,
      )
    : -1;
  const energyCurves: Curve[] = single
    ? [
        {
          label: name(id),
          color: colors[0],
          values: active.samples.map(
            (state) =>
              recordedDeviceEnergy(state, active.region.devices, id) ?? null,
          ),
        },
        ...(
          [
            ['物理下限', device.energy_mwh.low],
            ['物理上限', device.energy_mwh.high],
          ] as const
        ).map(([label, limit]) => ({
          label,
          color: colors[1],
          dashed: true,
          values: minutes.map(() => limit),
        })),
      ]
    : aggregated((state) => storageEnergy(state) ?? null);
  const powerCurves: Curve[] = single
    ? [
        {
          label: name(id),
          color: colors[0],
          values: active.samples.map(
            (state) => state?.p_mw[powerIndex] ?? null,
          ),
        },
      ]
    : aggregated((state, indices) => {
        if (
          !state ||
          !indices.length ||
          indices.some((index) => state.p_mw[index] == null)
        )
          return null;
        return indices.reduce((sum, index) => sum + state.p_mw[index], 0);
      });

  const chartPlayback = { minutes, selected: minute, onSelect };
  return (
    <div
      className={panel.assumptions}
      id="cluster-storage-response"
      tabIndex={-1}
    >
      {choices.length > 0 && (
        <div className={panel.fields}>
          <label>
            查看储能
            <select
              aria-label="选择成员储能设备"
              value={id ?? ''}
              onChange={(event) =>
                storage.onSelect(event.currentTarget.value || undefined)
              }
            >
              <option value="">按区域汇总</option>
              {choices.map(({ resource_id }) => (
                <option key={resource_id} value={resource_id}>
                  {name(resource_id)}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
      <div className={plots.grid}>
        <EvidenceChart
          {...chartPlayback}
          title="储能实际电量 / MWh"
          curves={energyCurves}
          markers={
            single
              ? deadlines.map((deadline) => ({
                  minute: deadline,
                  label: '电量目标',
                }))
              : keyMinutes(execution).map((minute) => ({ minute }))
          }
        />
        <EvidenceChart
          {...chartPlayback}
          title="储能实际功率 / MW（正放电、负充电）"
          curves={powerCurves}
        />
      </div>
      {outsideReplay.length > 0 && (
        <p>
          目标时刻尚无执行节点 ·{' '}
          {outsideReplay.map((deadline) => `第 ${deadline} 分钟末`).join('、')}
        </p>
      )}
    </div>
  );
}

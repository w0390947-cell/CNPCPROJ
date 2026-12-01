import type { StorageEnergyEventResult } from '@/shared/api/generated/storage-energy-events';
import {
  storageDevices,
  storageEnergy,
  totalStorageBounds,
  type DeviceState,
} from '@/shared/lib/device-energy';
import type { LiveCycle, LiveInitial } from '../../shared/api/simulation-live';
import { EvidenceChart, type Curve } from '../../shared/ui/evidence-chart';
import { executionColors as colors } from './presentation';

export function StorageEnergyChart({
  initial,
  cycles,
  resourceId,
  cursor,
  onSelect,
  events,
  terminalTolerance,
}: {
  initial: LiveInitial;
  cycles: readonly LiveCycle[];
  resourceId?: string;
  cursor: number;
  onSelect: (minute: number) => void;
  events?: readonly StorageEnergyEventResult[] | null;
  terminalTolerance?: number;
}) {
  const devices = storageDevices(initial.devices);
  const device =
    resourceId == null
      ? devices.length === 1
        ? devices[0]
        : undefined
      : devices.find((item) => item.resource_id === resourceId);
  if (!devices.length || (resourceId != null && !device)) return null;
  const id = device?.resource_id;
  const limits = device?.energy_mwh ?? totalStorageBounds(initial.devices);
  if (!limits) return null;
  const energy = (state: DeviceState) => {
    if (id != null) return storageEnergy(state, id) ?? null;
    return devices.every(
      ({ resource_id }) => storageEnergy(state, resource_id) != null,
    )
      ? (storageEnergy(state) ?? null)
      : null;
  };
  const minutes = [0, ...cycles.map(({ minute }) => minute)];
  const curves: Curve[] = [
    {
      label: id == null ? '储能合计电量' : '已记录电量',
      color: colors[2],
      values: [
        energy(initial.initial),
        ...cycles.map(({ row }) => energy(row.after)),
      ],
    },
    {
      label: '物理下限',
      color: colors[3],
      dashed: true,
      values: minutes.map(() => limits.low),
    },
    {
      label: '物理上限',
      color: colors[3],
      dashed: true,
      values: minutes.map(() => limits.high),
    },
  ];
  let markers: Array<{ minute: number; label: string }> = [];
  if (id != null && events != null) {
    const deadlines = new Set(
      events
        .filter((event) => event.device_id === id)
        .map((event) => event.deadline_minute),
    );
    markers = [...deadlines]
      .sort((a, b) => a - b)
      .map((minute) => ({ minute, label: '电量目标' }));
  } else if (id != null) {
    const primaryTask =
      initial.energy_task === undefined
        ? initial.domain?.energy_task
        : initial.energy_task;
    const task = [
      primaryTask,
      ...(initial.domain?.additional_energy_tasks ?? []),
    ].find(
      (item) =>
        item &&
        (item.resource_id === id ||
          (item.resource_id == null && devices.length === 1)),
    );
    const target = initial.storage_terminal_targets_mwh?.[id];
    const tolerance = terminalTolerance ?? 0;
    const bounds =
      task?.energy_mwh ??
      (target == null
        ? undefined
        : {
            low: Math.max(limits.low, target - tolerance),
            high: Math.min(limits.high, target + tolerance),
          });
    if (bounds) {
      markers = [
        { minute: task?.deadline_step ?? initial.total, label: '原任务截止 T' },
      ];
      curves.push(
        {
          label: '任务下限（截止时刻）',
          color: colors[1],
          dashed: true,
          values: minutes.map(() => bounds.low),
        },
        {
          label: '任务上限（截止时刻）',
          color: colors[1],
          dashed: true,
          values: minutes.map(() => bounds.high),
        },
      );
    }
  }
  return (
    <EvidenceChart
      title="储能电量 / MWh"
      minutes={minutes}
      curves={curves}
      markers={markers}
      selected={cursor}
      onSelect={onSelect}
    />
  );
}

import type {
  CaseLoadEvent,
  DeviceCommandEvent,
  RandomExecutionEvent,
  RenewableExecutionEvent,
  StorageEnergyEvent,
  SingleFleetProfile,
} from '@/shared/api/generated/research-case';

export type ExecutionEvent = RenewableExecutionEvent | RandomExecutionEvent;
export type EditorEvent =
  | CaseLoadEvent
  | ExecutionEvent
  | StorageEnergyEvent
  | DeviceCommandEvent;

export const eventTypes = [
  ['load_surge', '负荷升高'],
  ['load_drop', '负荷下降'],
  ['wind_surge', '风电突增'],
  ['pv_surge', '光伏突增'],
  ['wind_drop', '风电突降'],
  ['pv_drop', '光伏突降'],
  ['random_disturbance', '负荷和风光随机扰动'],
  ['storage_energy_target', '储能电量目标'],
  ['device_pq_command', '设备 P/Q 指令'],
] as const;

export type EditorEventType = EditorEvent['event_type'];

export function isLoadEvent(event: EditorEvent): event is CaseLoadEvent {
  return event.event_type === 'load_surge' || event.event_type === 'load_drop';
}

export function isEnergyEvent(event: EditorEvent): event is StorageEnergyEvent {
  return event.event_type === 'storage_energy_target';
}

export function isDeviceCommand(
  event: EditorEvent,
): event is DeviceCommandEvent {
  return event.event_type === 'device_pq_command';
}

export function commandDevices(profile?: SingleFleetProfile) {
  return [
    ...(profile?.wind ?? []),
    ...(profile?.pv ?? []),
    ...(profile?.storage ?? []),
    ...(profile?.svg ?? []),
  ];
}

export function eventLabel(type: EditorEventType) {
  return eventTypes.find(([id]) => id === type)?.[1];
}

export const randomChannels = [
  ['load_fraction', '负荷'],
  ['wind_fraction', '风电'],
  ['pv_fraction', '光伏'],
] as const;

export function createEvent(
  type: EditorEventType,
  target: string,
  clockMinute: number,
  periodMinutes: number,
  previous?: EditorEvent,
  storage?: { id: string; initial_mwh: number },
  commandDeviceId?: string,
): EditorEvent {
  const identity = {
    event_id: previous?.event_id ?? crypto.randomUUID(),
    target,
  };
  if (type === 'device_pq_command') {
    return {
      ...identity,
      event_type: type,
      device_id: commandDeviceId ?? '',
      start_minute: 0,
      validity_minutes: 1,
      p_mw: 0,
      q_mvar: 0,
    };
  }
  if (type === 'storage_energy_target') {
    return {
      ...identity,
      event_type: type,
      device_id: storage?.id ?? '',
      deadline_minute: periodMinutes,
      target_mwh: storage?.initial_mwh ?? 0,
      tolerance_mwh: 0.01,
    };
  }
  const rising =
    type === 'load_surge' || type === 'wind_surge' || type === 'pv_surge';
  if (type === 'load_surge' || type === 'load_drop') {
    const window =
      previous && isLoadEvent(previous)
        ? { start: previous.start, end: previous.end }
        : { start: clockMinute, end: clockMinute + periodMinutes };
    return {
      ...identity,
      ...window,
      event_type: type,
      time_axis: 'clock_minute',
      magnitude: rising ? 1.1 : 0.5,
    };
  }
  const window =
    previous &&
    !isLoadEvent(previous) &&
    !isEnergyEvent(previous) &&
    !isDeviceCommand(previous)
      ? { start_second: previous.start_second, end_second: previous.end_second }
      : { start_second: 0, end_second: 60 };
  return type === 'random_disturbance'
    ? {
        ...identity,
        ...window,
        event_type: type,
        load_fraction: 0.002,
        wind_fraction: 0.01,
        pv_fraction: 0.01,
      }
    : {
        ...identity,
        ...window,
        event_type: type,
        magnitude: rising ? 1.1 : 0.5,
      };
}

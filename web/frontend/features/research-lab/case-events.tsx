import { useEffect, useRef, useState } from 'react';
import type {
  CaseLoadEvent,
  DeviceCommandEvent,
  InventoryRegion,
  NetworkResearchCase,
  SingleFleetProfile,
  StorageEnergyEvent,
} from '@/shared/api/generated/research-case';
import {
  createEvent,
  commandDevices,
  eventLabel,
  eventTypes,
  isLoadEvent,
  isEnergyEvent,
  isDeviceCommand,
  type EditorEvent,
  type EditorEventType,
  type ExecutionEvent,
} from './case-event-model';
import {
  EventDeviceField,
  DeviceCommandFields,
  StorageEnergyFields,
  EventStrengthFields,
  EventTimeFields,
} from './case-event-fields';
import { emptyCaseHint, emptyValue } from './editor-empty';
import editor from './style.module.css';
import css from './case-events.module.css';

const maximumEvents = 20;

function eventWindow(event: EditorEvent) {
  const display = (value: number) =>
    Number.isFinite(value) ? value : emptyValue;
  if (isEnergyEvent(event)) return `第 ${display(event.deadline_minute)} 分钟结束`;
  if (isDeviceCommand(event)) return `起点后 ${display(event.start_minute)} 分钟 · 有效 ${display(event.validity_minutes)} 分钟`;
  return isLoadEvent(event)
    ? `当地日内 ${display(event.start)}–${display(event.end)} 分钟`
    : `起点后 ${display(event.start_second)}–${display(event.end_second)} 秒`;
}

function EventTypeSelect({
  label,
  value,
  change,
}: {
  label: string;
  value: EditorEventType;
  change: (type: EditorEventType) => void;
}) {
  return (
    <label className={css.field}>
      {label}
      <select
        value={value}
        onChange={(event) => {
          const type = eventTypes.find(
            ([id]) => id === event.currentTarget.value,
          )?.[0];
          if (type) change(type);
        }}
      >
        {eventTypes.map(([id, name]) => (
          <option key={id} value={id}>
            {name}
          </option>
        ))}
      </select>
    </label>
  );
}

export function CaseEvents({
  events,
  executionEvents,
  storageEnergyEvents,
  deviceCommandEvents = [],
  regions,
  profileFor,
  region,
  clock,
  readOnly,
  onChange,
}: {
  events: readonly CaseLoadEvent[];
  executionEvents: readonly ExecutionEvent[];
  storageEnergyEvents: readonly StorageEnergyEvent[];
  deviceCommandEvents?: readonly DeviceCommandEvent[];
  regions: readonly InventoryRegion[];
  profileFor: (regionId: string) => SingleFleetProfile | undefined;
  region?: string;
  clock?: Pick<SingleFleetProfile, 'start' | 'step_minutes'>;
  readOnly: boolean;
  onChange: (
    change: Pick<NetworkResearchCase, 'events' | 'execution_events' | 'storage_energy_events' | 'device_command_events'>,
  ) => void;
}) {
  const [newType, setNewType] = useState<EditorEventType>('load_surge');
  const list = useRef<HTMLDivElement>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  const pendingFocus = useRef<{ id?: string; expand?: boolean } | null>(null);
  const rows = [...events, ...executionEvents, ...storageEnergyEvents, ...deviceCommandEvents];
  const atLimit = rows.length >= maximumEvents;
  const energyRegion = region && profileFor(region)?.storage?.length
    ? region
    : regions.find(({ id }) => profileFor(id)?.storage?.length)?.id;
  const commandRegion = region && commandDevices(profileFor(region)).length
    ? region
    : regions.find(({ id }) => commandDevices(profileFor(id)).length)?.id;
  const start = clock?.start.match(/T(\d{2}):(\d{2})/);
  const clockMinute = start ? Number(start[1]) * 60 + Number(start[2]) : 0;

  useEffect(() => {
    const pending = pendingFocus.current;
    if (!pending) return;
    pendingFocus.current = null;
    const card = Array.from(
      list.current?.querySelectorAll<HTMLDetailsElement>(
        'details[data-event-id]',
      ) ?? [],
    ).find((element) => element.dataset.eventId === pending.id);
    if (card && pending.expand) card.open = true;
    const target = card?.querySelector('summary') ?? addButton.current;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [events, executionEvents, storageEnergyEvents, deviceCommandEvents]);

  function save(next: EditorEvent[]) {
    onChange({
      events: next.filter(isLoadEvent),
      execution_events: next.filter((event) => !isLoadEvent(event) && !isEnergyEvent(event) && !isDeviceCommand(event)),
      storage_energy_events: next.filter(isEnergyEvent),
      device_command_events: next.filter(isDeviceCommand),
    });
  }

  function replace(next: EditorEvent) {
    save(
      rows.map((event) => (event.event_id === next.event_id ? next : event)),
    );
  }

  function append(event: EditorEvent) {
    pendingFocus.current = { id: event.event_id, expand: true };
    save([...rows, event]);
  }

  function add() {
    const target = newType === 'storage_energy_target' ? energyRegion :
      newType === 'device_pq_command' ? commandRegion : region;
    if (target && clock && !atLimit) {
      append(
        createEvent(newType, target, clockMinute, clock.step_minutes ?? 15, undefined,
          profileFor(target)?.storage?.[0], commandDevices(profileFor(target))[0]?.id),
      );
    }
  }

  return (
    <fieldset className={css.events} disabled={readOnly || !region || !clock}>
      <legend className={css.visuallyHidden}>算例事件</legend>
      <div className={css.toolbar}>
        {!readOnly && (
          <div className={css.addControls}>
            <EventTypeSelect
              label="新增事件类型"
              value={newType}
              change={setNewType}
            />
            <button
              ref={addButton}
              type="button"
              className={editor.primary}
              disabled={atLimit || (newType === 'storage_energy_target' && !energyRegion) ||
                (newType === 'device_pq_command' && !commandRegion)}
              onClick={add}
            >
              添加事件
            </button>
          </div>
        )}
        <output className={css.count}>
          已编排 {rows.length} / {maximumEvents}
        </output>
      </div>
      {newType === 'storage_energy_target' && !energyRegion && region && (
        <p className={css.hint}>添加储能电量目标前，请先在算例中配置储能设备。</p>
      )}
      {newType === 'device_pq_command' && !commandRegion && region && (
        <p className={css.hint}>添加设备指令前，请先在算例中配置可调设备。</p>
      )}
      {rows.length > maximumEvents && (
        <p role="alert">
          当前共 {rows.length} 个事件，请调整至 {maximumEvents} 个以内再保存。
        </p>
      )}
      {rows.length === maximumEvents && (
        <p className={css.hint}>已达到事件上限。删除事件后可继续添加或复制。</p>
      )}
      {!rows.length && (
        <p className={css.empty}>
          {!region
            ? emptyCaseHint
            : !clock
              ? '当前算例暂无仿真时域。'
              : '此算例未编排事件。'}
        </p>
      )}
      <div className={css.eventList} ref={list}>
        {rows.map((event, index) => {
          const targetRegion = regions.find(({ id }) => id === event.target);
          const type = eventLabel(event.event_type);
          const target = targetRegion?.title ?? event.target;
          const timeRange = eventWindow(event);
          return (
            <details
              key={event.event_id}
              data-event-id={event.event_id}
              className={css.card}
            >
              <summary aria-label={`${type}，${target}，${timeRange}`}>
                <span className={css.summary}>
                  <strong>{type}</strong>
                  <span>{target}</span>
                  <span className={css.window}>{timeRange}</span>
                </span>
              </summary>
              <div className={css.eventEditor}>
                <fieldset className={css.group}>
                  <legend>类型与作用对象</legend>
                  <div className={css.fields}>
                    <EventTypeSelect
                      label="事件类型"
                      value={event.event_type}
                      change={(type) => {
                        replace(
                          createEvent(
                            type,
                            event.target,
                            clockMinute,
                            clock?.step_minutes ?? 15,
                            event,
                            profileFor(event.target)?.storage?.[0],
                            commandDevices(profileFor(event.target))[0]?.id,
                          ),
                        );
                      }}
                    />
                    <label className={css.field}>
                      目标区域
                      <select
                        value={event.target}
                        onChange={(change) => {
                          const target = change.currentTarget.value;
                          if (isEnergyEvent(event)) {
                            const device = profileFor(target)?.storage?.[0];
                            replace({ ...event, target, device_id: device?.id ?? '', target_mwh: device?.initial_mwh ?? 0 });
                            return;
                          }
                          if (isDeviceCommand(event)) {
                            replace({ ...event, target, device_id: commandDevices(profileFor(target))[0]?.id ?? '' });
                            return;
                          }
                          replace({
                            ...event,
                            target,
                            ...('device_id' in event
                              ? { device_id: null }
                              : {}),
                          });
                        }}
                      >
                        {regions.map(({ id, title }) => (
                          <option key={id} value={id}>
                            {title}
                          </option>
                        ))}
                      </select>
                    </label>
                    {!isLoadEvent(event) &&
                      !isEnergyEvent(event) &&
                      !isDeviceCommand(event) &&
                      event.event_type !== 'random_disturbance' && (
                        <EventDeviceField
                          event={event}
                          replace={replace}
                          profile={profileFor(event.target)}
                          region={targetRegion}
                        />
                      )}
                  </div>
                </fieldset>
                {isEnergyEvent(event) ? (
                  <StorageEnergyFields event={event} replace={replace} region={targetRegion}
                    profile={profileFor(event.target)} />
                ) : isDeviceCommand(event) ? (
                  <DeviceCommandFields event={event} replace={replace} region={targetRegion}
                    profile={profileFor(event.target)} />
                ) : (
                  <>
                    <EventTimeFields event={event} replace={replace} />
                    <EventStrengthFields event={event} replace={replace} />
                  </>
                )}
                {!readOnly && (
                  <div className={css.actions}>
                    <button
                      type="button"
                      disabled={atLimit}
                      onClick={() =>
                        append({ ...event, event_id: crypto.randomUUID() })
                      }
                    >
                      复制事件
                    </button>
                    <button
                      type="button"
                      className={css.remove}
                      onClick={() => {
                        pendingFocus.current = {
                          id: (rows[index + 1] ?? rows[index - 1])?.event_id,
                        };
                        save(
                          rows.filter(
                            ({ event_id }) => event_id !== event.event_id,
                          ),
                        );
                      }}
                    >
                      删除事件
                    </button>
                  </div>
                )}
              </div>
            </details>
          );
        })}
      </div>
    </fieldset>
  );
}

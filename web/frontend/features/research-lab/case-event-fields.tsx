import { useId } from 'react';
import type {
  InventoryRegion,
  DeviceCommandEvent,
  RandomExecutionEvent,
  RenewableExecutionEvent,
  SingleFleetProfile,
  StorageEnergyEvent,
} from '@/shared/api/generated/research-case';
import {
  isLoadEvent,
  commandDevices,
  randomChannels,
  type EditorEvent,
} from './case-event-model';
import { NumberBox } from './network';
import css from './case-events.module.css';

type EventFieldsProps = {
  event: EditorEvent;
  replace: (event: EditorEvent) => void;
};

export function StorageEnergyFields({
  event, replace, region, profile,
}: EventFieldsProps & { event: StorageEnergyEvent; region?: InventoryRegion; profile?: SingleFleetProfile }) {
  const devices = profile?.storage ?? [];
  return (
    <fieldset className={css.group}>
      <legend>储能电量目标</legend>
      <label className={css.field}>
        储能设备
        <select value={event.device_id} onChange={(change) => {
          const device = devices.find(({ id }) => id === change.currentTarget.value);
          if (device) replace({ ...event, device_id: device.id, target_mwh: device.initial_mwh });
        }}>
          {!devices.some(({ id }) => id === event.device_id) && <option value={event.device_id}>请选择储能设备</option>}
          {devices.map(({ id }) => <option key={id} value={id}>
            {region?.resources.find((resource) => resource.id === id)?.name ?? id}
          </option>)}
        </select>
      </label>
      <div className={css.numbers}>
        {([
          ['deadline_minute', '目标分钟'],
          ['target_mwh', '目标电量（MWh）'],
          ['tolerance_mwh', '允许偏差（MWh）'],
        ] as const).map(([key, label]) => (
          <label key={key} className={css.field}>
            {label}
            <NumberBox label={label} value={event[key]} change={(value) => replace({ ...event, [key]: value })} />
          </label>
        ))}
      </div>
      <p className={css.hint}>第 1 分钟结束时为仿真开始后 60 秒。到时电量须落在目标值 ± 允许偏差内。</p>
    </fieldset>
  );
}

export function EventDeviceField({
  event,
  replace,
  profile,
  region,
}: EventFieldsProps & {
  event: RenewableExecutionEvent;
  profile?: SingleFleetProfile;
  region?: InventoryRegion;
}) {
  const kind =
    event.event_type === 'wind_surge' || event.event_type === 'wind_drop'
      ? 'wind'
      : 'pv';
  const devices = profile?.[kind] ?? [];
  return (
    <label className={css.field}>
      目标设备
      <select
        value={event.device_id ?? ''}
        onChange={(change) => {
          replace({ ...event, device_id: change.currentTarget.value || null });
        }}
      >
        <option value="">全部同类设备</option>
        {devices.map(({ id }) => (
          <option key={id} value={id}>
            {region?.resources.find((resource) => resource.id === id)?.name ??
              id}
            （{id}）
          </option>
        ))}
      </select>
    </label>
  );
}

export function DeviceCommandFields({
  event, replace, region, profile,
}: EventFieldsProps & { event: DeviceCommandEvent; region?: InventoryRegion; profile?: SingleFleetProfile }) {
  const devices = commandDevices(profile);
  return (
    <fieldset className={css.group}>
      <legend>设备 P/Q 指令</legend>
      <label className={css.field}>
        指令设备
        <select value={event.device_id} onChange={(change) => replace({ ...event, device_id: change.currentTarget.value })}>
          {!devices.some(({ id }) => id === event.device_id) && <option value={event.device_id}>请选择设备</option>}
          {devices.map(({ id }) => (
            <option key={id} value={id}>{region?.resources.find((device) => device.id === id)?.name ?? id}（{id}）</option>
          ))}
        </select>
      </label>
      <div className={css.numbers}>
        {([
          ['start_minute', '下发分钟'],
          ['validity_minutes', '有效期（分钟）'],
          ['p_mw', '有功目标 P（MW）'],
          ['q_mvar', '无功目标 Q（Mvar）'],
        ] as const).map(([key, label]) => (
          <label key={key} className={css.field}>
            {label}
            <NumberBox label={label} value={event[key]} change={(value) => replace({ ...event, [key]: value })} />
          </label>
        ))}
      </div>
      <p className={css.hint}>以算例开始为第 0 分钟。有效期结束后由优化器接管。储能有功为负时表示充电。</p>
    </fieldset>
  );
}

type TimedEventFields = Omit<EventFieldsProps, 'event'> & { event: Exclude<EditorEvent, StorageEnergyEvent | DeviceCommandEvent> };

export function EventTimeFields({ event, replace }: TimedEventFields) {
  const planning = isLoadEvent(event);
  const basis = planning ? '当地日内分钟' : '相对算例起点的秒数';
  const hintId = useId();
  return (
    <fieldset className={css.group} aria-describedby={hintId}>
      <legend>
        起止时间 <small>{basis}</small>
      </legend>
      <div className={css.numbers}>
        {planning
          ? (
              [
                ['start', '开始分钟'],
                ['end', '结束分钟'],
              ] as const
            ).map(([key, label]) => (
              <label className={css.field} key={key}>
                {label}
                <NumberBox
                  label={label}
                  value={event[key]}
                  change={(value) => replace({ ...event, [key]: value })}
                />
              </label>
            ))
          : (
              [
                ['start_second', '开始秒'],
                ['end_second', '结束秒'],
              ] as const
            ).map(([key, label]) => (
              <label className={css.field} key={key}>
                {label}
                <NumberBox
                  label={label}
                  value={event[key]}
                  change={(value) => replace({ ...event, [key]: value })}
                />
              </label>
            ))}
      </div>
      <p id={hintId} className={css.hint}>
        {planning
          ? '以当地 00:00 为第 0 分钟，作用于此范围内开始的规划时段。跨午夜时可连续填写，例如 23:45 至次日 00:15 填 1425 至 1455。'
          : '从开始秒起生效，在结束秒恢复。边界与所选采样步长不对齐时，仿真采用 1 秒步长。'}
      </p>
    </fieldset>
  );
}

export function EventStrengthFields({ event, replace }: TimedEventFields) {
  if (event.event_type === 'random_disturbance') {
    return <RandomDisturbanceFields event={event} replace={replace} />;
  }
  const label = isLoadEvent(event) ? '负荷倍数' : '可用功率倍数';
  return (
    <fieldset className={css.group}>
      <legend>作用强度</legend>
      <div className={css.numbers}>
        <label className={css.field}>
          {label}
          <NumberBox
            label={label}
            value={event.magnitude ?? 1}
            change={(magnitude) => replace({ ...event, magnitude })}
          />
        </label>
      </div>
    </fieldset>
  );
}

function RandomDisturbanceFields({
  event,
  replace,
}: {
  event: RandomExecutionEvent;
  replace: (event: EditorEvent) => void;
}) {
  const hintId = useId();
  const seedId = useId();
  const correlationId = useId();
  return (
    <>
      <fieldset className={css.group} aria-describedby={hintId}>
        <legend>扰动幅度</legend>
        <div className={css.numbers}>
          {randomChannels.map(([key, title]) => {
            const label = title + '扰动幅度（%）';
            const fraction = event[key];
            return (
              <label className={css.field} key={key}>
                {label}
                <NumberBox
                  label={label}
                  placeholder="沿用背景"
                  value={fraction == null ? undefined : fraction * 100}
                  change={(value) =>
                    replace({
                      ...event,
                      [key]: Number.isFinite(value) ? value / 100 : null,
                    })
                  }
                />
              </label>
            );
          })}
        </div>
        <p className={css.hint} id={hintId}>
          留空沿用该通道的背景扰动，填 0 关闭该通道。至少填写一项。
        </p>
      </fieldset>
      <fieldset className={css.group}>
        <legend>随机过程参数</legend>
        <div className={css.numbers}>
          <label className={css.field} htmlFor={seedId}>
            扰动随机种子
            <NumberBox
              id={seedId}
              label="扰动随机种子"
              value={event.seed ?? 20261110}
              change={(seed) => replace({ ...event, seed })}
            />
          </label>
          <label className={css.field} htmlFor={correlationId}>
            扰动相关时间（秒）
            <NumberBox
              id={correlationId}
              label="扰动相关时间（秒）"
              value={event.correlation_seconds ?? 30}
              change={(correlation_seconds) =>
                replace({ ...event, correlation_seconds })
              }
            />
          </label>
        </div>
      </fieldset>
    </>
  );
}

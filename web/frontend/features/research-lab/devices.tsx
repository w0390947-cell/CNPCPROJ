import type { ResourceSpec } from '@/shared/api/generated/research-case';
import type { RegionDraft } from './client';
import { NumberBox } from './network';
import styles from './devices.module.css';

const deviceKinds = [
  ['wind', '风机'],
  ['pv', '光伏'],
  ['storage', '储能 PCS'],
  ['svg', 'SVG'],
] as const satisfies ReadonlyArray<readonly [ResourceSpec['kind'], string]>;

const powerFields = [
  ['p_max_mw', '额定有功 (MW)'],
  ['s_max_mva', '视在容量 (MVA)'],
  ['q_max_mvar', '无功上限 (Mvar)'],
] as const;

const storageFields = [
  [
    ['energy_mwh', '容量 (MWh)'],
    ['minimum_mwh', '最低电量 (MWh)'],
    ['initial_mwh', '初始电量 (MWh)'],
  ],
  [
    ['eta_charge', '充电效率'],
    ['eta_discharge', '放电效率'],
  ],
] as const;

const loadFields = [
  ['peak_mw', '峰值功率 (MW)'],
  ['power_factor', '功率因数'],
] as const;

type Props = {
  region: RegionDraft;
  change: (fn: (r: RegionDraft) => void) => void;
  disabledIds: string[];
  toggle: (id: string) => void;
  disabled: boolean;
};

export function Devices({
  region,
  change,
  disabledIds,
  toggle,
  disabled,
}: Props) {
  const buses = region.network.buses.map((bus) => (
    <option key={bus.bus_id}>{bus.bus_id}</option>
  ));
  const firstBus = region.network.buses[0]?.bus_id ?? '';

  function insert(kind: ResourceSpec['kind'], base?: ResourceSpec) {
    const resource_id =
      region.region_id + '_' + kind + '_' + crypto.randomUUID().slice(0, 8);
    change((r) => {
      r.resources.push({
        kind,
        bus_id: firstBus,
        p_max_mw: kind === 'svg' ? 0 : 1,
        s_max_mva: 1.1,
        q_max_mvar: kind === 'svg' || kind === 'wind' ? 1 : 0,
        capacity_provenance: '研发设定',
        ...base,
        resource_id,
      });
    });
  }

  function insertLoad() {
    change((r) => {
      r.loads.push({
        bus_id:
          r.network.buses.find(
            (bus) => !r.loads.some((load) => load.bus_id === bus.bus_id),
          )?.bus_id ?? firstBus,
        peak_mw: 0.1,
        power_factor: 0.95,
      });
    });
  }

  return (
    <fieldset
      className={styles.editor}
      disabled={disabled}
      aria-label="设备与负荷"
    >
      <section
        className={styles.section}
        aria-labelledby="research-devices-title"
      >
        <div className={styles.heading}>
          <h3 id="research-devices-title">设备及接入点</h3>
          <div className={styles.actions}>
            {deviceKinds.map(([kind, name]) => (
              <button key={kind} type="button" onClick={() => insert(kind)}>
                新增{name}
              </button>
            ))}
          </div>
        </div>
        <p className={styles.note}>
          每区域需要一台储能 PCS 和一台
          SVG，风机和光伏按接入母线建模。预检时核对设备集合。
        </p>
        {region.resources.length === 0 ? (
          <p className={styles.empty}>当前区域暂无设备。</p>
        ) : (
          <>
            <div
              className={`${styles.deviceGrid} ${styles.columns}`}
              aria-hidden="true"
            >
              <span>设备及投运状态</span>
              <span>接入母线</span>
              {powerFields.map(([key, label]) => (
                <span key={key}>{label}</span>
              ))}
            </div>
            <ul
              className={styles.list}
              aria-labelledby="research-devices-title"
            >
              {region.resources.map((device, index) => {
                const id = device.resource_id;
                const inService = !disabledIds.includes(id);
                const status = inService ? '投入运行' : '停运';
                return (
                  <li key={id} className={styles.item}>
                    <div className={styles.deviceGrid}>
                      <div className={styles.identity}>
                        <strong>
                          {
                            deviceKinds.find(
                              ([kind]) => kind === device.kind,
                            )?.[1]
                          }
                        </strong>
                        <label className={styles.serviceState}>
                          <input
                            type="checkbox"
                            aria-label={status + ' · ' + id}
                            checked={inService}
                            onChange={() => toggle(id)}
                          />
                          <span>{status}</span>
                        </label>
                        <code>{id}</code>
                      </div>
                      <label className={`${styles.field} ${styles.bus}`}>
                        <span className={styles.cellLabel}>接入母线</span>
                        <select
                          aria-label={id + ' 接入母线'}
                          value={device.bus_id}
                          onChange={(e) => {
                            const value = e.target.value;
                            change((r) => {
                              r.resources[index].bus_id = value;
                            });
                          }}
                        >
                          {buses}
                        </select>
                      </label>
                      {powerFields.map(([key, label]) => {
                        const fixed =
                          (key === 'q_max_mvar' &&
                            (device.kind === 'pv' ||
                              device.kind === 'storage')) ||
                          (key === 'p_max_mw' && device.kind === 'svg');
                        if (fixed)
                          return (
                            <div className={styles.field} key={key}>
                              <span className={styles.cellLabel}>{label}</span>
                              <span className={styles.fixedValue}>
                                0 <small>模型固定</small>
                              </span>
                            </div>
                          );
                        return (
                          <label className={styles.field} key={key}>
                            <span className={styles.cellLabel}>{label}</span>
                            <NumberBox
                              label={id + ' ' + label}
                              value={device[key]}
                              change={(value) =>
                                change((r) => {
                                  r.resources[index][key] = value;
                                })
                              }
                            />
                          </label>
                        );
                      })}
                    </div>
                    <div className={styles.deviceFooter}>
                      <details className={styles.provenance}>
                        <summary>
                          参数来源
                          <span className={styles.srOnly}>{' · ' + id}</span>
                        </summary>
                        {disabled ? (
                          <p>{device.capacity_provenance || '未填写'}</p>
                        ) : (
                          <textarea
                            aria-label={id + ' 参数来源'}
                            rows={4}
                            value={device.capacity_provenance ?? ''}
                            onChange={(e) => {
                              const value = e.target.value;
                              change((r) => {
                                r.resources[index].capacity_provenance = value;
                              });
                            }}
                          />
                        )}
                      </details>
                      <div className={styles.actions}>
                        <button
                          type="button"
                          aria-label={'复制 ' + id}
                          onClick={() => insert(device.kind, device)}
                        >
                          复制
                        </button>
                        <button
                          type="button"
                          className={styles.deleteButton}
                          aria-label={'删除 ' + id}
                          onClick={() => {
                            if (
                              confirm(
                                '删除 ' + id + '？已绑定曲线须移除或重绑。',
                              )
                            )
                              change((r) => {
                                r.resources.splice(index, 1);
                              });
                          }}
                        >
                          删除
                        </button>
                      </div>
                    </div>
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </section>

      <section
        className={styles.section}
        aria-labelledby="research-storage-title"
      >
        <div className={styles.heading}>
          <h3 id="research-storage-title">储能初态</h3>
        </div>
        <div className={styles.storage}>
          {storageFields.map((fields) => (
            <div className={styles.storageGroup} key={fields[0][0]}>
              {fields.map(([key, label]) => (
                <label key={key} className={styles.field}>
                  <span>{label}</span>
                  <NumberBox
                    label={label}
                    value={region.storage[key]}
                    change={(value) =>
                      change((r) => {
                        r.storage[key] = value;
                      })
                    }
                  />
                </label>
              ))}
            </div>
          ))}
        </div>
      </section>

      <section
        className={styles.section}
        aria-labelledby="research-loads-title"
      >
        <div className={styles.heading}>
          <h3 id="research-loads-title">负荷</h3>
          <div className={styles.actions}>
            <button type="button" onClick={insertLoad}>
              新增负荷
            </button>
          </div>
        </div>
        {region.loads.length === 0 ? (
          <p className={styles.empty}>当前区域暂无负荷。</p>
        ) : (
          <>
            <div
              className={`${styles.loadGrid} ${styles.columns}`}
              aria-hidden="true"
            >
              <span>接入母线</span>
              {loadFields.map(([key, label]) => (
                <span key={key}>{label}</span>
              ))}
              <span>操作</span>
            </div>
            <ul className={styles.list} aria-labelledby="research-loads-title">
              {region.loads.map((load, index) => (
                <li key={index} className={`${styles.item} ${styles.loadGrid}`}>
                  <label className={`${styles.field} ${styles.bus}`}>
                    <span className={styles.cellLabel}>接入母线</span>
                    <select
                      aria-label="负荷母线"
                      value={load.bus_id}
                      onChange={(e) => {
                        const value = e.target.value;
                        change((r) => {
                          r.loads[index].bus_id = value;
                        });
                      }}
                    >
                      {buses}
                    </select>
                  </label>
                  {loadFields.map(([key, label]) => (
                    <label className={styles.field} key={key}>
                      <span className={styles.cellLabel}>{label}</span>
                      <NumberBox
                        label={load.bus_id + ' ' + label}
                        value={load[key]}
                        change={(value) =>
                          change((r) => {
                            r.loads[index][key] = value;
                          })
                        }
                      />
                    </label>
                  ))}
                  <div className={`${styles.actions} ${styles.loadActions}`}>
                    <button
                      type="button"
                      className={styles.deleteButton}
                      aria-label={'删除 ' + load.bus_id + ' 的负荷'}
                      onClick={() => {
                        if (
                          confirm(
                            '删除 ' +
                              load.bus_id +
                              ' 的负荷？绑定的负荷曲线须另行处理。',
                          )
                        )
                          change((r) => {
                            r.loads.splice(index, 1);
                          });
                      }}
                    >
                      删除负荷
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          </>
        )}
      </section>
    </fieldset>
  );
}

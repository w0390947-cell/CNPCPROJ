import { useId, useState } from 'react';
import type {
  InstalledResource,
  InventoryRegion,
  JsonValue,
  SingleFleetProfile,
} from '@/shared/api/generated/research-case';
import { NumberBox } from './network';
import { EmptyTableRow, emptyValue } from './editor-empty';
import css from './style.module.css';

type Props = {
  region?: InventoryRegion;
  profile?: SingleFleetProfile;
  emptyMessage: string;
  change: (region: InventoryRegion, profile: SingleFleetProfile) => void;
};

const kinds = {
  wind: '风机',
  pv: '光伏',
  storage: '储能 PCS',
  svg: 'SVG',
} as const;
type Kind = keyof typeof kinds;

function entries(value: JsonValue | undefined): Record<string, JsonValue>[] {
  return Array.isArray(value)
    ? value.filter(
        (row): row is Record<string, JsonValue> =>
          !!row && typeof row === 'object' && !Array.isArray(row),
      )
    : [];
}

function appendBranch(
  region: InventoryRegion,
  profile: SingleFleetProfile,
  from: string,
  to: string,
  closed: boolean,
): [InventoryRegion, SingleFleetProfile] {
  const id = region.id + '_line_' + crypto.randomUUID().slice(0, 8);
  return [
    {
      ...region,
      branches: [
        ...region.branches,
        {
          name: id,
          start: from,
          end: to,
          rating_mva: 5,
          source: '用户填写的仿真支路',
        },
      ],
    },
    {
      ...profile,
      network: {
        ...profile.network,
        branches: [
          ...entries(profile.network.branches),
          {
            branch_id: id,
            from_bus_id: from,
            to_bus_id: to,
            kind: 'line',
            r_pu: 0.003,
            x_pu: 0.005,
            s_max_mva: 5,
            normally_in_service: closed,
            provenance: '新支路的阻抗和容量为可编辑的仿真假设。',
          },
        ],
      },
    },
  ];
}

export function FleetTopologyTools({
  region,
  profile,
  change,
  emptyMessage,
}: Props) {
  const [from, selectFrom] = useState('');
  const [to, selectTo] = useState('');
  const pcc =
    typeof profile?.network.pcc_bus_id === 'string'
      ? profile.network.pcc_bus_id
      : '';
  const parent = from || pcc;
  const buses = entries(profile?.network.buses);
  const branches = entries(profile?.network.branches);
  const active = profile
    ? (region?.nodes.filter(
        (node) => !profile.excluded_bus_ids?.includes(node.id),
      ) ?? [])
    : [];

  function addBus() {
    const parentNode = active.find((node) => node.id === parent);
    if (!region || !profile || !parentNode) return;
    const id = region.id + '_B' + crypto.randomUUID().slice(0, 8);
    const name = '母线 ' + (region.nodes.length + 1);
    const voltage = parentNode.voltage_kv ?? 10;
    change(
      ...appendBranch(
        {
          ...region,
          nodes: [
            ...region.nodes,
            { id, name, station: region.title, voltage_kv: voltage },
          ],
        },
        {
          ...profile,
          network: {
            ...profile.network,
            buses: [
              ...buses,
              { bus_id: id, name, nominal_voltage_kv: voltage },
            ],
          },
          p_load_mw: profile.p_load_mw.map((row) => [...row, 0]),
          q_load_mvar: profile.q_load_mvar.map((row) => [...row, 0]),
        },
        parent,
        id,
        true,
      ),
    );
  }

  function removeBranch(index: number) {
    const branch = branches[index];
    if (!region || !profile || !branch) return;
    const original = region.branches.findIndex(
      (row) =>
        (row.start === branch.from_bus_id && row.end === branch.to_bus_id) ||
        (row.start === branch.to_bus_id && row.end === branch.from_bus_id),
    );
    change(
      { ...region, branches: region.branches.filter((_, i) => i !== original) },
      {
        ...profile,
        network: {
          ...profile.network,
          branches: branches.filter((_, i) => i !== index),
        },
      },
    );
  }

  function removeBus(id: string, column: number) {
    if (!region || !profile) return;
    change(
      { ...region, nodes: region.nodes.filter((node) => node.id !== id) },
      {
        ...profile,
        network: {
          ...profile.network,
          buses: buses.filter((_, index) => column !== index),
        },
        p_load_mw: profile.p_load_mw.map((row) =>
          row.filter((_, index) => column !== index),
        ),
        q_load_mvar: profile.q_load_mvar.map((row) =>
          row.filter((_, index) => column !== index),
        ),
      },
    );
    if (from === id) selectFrom('');
    if (to === id) selectTo('');
  }

  return (
    <details>
      <summary>编辑母线与支路</summary>
      <fieldset disabled={!region || !profile}>
        <div className={css.inspectionTable}>
          <table>
            <thead>
              <tr>
                <th>母线</th>
                <th>额定电压 kV</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {!buses.length && (
                <EmptyTableRow
                  columns={3}
                  message={profile ? '暂无仿真母线' : emptyMessage}
                />
              )}
              {region &&
                profile &&
                buses.map((bus, index) => {
                  if (typeof bus.bus_id !== 'string') return null;
                  const id = bus.bus_id;
                  const name = typeof bus.name === 'string' ? bus.name : id;
                  const voltage = Number(bus.nominal_voltage_kv);
                  const canRemove =
                    id !== pcc &&
                    !region.branches.some(
                      (b) => b.start === id || b.end === id,
                    ) &&
                    !region.resources.some((item) => item.node === id);
                  return (
                    <tr key={id}>
                      <td>
                        <input
                          aria-label={id + ' 名称'}
                          value={name}
                          onChange={(event) => {
                            const nextName = event.target.value;
                            change(
                              {
                                ...region,
                                nodes: region.nodes.map((node) =>
                                  node.id === id
                                    ? { ...node, name: nextName }
                                    : node,
                                ),
                              },
                              {
                                ...profile,
                                network: {
                                  ...profile.network,
                                  buses: buses.map((row) =>
                                    row === bus
                                      ? { ...row, name: nextName }
                                      : row,
                                  ),
                                },
                              },
                            );
                          }}
                        />
                      </td>
                      <td>
                        <NumberBox
                          label={name + ' 电压'}
                          value={voltage}
                          change={(value) =>
                            change(
                              {
                                ...region,
                                nodes: region.nodes.map((node) =>
                                  node.id === id
                                    ? { ...node, voltage_kv: value }
                                    : node,
                                ),
                              },
                              {
                                ...profile,
                                network: {
                                  ...profile.network,
                                  buses: buses.map((row) =>
                                    row === bus
                                      ? { ...row, nominal_voltage_kv: value }
                                      : row,
                                  ),
                                },
                              },
                            )
                          }
                        />
                      </td>
                      <td>
                        <button
                          type="button"
                          disabled={!canRemove}
                          onClick={() => removeBus(id, index)}
                        >
                          删除
                        </button>
                      </td>
                    </tr>
                  );
                })}
            </tbody>
          </table>
        </div>
        <label>
          PCC 母线
          <select
            value={pcc}
            onChange={(event) => {
              if (!region || !profile) return;
              const id = event.target.value;
              change(
                {
                  ...region,
                  nodes: region.nodes.map((node) => ({
                    ...node,
                    external: node.id === id,
                  })),
                },
                { ...profile, network: { ...profile.network, pcc_bus_id: id } },
              );
            }}
          >
            {!active.length && <option value="">{emptyValue}</option>}
            {active.map((node) => (
              <option key={node.id} value={node.id}>
                {node.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          支路起点
          <select
            value={parent}
            onChange={(event) => selectFrom(event.target.value)}
          >
            {!active.length && <option value="">{emptyValue}</option>}
            {active.map((node) => (
              <option key={node.id} value={node.id}>
                {node.name}
              </option>
            ))}
          </select>
        </label>
        <button type="button" onClick={addBus}>
          添加相连母线
        </button>
        <label>
          支路终点
          <select value={to} onChange={(event) => selectTo(event.target.value)}>
            <option value="">选择终点</option>
            {active.map((node) => (
              <option key={node.id} value={node.id}>
                {node.name}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          disabled={!to || to === parent}
          onClick={() => {
            if (region && profile)
              change(...appendBranch(region, profile, parent, to, false));
          }}
        >
          添加常开支路
        </button>
        {branches.map(
          (branch, index) =>
            typeof branch.branch_id === 'string' && (
              <button
                type="button"
                key={branch.branch_id}
                onClick={() => removeBranch(index)}
              >
                删除 {branch.branch_id}
              </button>
            ),
        )}
      </fieldset>
    </details>
  );
}

function addResource(
  profile: SingleFleetProfile,
  device: InstalledResource,
): SingleFleetProfile {
  const { id, node: bus, kind } = device;
  if (kind === 'wind' || kind === 'pv')
    return {
      ...profile,
      [kind]: [
        ...(profile[kind] ?? []),
        { id, bus, available_mw: profile.purchase_price.map(() => 0) },
      ],
    };
  if (kind === 'storage')
    return {
      ...profile,
      storage: [
        ...(profile.storage ?? []),
        {
          id,
          bus,
          power_mw: 1,
          capacity_mwh: 2,
          initial_mwh: 1,
          minimum_mwh: 0.1,
          eta_charge: 0.95,
          eta_discharge: 0.95,
        },
      ],
    };
  return {
    ...profile,
    svg: [
      ...(profile.svg ?? []),
      { id, bus, s_mva: 1, low_mvar: -1, high_mvar: 1 },
    ],
  };
}

export function FleetDevices({ region, profile, change, emptyMessage }: Props) {
  const editorId = useId();
  const [kind, setKind] = useState<Kind>('wind');
  const active = profile
    ? (region?.nodes.filter(
        (node) => !profile.excluded_bus_ids?.includes(node.id),
      ) ?? [])
    : [];
  const [selectedBus, selectBus] = useState(active[0]?.id ?? '');
  const resources =
    region?.resources.filter((device) =>
      profile?.[device.kind]?.some((row) => row.id === device.id),
    ) ?? [];

  function updateResource(
    device: InstalledResource,
    item: Partial<InstalledResource>,
    input: Record<string, number | string | null> = {},
  ) {
    if (!region || !profile) return;
    const next = { ...device, ...item };
    change(
      {
        ...region,
        resources: region.resources.map((row) =>
          row.id === device.id ? next : row,
        ),
      },
      {
        ...profile,
        [device.kind]: (profile[device.kind] ?? []).map((row) =>
          row.id === device.id ? { ...row, ...input, bus: next.node } : row,
        ),
      },
    );
  }

  function add() {
    if (!region || !profile) return;
    const device: InstalledResource = {
      id: region.id + '_' + kind + '_' + crypto.randomUUID().slice(0, 8),
      kind,
      name: kinds[kind],
      node: selectedBus,
      source: '用户添加的仿真设备',
      capacity: kind === 'pv' ? 1000 : 1,
      energy_mwh: kind === 'storage' ? 2 : null,
    };
    change(
      { ...region, resources: [...region.resources, device] },
      addResource(profile, device),
    );
  }

  return (
    <fieldset disabled={!region || !profile}>
      <h3>仿真设备</h3>
      <div className={css.inspectionTable}>
        <table>
          <thead>
            <tr>
              <th>设备</th>
              <th>类型</th>
              <th>接入母线</th>
              <th>额定有功 MW 或额定无功 Mvar</th>
              <th>视在容量 MVA</th>
              <th>无功能力 Mvar</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {!resources.length && (
              <EmptyTableRow
                columns={7}
                message={profile ? '暂无仿真设备' : emptyMessage}
              />
            )}
            {region &&
              profile &&
              resources.map((device) => {
                const row = (profile[device.kind] ?? []).find(
                  (item) => item.id === device.id,
                );
                if (!row) return null;
                const scale = device.kind === 'pv' ? 1000 : 1;
                return (
                  <tr key={device.id}>
                    <td>
                      <input
                        aria-label={device.id + ' 名称'}
                        value={device.name}
                        onChange={(event) =>
                          updateResource(device, { name: event.target.value })
                        }
                      />
                    </td>
                    <td>{kinds[device.kind]}</td>
                    <td>
                      <select
                        aria-label={device.name + ' 母线'}
                        value={device.node}
                        onChange={(event) =>
                          updateResource(device, { node: event.target.value })
                        }
                      >
                        {active.map((node) => (
                          <option key={node.id} value={node.id}>
                            {node.name}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <NumberBox
                        label={device.name + ' 额定容量'}
                        value={device.capacity / scale}
                        change={(value) =>
                          updateResource(
                            device,
                            { capacity: value * scale },
                            'power_mw' in row ? { power_mw: value } : {},
                          )
                        }
                      />
                    </td>
                    <td>
                      <NumberBox
                        label={device.name + ' 视在容量'}
                        value={
                          'low_mvar' in row
                            ? row.s_mva
                            : (row.apparent_mva ?? device.capacity / scale)
                        }
                        change={(value) =>
                          updateResource(
                            device,
                            {},
                            'low_mvar' in row
                              ? { s_mva: value }
                              : { apparent_mva: value },
                          )
                        }
                      />
                    </td>
                    <td>
                      {'low_mvar' in row ? (
                        <>
                          <NumberBox
                            label={device.name + ' 无功下限'}
                            value={row.low_mvar}
                            change={(value) =>
                              updateResource(device, {}, { low_mvar: value })
                            }
                          />
                          <NumberBox
                            label={device.name + ' 无功上限'}
                            value={row.high_mvar}
                            change={(value) =>
                              updateResource(device, {}, { high_mvar: value })
                            }
                          />
                        </>
                      ) : (
                        <NumberBox
                          label={device.name + ' 无功限值'}
                          value={row.reactive_limit_mvar ?? 0}
                          change={(value) =>
                            updateResource(
                              device,
                              {},
                              { reactive_limit_mvar: value },
                            )
                          }
                        />
                      )}
                    </td>
                    <td>
                      <button
                        type="button"
                        onClick={() =>
                          change(
                            {
                              ...region,
                              resources: region.resources.filter(
                                (item) => item.id !== device.id,
                              ),
                            },
                            {
                              ...profile,
                              [device.kind]: (
                                profile[device.kind] ?? []
                              ).filter((item) => item.id !== device.id),
                            },
                          )
                        }
                      >
                        移除
                      </button>
                    </td>
                  </tr>
                );
              })}
          </tbody>
        </table>
      </div>
      <label>
        新增设备类型
        <select
          value={kind}
          onChange={(event) => setKind(event.target.value as Kind)}
        >
          {Object.entries(kinds).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
      </label>
      <label>
        新增设备接入点
        <select
          value={selectedBus}
          onChange={(event) => selectBus(event.target.value)}
        >
          {!active.length && <option value="">{emptyValue}</option>}
          {active.map((node) => (
            <option key={node.id} value={node.id}>
              {node.name}
            </option>
          ))}
        </select>
      </label>
      <button
        type="button"
        disabled={!active.some((node) => node.id === selectedBus)}
        onClick={add}
      >
        添加设备
      </button>
      <section>
        <h3>储能运行参数</h3>
        {!profile?.storage?.length && (
          <p>{profile ? '此算例未配置储能' : emptyMessage}</p>
        )}
        {(profile?.storage ?? []).map((row) => {
          const device = region?.resources.find((item) => item.id === row.id);
          if (!device) return null;
          return (
            <details key={row.id}>
              <summary>{device.name} 储能参数</summary>
              {(
                [
                  ['capacity_mwh', '容量 MWh', row.capacity_mwh],
                  ['initial_mwh', '初始电量 MWh', row.initial_mwh],
                  ['minimum_mwh', '最低电量 MWh', row.minimum_mwh],
                  ['eta_charge', '充电效率', row.eta_charge],
                  ['eta_discharge', '放电效率', row.eta_discharge],
                ] as const
              ).map(([key, label, value]) => (
                <label key={key}>
                  {label}
                  <NumberBox
                    label={device.name + ' ' + label}
                    value={value}
                    change={(next) =>
                      updateResource(
                        device,
                        key === 'capacity_mwh' ? { energy_mwh: next } : {},
                        { [key]: next },
                      )
                    }
                  />
                </label>
              ))}
            </details>
          );
        })}
      </section>
    </fieldset>
  );
}

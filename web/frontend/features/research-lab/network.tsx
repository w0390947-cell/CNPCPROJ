import { useMemo } from 'react';
import { SingleLineDiagram } from '@/shared/ui/single-line-diagram';
import type { RegionDraft } from './client';
import { focusEditorTarget, networkRowId } from './editor-navigation';

const deviceLabels = { wind: '风电', pv: '光伏', storage: '储能', svg: 'SVG' };

export function Diagram({
  region,
  selected,
  locate = false,
}: {
  region: RegionDraft;
  selected?: string;
  locate?: boolean;
}) {
  const topology = useMemo(
    () => ({
      pcc: region.network.pcc_bus_id,
      buses: region.network.buses.map((bus) => ({
        id: bus.bus_id,
        detail:
          [
            ...region.resources
              .filter((device) => device.bus_id === bus.bus_id)
              .map((device) => deviceLabels[device.kind]),
            region.loads.some((load) => load.bus_id === bus.bus_id) && '负荷',
          ]
            .filter(Boolean)
            .join(' · ') || bus.name,
      })),
      branches: region.network.branches.map((branch) => ({
        id: branch.branch_id,
        from: branch.from_bus_id,
        to: branch.to_bus_id,
        transformer: branch.kind === 'transformer',
        outOfService: branch.normally_in_service === false,
        detail: `${branch.kind === 'transformer' ? '变压器' : '线路'} · 容量 ${branch.s_max_mva} MVA`,
      })),
    }),
    [region.network, region.resources, region.loads],
  );
  return (
    <SingleLineDiagram
      key={region.region_id}
      label={locate ? '当前草稿径向网络单线图' : '算例单线图'}
      topology={topology}
      highlightedBus={selected}
      onLocate={
        locate
          ? ({ kind, id }) => focusEditorTarget(networkRowId(kind, id))
          : undefined
      }
    />
  );
}

export function NumberBox({
  value,
  change,
  label,
  id,
  disabled,
  placeholder,
}: {
  value: number | undefined;
  change: (v: number) => void;
  label: string;
  id?: string;
  disabled?: boolean;
  placeholder?: string;
}) {
  return (
    <input
      id={id}
      disabled={disabled}
      type="number"
      step="any"
      aria-label={label}
      placeholder={placeholder}
      value={value !== undefined && Number.isFinite(value) ? value : ''}
      onChange={(e) => change(e.currentTarget.valueAsNumber)}
    />
  );
}

type Props = {
  region: RegionDraft;
  bindings: readonly { target: string; filename: string }[];
  change: (fn: (r: RegionDraft) => void) => void;
};
export function NetworkEditor({ region, change, bindings }: Props) {
  const network = region.network;
  const options = network.buses.map((b, i) => (
    <option key={i}>{b.bus_id}</option>
  ));
  const busSelect = (
    value: string,
    label: string,
    write: (value: string) => void,
  ) => (
    <select
      aria-label={label}
      value={value}
      onChange={(e) => write(e.target.value)}
    >
      {options}
    </select>
  );
  return (
    <>
      <div>
        <label>
          PCC 母线{' '}
          {busSelect(network.pcc_bus_id, 'PCC 母线', (v) =>
            change((r) => {
              r.network.pcc_bus_id = v;
            }),
          )}
        </label>
        <label>
          基准容量 MVA{' '}
          <NumberBox
            label="基准容量"
            value={network.base_mva}
            change={(v) =>
              change((r) => {
                r.network.base_mva = v;
              })
            }
          />
        </label>
      </div>
      <h3>母线</h3>
      <table>
        <thead>
          <tr>
            <th>标识</th>
            <th>名称</th>
            <th>额定 kV</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {network.buses.map((b, i) => (
            <tr key={b.bus_id} id={networkRowId('bus', b.bus_id)} tabIndex={-1}>
              <td>{b.bus_id}</td>
              <td>
                <input
                  aria-label={b.bus_id + ' 名称'}
                  value={b.name}
                  onChange={(e) =>
                    change((r) => {
                      r.network.buses[i].name = e.target.value;
                    })
                  }
                />
              </td>
              <td>
                <NumberBox
                  label="额定电压"
                  value={b.nominal_voltage_kv ?? 0}
                  change={(v) =>
                    change((r) => {
                      r.network.buses[i].nominal_voltage_kv = v;
                    })
                  }
                />
              </td>
              <td>
                <button
                  onClick={() => {
                    const resources = region.resources
                      .filter((d) => d.bus_id === b.bus_id)
                      .map((d) => d.resource_id);
                    const affected = [
                      ...network.branches
                        .filter(
                          (l) =>
                            l.from_bus_id === b.bus_id ||
                            l.to_bus_id === b.bus_id,
                        )
                        .map((l) => l.branch_id),
                      ...resources,
                      ...region.loads
                        .filter((l) => l.bus_id === b.bus_id)
                        .map(() => '负荷'),
                      ...bindings
                        .filter(
                          (c) =>
                            c.target === b.bus_id ||
                            resources.includes(c.target),
                        )
                        .map((c) => c.filename),
                    ];
                    if (
                      window.confirm(
                        '删除 ' +
                          b.bus_id +
                          '？受影响的对象：' +
                          (affected.join('、') || '无') +
                          '。预检前请修正引用。',
                      )
                    )
                      change((r) => {
                        r.network.buses.splice(i, 1);
                      });
                  }}
                >
                  删除母线
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <button
        onClick={() => {
          const id = region.region_id + '_B' + crypto.randomUUID().slice(0, 8);
          change((r) => {
            r.network.buses.push({
              bus_id: id,
              name: '新增母线',
              nominal_voltage_kv: 35,
              provenance: '研发草稿',
            });
          });
        }}
      >
        新增母线
      </button>
      <details>
        <summary>支路明细（{network.branches.length}）</summary>
        <table>
          <thead>
            <tr>
              {[
                '标识',
                '类型及状态',
                '起点',
                '终点',
                'R / pu',
                'X / pu',
                '限额 / MVA',
                '变比 / pu',
                '操作',
              ].map((h) => (
                <th key={h}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {network.branches.map((b, i) => (
              <tr
                key={b.branch_id}
                id={networkRowId('branch', b.branch_id)}
                tabIndex={-1}
              >
                <td>{b.branch_id}</td>
                <td>
                  <select
                    aria-label="支路类型"
                    value={b.kind}
                    onChange={(e) =>
                      change((r) => {
                        r.network.branches[i].kind = e.target
                          .value as typeof b.kind;
                      })
                    }
                  >
                    <option value="line">线路</option>
                    <option value="transformer">变压器</option>
                  </select>
                  <label>
                    <input
                      type="checkbox"
                      checked={b.normally_in_service !== false}
                      onChange={(e) =>
                        change((r) => {
                          r.network.branches[i].normally_in_service =
                            e.target.checked;
                        })
                      }
                    />
                    投运
                  </label>
                </td>
                <td>
                  {busSelect(b.from_bus_id, '支路起点', (v) =>
                    change((r) => {
                      r.network.branches[i].from_bus_id = v;
                    }),
                  )}
                </td>
                <td>
                  {busSelect(b.to_bus_id, '支路终点', (v) =>
                    change((r) => {
                      r.network.branches[i].to_bus_id = v;
                    }),
                  )}
                </td>
                {(
                  ['r_pu', 'x_pu', 's_max_mva', 'fixed_tap_ratio'] as const
                ).map((k) => (
                  <td key={k}>
                    <NumberBox
                      label={b.branch_id + ' ' + k}
                      value={b[k] ?? 1}
                      change={(v) =>
                        change((r) => {
                          r.network.branches[i][k] = v;
                        })
                      }
                    />
                  </td>
                ))}
                <td>
                  <button
                    onClick={() => {
                      if (
                        window.confirm(
                          '删除 ' + b.branch_id + ' 及其关联开关？',
                        )
                      )
                        change((r) => {
                          r.network.branches.splice(i, 1);
                          r.network.switches = r.network.switches?.filter(
                            (s) => s.controlled_branch_id !== b.branch_id,
                          );
                        });
                    }}
                  >
                    删除支路
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <button
          onClick={() =>
            change((r) => {
              r.network.branches.push({
                branch_id: 'L_' + crypto.randomUUID().slice(0, 8),
                from_bus_id: r.network.pcc_bus_id,
                to_bus_id: r.network.buses.at(-1)?.bus_id ?? '',
                kind: 'line',
                r_pu: 0.003,
                x_pu: 0.005,
                s_max_mva: 5,
                provenance: '研发草稿',
              });
            })
          }
        >
          新增支路
        </button>
      </details>
    </>
  );
}

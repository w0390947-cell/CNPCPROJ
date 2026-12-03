import type {
  JsonValue,
  SingleFleetProfile,
} from '@/shared/api/generated/research-case';
import { NumberBox } from './network';
import { EmptyTableRow } from './editor-empty';
import css from './style.module.css';

type Props = {
  profile: SingleFleetProfile;
  edit: (change: Partial<SingleFleetProfile>) => void;
};
type OptionalProfile = Partial<Pick<Props, 'profile'>> &
  Pick<Props, 'edit'> & { emptyMessage: string };

function isRow(value: JsonValue): value is Record<string, JsonValue> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

const branchFields = [
  ['r_pu', '电阻 (pu)'],
  ['x_pu', '电抗 (pu)'],
  ['s_max_mva', '容量 (MVA)'],
  ['tap_ratio', '变比'],
] as const;

export function FleetBranches({
  profile,
  edit,
  emptyMessage,
}: OptionalProfile) {
  const branches = Array.isArray(profile?.network.branches)
    ? profile.network.branches.filter(isRow)
    : [];
  function change(index: number, values: Record<string, JsonValue>) {
    if (profile)
      edit({
        network: {
          ...profile.network,
          branches: branches.map((row, i) =>
            i === index ? { ...row, ...values } : row,
          ),
        },
      });
  }
  return (
    <div className={css.inspectionTable}>
      <h3>仿真支路和运行状态</h3>
      <table>
        <thead>
          <tr>
            <th>支路</th>
            <th>闭合</th>
            {branchFields.map(([key, label]) => (
              <th key={key}>{label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {!branches.length && !profile?.isolated_branches?.length && (
            <EmptyTableRow
              columns={branchFields.length + 2}
              message={profile ? '暂无仿真支路' : emptyMessage}
            />
          )}
          {branches.map((branch, i) => {
            const id =
              typeof branch.branch_id === 'string'
                ? branch.branch_id
                : `支路 ${i + 1}`;
            const provenance =
              typeof branch.provenance === 'string'
                ? branch.provenance
                : undefined;
            return (
              <tr key={id}>
                <th scope="row" title={provenance}>
                  {id}
                </th>
                <td>
                  <input
                    aria-label={`${id} 闭合`}
                    type="checkbox"
                    checked={branch.normally_in_service !== false}
                    onChange={(event) =>
                      change(i, { normally_in_service: event.target.checked })
                    }
                  />
                </td>
                {branchFields.map(([key, label]) => (
                  <td key={key}>
                    <NumberBox
                      label={`${id} ${label}`}
                      value={Number(branch[key] ?? 1)}
                      change={(value) => change(i, { [key]: value })}
                    />
                  </td>
                ))}
              </tr>
            );
          })}
          {profile?.isolated_branches?.map((branch) => (
            <tr key={branch.branch_id}>
              <th scope="row">{branch.branch_id}</th>
              <td>断开</td>
              <td colSpan={branchFields.length}>
                {branch.from_bus_id} ↔ {branch.to_bus_id}（末端退出计算）
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const storageFields = [
  ['initial_mwh', '初始电量 (MWh)'],
  ['minimum_mwh', '最低电量 (MWh)'],
  ['eta_charge', '充电效率'],
  ['eta_discharge', '放电效率'],
] as const;

export function FleetStorage({ profile, edit }: Props) {
  const storage = profile.storage ?? [];
  return (
    <div className={css.inspectionTable}>
      <h3>各套储能运行参数</h3>
      {storage.length === 0 ? (
        <p>此算例未配置储能。</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>设备</th>
              <th>接入点</th>
              {storageFields.map(([key, label]) => (
                <th key={key}>{label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {storage.map((device, index) => (
              <tr key={device.id}>
                <th scope="row">{device.id}</th>
                <td>{device.bus}</td>
                {storageFields.map(([key, label]) => (
                  <td key={key}>
                    <NumberBox
                      label={`${device.id} ${label}`}
                      value={device[key]}
                      change={(value) =>
                        edit({
                          storage: storage.map((item, i) =>
                            i === index ? { ...item, [key]: value } : item,
                          ),
                        })
                      }
                    />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

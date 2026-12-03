import type {
  FleetClusterLimits,
  InventoryRegion,
  NetworkResearchCase,
  SingleFleetProfile,
} from '@/shared/api/generated/research-case';
import { emptyCaseHint, emptyValue } from './editor-empty';
import { NumberBox } from './network';
import { InventorySummary } from './network-inventory-view';
import css from './case-parameters.module.css';

type MemberSource = Pick<
  NetworkResearchCase['member_cases'][number],
  'case_id' | 'input_sha256'
>;
type EditProfile = (patch: Partial<SingleFleetProfile>) => void;
type EditCluster = (patch: Partial<FleetClusterLimits>) => void;

export function CaseParameters({
  draft,
  profile,
  region,
  member,
  editTitle,
  editProfile,
  editCluster,
  selectRegion,
  openMember,
}: {
  draft?: NetworkResearchCase;
  profile?: SingleFleetProfile;
  region?: InventoryRegion;
  member?: MemberSource;
  editTitle: (title: string) => void;
  editProfile: EditProfile;
  editCluster: EditCluster;
  selectRegion: (index: number) => void;
  openMember: (member: MemberSource) => void;
}) {
  const limits = draft?.cluster_limits ?? undefined;
  const assumptions = Object.entries(profile?.assumptions ?? {});
  const regionStatus = draft ? '当前区域暂无仿真输入' : emptyCaseHint;
  const clusterStatus = !draft
    ? emptyCaseHint
    : draft.network.regions.length < 2
      ? '单微网算例不适用'
      : '暂无集群仿真参数';

  return (
    <div className={css.content}>
      <section className={css.card} aria-labelledby="case-information-heading">
        <h3 id="case-information-heading">算例信息</h3>
        <div className={css.identity}>
          <label className={css.field} htmlFor="research-case-title">
            <span>算例名称</span>
            <input
              id="research-case-title"
              maxLength={100}
              disabled={!draft}
              placeholder={emptyValue}
              value={draft?.title ?? ''}
              onChange={(event) => editTitle(event.currentTarget.value)}
            />
          </label>
          <div className={css.region}>
            <dl>
              <dt>当前编辑区域</dt>
              <dd>{region?.title ?? emptyValue}</dd>
            </dl>
            <details id="case-member-source">
              <summary>成员来源</summary>
              {member ? (
                <div className={css.memberSource}>
                  <dl>
                    <dt>成员版本</dt>
                    <dd>
                      <code>{member.input_sha256}</code>
                    </dd>
                  </dl>
                  <button type="button" onClick={() => openMember(member)}>
                    打开来源算例
                  </button>
                </div>
              ) : (
                <p className={css.hint}>
                  {limits ? '当前成员暂无关联的来源算例' : clusterStatus}
                </p>
              )}
            </details>
          </div>
        </div>
      </section>

      <div className={css.parameterCards}>
        <RegionParameters
          profile={profile}
          edit={editProfile}
          status={regionStatus}
        />
        <ClusterParameters
          limits={limits}
          edit={editCluster}
          status={clusterStatus}
        />
      </div>

      <section className={css.card} aria-labelledby="case-capacity-heading">
        <h3 id="case-capacity-heading">区域装机</h3>
        <InventorySummary
          catalog={draft?.network}
          region={region}
          select={selectRegion}
          emptyMessage={emptyCaseHint}
        />
      </section>

      <details className={css.disclosure}>
        <summary>输入来源和仿真假设</summary>
        <p className={css.hint}>
          用于说明取值依据和留档。计算读取上方的仿真参数及算例中的模型和曲线。
        </p>
        <div className={css.sourceNotes}>
          <section aria-labelledby="case-region-source-heading">
            <h4 id="case-region-source-heading">
              当前区域 · {region?.title ?? emptyValue}
            </h4>
            <fieldset disabled={!profile}>
              {assumptions.map(([key, value]) => (
                <label className={css.field} key={key}>
                  <span>{key}</span>
                  <textarea
                    rows={3}
                    value={value}
                    onChange={(event) =>
                      editProfile({
                        assumptions: {
                          ...profile?.assumptions,
                          [key]: event.currentTarget.value,
                        },
                      })
                    }
                  />
                </label>
              ))}
              {!assumptions.length && (
                <p className={css.hint}>
                  {profile ? '暂无来源说明' : regionStatus}
                </p>
              )}
            </fieldset>
          </section>
          <section aria-labelledby="case-cluster-source-heading">
            <h4 id="case-cluster-source-heading">整个集群</h4>
            <label className={css.field} htmlFor="fleet-cluster-source">
              <span>集群参数取值说明</span>
              <textarea
                id="fleet-cluster-source"
                rows={3}
                disabled={!limits}
                placeholder={limits ? undefined : clusterStatus}
                value={limits?.source ?? ''}
                onChange={(event) =>
                  editCluster({ source: event.currentTarget.value })
                }
              />
            </label>
          </section>
        </div>
      </details>
    </div>
  );
}

function ParameterNumber({
  id,
  label,
  unit,
  value,
  change,
}: {
  id: string;
  label: string;
  unit?: string;
  value?: number;
  change: (value: number) => void;
}) {
  return (
    <label className={css.field} htmlFor={id}>
      <span className={css.fieldTitle}>
        <span>{label}</span>
        {unit && <small>{unit}</small>}
      </span>
      <NumberBox
        id={id}
        label={unit ? `${label}（${unit}）` : label}
        value={value}
        change={change}
        placeholder={emptyValue}
      />
    </label>
  );
}

const gridConstraints = [
  ['pcc_min_mw', 'fleet-import-minimum', 'PCC 受电下限', 'MW'],
  ['pcc_max_mw', 'fleet-import-maximum', 'PCC 受电上限', 'MW'],
  ['min_voltage_pu', 'fleet-voltage-minimum', '电压下限', 'pu'],
  ['max_voltage_pu', 'fleet-voltage-maximum', '电压上限', 'pu'],
  ['min_power_factor', 'fleet-power-factor-minimum', '功率因数下限'],
] as const;

function RegionParameters({
  profile,
  edit,
  status,
}: {
  profile?: SingleFleetProfile;
  edit: EditProfile;
  status: string;
}) {
  const periods = profile?.purchase_price.length;
  const dailyLines = profile?.daily_power_factor_lines;

  function resize(next: number) {
    if (!profile || !Number.isInteger(next) || next < 1 || next > 96) return;
    const resizeRows = <T,>(rows: T[]) =>
      Array.from(
        { length: next },
        (_, i) => rows[Math.min(i, rows.length - 1)],
      );
    const devices = (kind: 'wind' | 'pv') =>
      (profile[kind] ?? []).map((row) => ({
        ...row,
        available_mw: resizeRows(row.available_mw),
      }));

    edit({
      purchase_price: resizeRows(profile.purchase_price),
      p_load_mw: resizeRows(profile.p_load_mw),
      q_load_mvar: resizeRows(profile.q_load_mvar),
      wind: devices('wind'),
      pv: devices('pv'),
    });
  }

  return (
    <section
      className={css.card}
      aria-labelledby="case-region-parameters-heading"
    >
      <h3 id="case-region-parameters-heading">当前区域参数</h3>
      <p className={css.hint}>{profile ? '适用于当前编辑区域' : status}</p>
      <fieldset className={css.groups} disabled={!profile}>
        <div className={css.group}>
          <h4>仿真时间</h4>
          <div className={`${css.fields} ${css.timeFields}`}>
            <label className={css.field} htmlFor="fleet-start-time">
              <span className={css.fieldTitle}>
                仿真起点 <small>含时区</small>
              </span>
              <input
                id="fleet-start-time"
                placeholder={emptyValue}
                value={profile?.start ?? ''}
                onChange={(event) => edit({ start: event.currentTarget.value })}
              />
            </label>
            <ParameterNumber
              id="fleet-period-count"
              label="时段数"
              unit="15 分钟/段"
              value={periods}
              change={resize}
            />
          </div>
          <p className={css.hint}>
            调整时段数会同步调整该区域的负荷、风光和电价曲线。
          </p>
        </div>
        <div className={css.group}>
          <h4>并网与电压约束</h4>
          <div className={css.fields}>
            {gridConstraints.map(([key, id, label, unit]) => (
              <ParameterNumber
                key={key}
                id={id}
                label={key === 'min_power_factor' && dailyLines?.length ? '集群成员功率因数下限' : label}
                unit={unit}
                value={
                  profile?.[key] ??
                  (profile && key === 'pcc_min_mw' ? 0 : undefined)
                }
                change={(value) => edit({ [key]: value })}
              />
            ))}
          </div>
          {!!dailyLines?.length && (
            <p className={css.hint}>
              单微网按各线路的微网侧端点计量，日平均下限和逐点告警线均为 0.90。
              {' '}考核线路为 {dailyLines.map((line) => line.label).join('、')}。
            </p>
          )}
        </div>
        <div className={css.group}>
          <h4>储能与滚动规划</h4>
          <div className={css.fields}>
            <ParameterNumber
              id="fleet-storage-throughput"
              label="储能吞吐费用"
              unit="元/MWh"
              value={profile?.storage_throughput_cny_per_mwh}
              change={(value) =>
                edit({ storage_throughput_cny_per_mwh: value })
              }
            />
            <ParameterNumber
              id="fleet-lookahead"
              label="滚动规划时段数"
              value={profile?.rolling_horizon_intervals ?? periods}
              change={(value) => edit({ rolling_horizon_intervals: value })}
            />
          </div>
        </div>
      </fieldset>
    </section>
  );
}

function ClusterParameters({
  limits,
  edit,
  status,
}: {
  limits?: FleetClusterLimits;
  edit: EditCluster;
  status: string;
}) {
  return (
    <section
      className={css.card}
      aria-labelledby="case-cluster-parameters-heading"
    >
      <h3 id="case-cluster-parameters-heading">集群参数</h3>
      <p className={css.hint}>{limits ? '适用于整个集群' : status}</p>
      <fieldset className={css.groups} disabled={!limits}>
        {limits?.network_objective && (
          <label className={css.field} htmlFor="fleet-cluster-voltage-budget">
            <span>平均电压平方偏差预算 <small>pu²</small></span>
            <input id="fleet-cluster-voltage-budget" type="number" min="0" step="any"
              placeholder="费用基线"
              defaultValue={limits.network_objective.voltage_budget_pu2 ?? ''}
              key={limits.network_objective.voltage_budget_pu2 ?? 'cost'}
              onBlur={({ currentTarget: input }) => {
                const previous = limits.network_objective;
                if (!previous) return;
                if (!input.validity.valid || input.valueAsNumber === 0) {
                  input.value = String(previous.voltage_budget_pu2 ?? '');
                  return;
                }
                const budget = input.value ? input.valueAsNumber : null;
                if (budget === (previous.voltage_budget_pu2 ?? null)) return;
                edit({ network_objective: {
                  ...previous,
                  method: budget === null ? 'economic_reference_v1' : 'loss_with_voltage_budget_v1',
                  voltage_budget_pu2: budget,
                  source: 'Web 算例设置',
                } });
              }}
            />
            <small>填写正数时，在该预算内最小化网损。留空时最小化购电及储能吞吐费用。</small>
          </label>
        )}
        <ParameterNumber
          id="fleet-cluster-import-limit"
          label="集群受电上限"
          unit="MW"
          value={limits?.import_limit_mw}
          change={(value) => edit({ import_limit_mw: value })}
        />
        <ParameterNumber
          id="fleet-cluster-min-power-factor"
          label="集群功率因数下限"
          value={limits?.min_power_factor}
          change={(value) => edit({ min_power_factor: value })}
        />
        <label className={css.field} htmlFor="fleet-cluster-startup-generation">
          <span>指定风光启动比例（可选）</span>
          <input id="fleet-cluster-startup-generation" type="number" min="0" max="1" step="any"
            placeholder="自动联合计算" defaultValue={limits?.startup_generation_fraction ?? ''}
            key={limits?.startup_generation_fraction ?? 'auto'}
            onBlur={({ currentTarget: input }) => {
              if (input.validity.valid)
                edit({ startup_generation_fraction: input.value ? input.valueAsNumber : null });
            }}
          />
          <small>取值 0 至 1，逐台填写的初始有功优先。</small>
        </label>
      </fieldset>
    </section>
  );
}

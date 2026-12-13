import { storageEnergy, totalStorageBounds } from '@/shared/lib/device-energy';
import type { SimulationResult } from '@/shared/api/simulation-client';
import type {
  Interval,
  RollingUpdate,
} from '@/shared/api/generated/cluster-execution';
import { Chart } from './run-chart';
import {
  metrics,
  number,
  reason,
  recoveryTasks,
  reserveNodes,
  sourceLabels,
  states,
  statusLabels,
} from './run-model';
import type { ExecutionView } from './run-model';
import { ClusterStorageResponse, type ClusterStorageSelection } from './storage-response';
import { NetworkTopology } from '@/features/single-execution';
import styles from '../../shared/ui/execution-workspace.module.css';
import { EvidenceTable, panelClassName, PlanningDecisionPanel, ResultPanel } from '../../shared/ui/result-panel';
import { PlanWindowSlider } from '../../shared/ui/plan-window-slider';
import plots from '../../shared/ui/evidence-chart.module.css';
import panel from '../../shared/ui/result-panel.module.css';

export function Badge({ status }: { status?: string | null }) {
  return (
    <span className={styles.badge} data-status={status}>
      {statusLabels[status ?? ''] ?? status ?? '未记录'}
    </span>
  );
}
const bounds = (v?: Interval | null, digits = 4) =>
  v ? `${number(v.low, digits)}—${number(v.high, digits)}` : '未记录';

export function ExecutionCoverage({
  result,
  total,
}: {
  result: SimulationResult;
  total?: number;
}) {
  const e = result.cluster_execution;
  const windows = e?.rolling_updates;
  const { completed, economic, backup, adopted, replayed, status } =
    metrics(result);
  const progress =
    completed == null
      ? '—'
      : `${completed}${total == null ? '' : ` / ${total}`}`;
  const certified = e?.safety?.steps?.filter(
    (s) =>
      (e.safety?.domain.regions.length ?? 0) > 0 &&
      s.external_continuation !== 'unproven' &&
      s.path.networks.length === e.safety?.domain.regions.length &&
      s.path.networks.every((n) => n.certified),
  ).length;
  const observations = e ? reserveNodes(e) : [];
  const unknown = observations
    .filter((c) => c.status === 'unknown')
    .map((c) => c.start_minute);
  const last = observations.at(-1);
  return (
    <section className={panelClassName}>
      <h2 className={panel.title}>执行覆盖与证明范围</h2>
      <div className={panel.disclosureBody}>
        {status && (
          <p>
            执行校核 <Badge status={status} />
          </p>
        )}
        <dl
          className={`${panel.facts} ${panel.planMetrics} ${panel.compactFacts}`}
        >
          {[
            ['完成执行区间', progress],
            [
              '经济 / 后备动作',
              completed == null ? '—' : `${economic} / ${backup}`,
            ],
            [
              e?.algorithm_version === 'fleet-joint-interval-v1' ? '有经济动作的窗口' : '滚动窗口采纳',
              windows?.length ? `${adopted} / ${windows.length}` : '—',
            ],
            [
              '序列化证据回放',
              replayed != null
                ? `${replayed} 个状态`
                : result?.patent2_evidence
                  ? '未完成'
                  : result
                    ? '未记录'
                    : '—',
            ],
          ].map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
        {e ? (
          <div className={styles.twoColumns}>
            <div>
              <h3 className={panel.subheading}>已经证明的部分</h3>
              <p>
                {certified == null
                  ? '本次结果未记录连续网络证书。'
                  : `返回记录中，${certified} 个已执行区间的全部成员连续网络证书均通过。`}
              </p>
              {result?.patent2_evidence && (
                <p>
                  序列化证据回放只核验已执行状态。备用调用资格与各项服务指标以各自的校核记录为准。
                </p>
              )}
            </div>
            <div>
              <h3 className={panel.subheading}>需要区分的部分</h3>
              <p>
                {!e.reserve_observations?.length
                  ? '本次没有完整备用观测记录，不能判断各节点调用资格。'
                  : unknown.length
                    ? `完整备用证书在 ${unknown.join('、')} min 节点暂未获证明。`
                    : '返回记录中没有暂未获证明的备用观测节点。'}
                末次记录：
                <Badge status={last?.status} />
              </p>
              <p>
                认证后备动作用于保持可行执行；采用后备时，不能把这段执行解释成经济
                P/Q 目标已经跟踪成功。总体 unknown
                表示证明不完整，并不自动等于发生安全越限。
              </p>
            </div>
          </div>
        ) : (
          <p className={styles.muted}>本次结果未记录执行覆盖证据。</p>
        )}
        {e?.safety?.failure && (
          <p className={styles.error}>
            执行停止原因：{reason(e.safety.failure)}
          </p>
        )}
        {result?.patent2_evidence?.replay_error && (
          <p className={styles.error}>
            回放验证未完成：{result.patent2_evidence.replay_error}
          </p>
        )}
      </div>
    </section>
  );
}

function windowAdoption(window: RollingUpdate, steps?: NonNullable<ExecutionView['safety']>['steps']) {
  if (steps) {
    const recorded = steps.slice(window.start_minute, window.end_minute);
    if (!recorded.length) return '尚无执行反馈';
    const economic = recorded.filter((step) => step.source === 'economic').length;
    return `经济动作 ${economic} / 已执行 ${recorded.length} 分钟`;
  }
  if (window.adopted) return '已采用';
  if (window.continuation_available) return '采用认证后备';
  return window.adopted === false ? '未采用' : '未记录';
}

export function Rolling({
  execution: e,
  minute,
  onSelect,
  emptyLabel,
  joint = false,
}: {
  execution?: ExecutionView;
  minute: number;
  onSelect: (n: number) => void;
  emptyLabel: string;
  joint?: boolean;
}) {
  const windows = e?.rolling_updates ?? [];
  const steps = joint ? e?.safety?.steps ?? [] : undefined;
  const intervalStart = Math.max(0, minute - 1);
  const window = windows.find(
    (w) => intervalStart >= w.start_minute && intervalStart < w.end_minute,
  );
  const windowMembers = new Set([
    ...Object.keys(window?.initial_energy_mwh ?? {}),
    ...Object.keys(window?.p_target_mw ?? {}),
    ...Object.keys(window?.q_target_mvar ?? {}),
  ]);
  const step = minute > 0 ? e?.safety?.steps?.[minute - 1] : undefined;
  const response = step?.minute === intervalStart ? step : undefined;
  const planningReason = window?.reason && reason(window.reason);
  const executionReason = response?.reason && reason(response.reason);
  const reasons = [
    planningReason && `规划记录 · ${planningReason}`,
    executionReason && executionReason !== planningReason && `执行记录 · ${executionReason}`,
  ].filter((text): text is string => Boolean(text));
  const decision = response
    ? `本区间采用${sourceLabels[response.source]} · ${intervalStart}—${minute} min`
    : window ? '所选周期尚无执行记录。' : undefined;
  return (
    <PlanningDecisionPanel
      id="cluster-planning"
      navigation={
        <PlanWindowSlider
          label="选择滚动规划窗口"
          selected={window?.start_minute}
          windows={windows.map(({ start_minute, end_minute, status }) => ({
            start: start_minute,
            text: `${start_minute}–${end_minute} 分钟 · ${statusLabels[status] ?? status}`,
          }))}
          onSelect={(start) => onSelect(start + 1)}
        />
      }
      emptyLabel={windows.length ? '当前位置未记录对应的滚动窗口。' : emptyLabel}
      summary={window && `选中窗口 ${window.start_minute}—${window.end_minute} min · ${windowAdoption(window, steps)}`}
      status={window && { code: window.status, label: statusLabels[window.status] ?? window.status }}
      decision={decision}
      reasons={reasons}
      detailsLabel="窗口列表与规划明细"
      details={windows.length > 0 && (
        <>
            <p>
              {joint ? '含经济动作' : '已采用'} {windows.filter((row) => row.adopted).length} 个窗口 · 更新间隔{' '}
              {e?.policy.update_minutes ?? '未记录'} 分钟
            </p>
            <ol className={styles.workflow}>
              <li>读取本窗口真实设备状态与电量</li>
              <li>{joint ? '联合求解成员区域 P/Q 计划' : '成员区域 P/Q 分布式协调'}</li>
              <li>严格区域模型与联合条件检查</li>
              <li>采纳可用计划，或继续认证后备</li>
              <li>分钟执行后反馈实际状态</li>
            </ol>
            <p>
              规划展望上限为 {e?.policy.horizon_minutes ?? '—'}{' '}
              分钟；每次只使用剩余研究时段。计划采纳须满足后续执行及安全条件。
            </p>
            <EvidenceTable label="滚动规划窗口">
              <thead>
                <tr>
                  <th>执行窗口</th>
                  <th>规划末端</th>
                  {!joint && <th>ADMM 迭代数</th>}
                  <th>计划采纳</th>
                  <th>执行反馈</th>
                  <th>窗口状态</th>
                  <th>实际决定原因</th>
                </tr>
              </thead>
              <tbody>
                {windows.map((w) => (
                  <tr
                    id={`cluster-window-${w.start_minute}`}
                    tabIndex={-1}
                    key={w.start_minute}
                    data-selected={window === w}
                  >
                    <td>
                      <button onClick={() => onSelect(w.start_minute + 1)}>
                        {w.start_minute}—{w.end_minute} min
                      </button>
                    </td>
                    <td>{w.horizon_end_minute} min</td>
                    {!joint && <td>{w.admm_iterations ?? '未记录'}</td>}
                    <td>{windowAdoption(w, steps)}</td>
                    <td>
                      {Object.keys(w.actual_end_energy_mwh ?? {}).length
                        ? '已记录'
                        : '未记录'}
                    </td>
                    <td>
                      <Badge status={w.status} />
                    </td>
                    <td className={panel.tableText}>
                      {reason(w.reason)}
                      {Object.entries(w.regional_checks ?? {}).flatMap(
                        ([member, checks]) =>
                          checks
                            .filter((check) => check.status === 'violated')
                            .map((check) => (
                              <p key={member + '-' + check.code}>
                                {member} · {check.label} · 未通过 {check.reason}
                              </p>
                            )),
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </EvidenceTable>
            {window && (
              <>
                <h3 className={panel.subheading}>
                  选中窗口 {window.start_minute}—{window.end_minute}{' '}
                  min：计划与真实反馈
                </h3>
                {window.network_objectives && (
                  <p>
                    标称计划覆盖至第 {window.horizon_end_minute} 分钟。独立交流复算得到平均电压平方偏差{' '}
                    {window.network_objectives.mean_voltage_deviation_pu2.toFixed(8)} pu²，有功网损{' '}
                    {window.network_objectives.active_loss_mwh.toFixed(6)} MWh。
                  </p>
                )}
                <EvidenceTable label="所选窗口计划与实际反馈">
                  <thead>
                    <tr>
                      <th>区域</th>
                      <th>真实初值 / MWh</th>
                      <th>末端参考 / MWh</th>
                      <th>窗口实际末电量 / MWh</th>
                      <th>P 参考序列 / MW</th>
                      <th>Q 参考序列 / Mvar</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Array.from(windowMembers, (r) => (
                      <tr key={r}>
                        <td>{r}</td>
                        <td>{number(window.initial_energy_mwh?.[r])}</td>
                        <td>{number(window.terminal_target_mwh?.[r])}</td>
                        <td>{number(window.actual_end_energy_mwh?.[r])}</td>
                        <td>
                          {window.p_target_mw?.[r]
                            ?.map((v) => number(v))
                            .join(' / ') ?? '未记录'}
                        </td>
                        <td>
                          {window.q_target_mvar?.[r]
                            ?.map((v) => number(v))
                            .join(' / ') ?? '未记录'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </EvidenceTable>
                <p className={styles.muted}>
                  参考序列使用窗口记录的时间轴。窗口采纳状态见上表。
                </p>
              </>
            )}
        </>
      )}
    />
  );
}

export function Devices({
  execution: e,
  minute,
  loadBuses,
  member,
  storage,
  onInspectMember,
  onSelect,
  animated,
}: {
  execution: ExecutionView;
  minute: number;
  loadBuses?: ReadonlySet<string>;
  member?: string;
  storage: ClusterStorageSelection;
  onInspectMember: (name: string) => void;
  onSelect: (n: number) => void;
  animated: boolean;
}) {
  const domain = e.safety?.domain,
    steps = e.safety?.steps ?? [],
    current = states(e, minute);
  const step = steps.find((s) => s.minute + 1 === minute),
    regions = domain?.regions ?? [];
  const measured = e.measurements.filter(
    (row) => !member || row.region === member,
  );
  return (
    <div className={styles.stack} id="cluster-device-response" tabIndex={-1}>
      <section className={panelClassName} aria-label="成员 PCC 对照">
        <h2 className={panel.title}>成员 PCC 对照 · {minute} min 完成节点</h2>
        <EvidenceTable label="所选周期成员 PCC 对照">
          <thead>
            <tr>
              <th>查看成员设备</th>
              <th>P 目标 / MW</th>
              <th>P 响应 / MW</th>
              <th>P 偏差 / MW</th>
              <th>Q 目标 / Mvar</th>
              <th>Q 响应 / Mvar</th>
              <th>Q 偏差 / Mvar</th>
            </tr>
          </thead>
          <tbody>
            {regions.map(({ region }) => {
              const record = e.measurements.find((r) => r.region === region);
              const index = record?.time_minutes?.indexOf(minute - 1) ?? -1;
              const p = record?.p_mw?.[index];
              const pTarget = record?.p_target_mw?.[index];
              const q = record?.q_mvar?.[index];
              const qTarget = record?.q_target_mvar?.[index];
              return (
                <tr key={region}>
                  <th scope="row">
                    <button
                      type="button"
                      aria-pressed={member === region}
                      onClick={() => onInspectMember(region)}
                    >
                      {region}
                    </button>
                  </th>
                  <td>{number(pTarget)}</td>
                  <td>{number(p)}</td>
                  <td>
                    {number(p != null && pTarget != null ? p - pTarget : null)}
                  </td>
                  <td>{number(qTarget)}</td>
                  <td>{number(q)}</td>
                  <td>
                    {number(q != null && qTarget != null ? q - qTarget : null)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </EvidenceTable>
        <small>偏差 = 响应 − 目标。— 表示该节点未记录对应值。</small>
      </section>
      <section className={panelClassName}>
        <h2 className={panel.title}>分钟执行：指令 → 设备响应 → 电量积分</h2>
        <p>
          当前查看 <b>{minute} min 完成节点</b>。
          {minute === 0
            ? '这是执行前的真实初始状态。'
            : `对应 ${minute - 1}→${minute} min 区间。`}{' '}
          {step && (
            <>
              <Badge status={sourceLabels[step.source]} /> {reason(step.reason)}
            </>
          )}
        </p>
        <ClusterStorageResponse
          execution={e}
          member={member}
          storage={storage}
          minute={minute}
          onSelect={onSelect}
        />
        <p className={styles.muted}>
          曲线连接实际记录的分钟节点，连线只用于阅读；连续安全结论取自后端区间证书。
        </p>
      </section>
      <section className={panelClassName}>
        <h2 className={panel.title}>区域 PCC：经济目标与实际响应</h2>
        <p>
          每个区间的 PCC 响应显示在该分钟的完成节点，与设备电量对齐。后备区间可能偏离原经济目标。
        </p>
        {measured.map((r) => {
          const indices = new Map(
            r.time_minutes?.map((start, index) => [start + 1, index]),
          );
          return (
            <section className={panel.subsection} key={r.region}>
              <h3>{r.region} · P/Q 跟踪曲线</h3>
              <div className={panel.assumptions}>
                <div className={plots.grid}>
                  {(['p', 'q'] as const).map((axis) => {
                    const values = r[axis === 'p' ? 'p_mw' : 'q_mvar'] ?? [],
                      targets =
                        r[axis === 'p' ? 'p_target_mw' : 'q_target_mvar'] ?? [];
                    const series = (v: (number | null)[]) =>
                      Array.from({ length: steps.length + 1 }, (_, m) => {
                        const i = indices.get(m);
                        return i == null ? null : (v[i] ?? null);
                      });
                    return (
                      <Chart
                        key={axis}
                        title={`${r.region} · ${axis.toUpperCase()} / ${axis === 'p' ? 'MW' : 'Mvar'}`}
                        minute={minute}
                        onSelect={onSelect}
                        curves={[
                          {
                            label: '实际响应',
                            color: 'var(--plot-green, #53d8c1)',
                            values: series(values),
                          },
                          {
                            label: '原经济目标',
                            color: 'var(--plot-orange, #f7bc73)',
                            values: series(targets),
                            dashed: true,
                          },
                        ]}
                      />
                    );
                  })}
                </div>
                <p className={styles.muted}>
                  目标缺失时保留空缺，不把后备动作替换成新的经济目标。
                </p>
              </div>
            </section>
          );
        })}
      </section>
      {regions.map((r, i) =>
        member && r.region !== member ? null : (
          <section className={panelClassName} key={r.region}>
            <h2
              className={panel.title}
              id={member === r.region ? 'cluster-member-devices' : undefined}
              tabIndex={-1}
            >
              {r.region} 设备响应 <small>完成节点 {minute} min</small>
            </h2>
            <p>
              实际电量 <b>{number(storageEnergy(current[i]))} MWh</b> · 本区间变化{' '}
              <b>
                {step
                  ? number(
                      (storageEnergy(step.after[i]) ?? Number.NaN) - (storageEnergy(step.before[i]) ?? Number.NaN),
                      6,
                    )
                  : '—'}{' '}
                MWh
              </b>{' '}
              · 边界 {bounds(totalStorageBounds(r.devices))} MWh
            </p>
            <p>
              充电按 ηc 积分、放电按 1/ηd
              积分；跨零时由后端分段计算。此处显示实际积分结果，不以指令功率代替设备响应。
            </p>
            <EvidenceTable label="所选周期设备响应">
              <thead>
                <tr>
                  <th>设备 / 母线</th>
                  <th>P 指令 / MW</th>
                  <th>P 响应前 → 后 / MW</th>
                  <th>Q 指令 / Mvar</th>
                  <th>Q 响应前 → 后 / Mvar</th>
                  <th>容量 / MVA</th>
                  <th>区间观测可用有功 / MW</th>
                  <th>母线电压区间 / pu</th>
                </tr>
              </thead>
              <tbody>
                {r.devices.resources.map((d, j) => (
                  <tr key={d.resource_id}>
                    <td>
                      {d.resource_id} · {d.bus}
                      <small>
                        {
                          {
                            wind: '风电',
                            pv: '光伏',
                            storage: '储能',
                            svg: 'SVG',
                          }[d.kind]
                        }
                      </small>
                    </td>
                    <td>{number(step?.commands[i].p_mw[j])}</td>
                    <td>
                      {step ? `${number(step.before[i].p_mw[j])} → ` : ''}
                      {number(current[i]?.p_mw[j])}
                    </td>
                    <td>{number(step?.commands[i].q_mvar[j])}</td>
                    <td>
                      {step ? `${number(step.before[i].q_mvar[j])} → ` : ''}
                      {number(current[i]?.q_mvar[j])}
                    </td>
                    <td>{number(d.s_mva)}</td>
                    <td>
                      {d.kind === 'wind' || d.kind === 'pv'
                        ? number(step?.observed?.[i]?.available_mw[j])
                        : '不适用'}
                    </td>
                    <td>
                      {bounds(
                        step?.path.networks[i]?.voltage_bounds?.[
                          r.network.buses.indexOf(d.bus)
                        ],
                        6,
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </EvidenceTable>
            {step && (
              <p>
                本区间 AC 网络证书{' '}
                <Badge
                  status={
                    step.path.networks[i]?.certified ? 'passed' : 'unknown'
                  }
                />{' '}
                · 区域 PCC P 包络 {bounds(step.path.networks[i]?.pcc_p_mw)} MW ·
                Q 包络 {bounds(step.path.networks[i]?.pcc_q_mvar)} Mvar
              </p>
            )}
            {current[i] && (
              <div className={panel.assumptions}>
                <h3 className={panel.subheading}>网络节点状态</h3>
                <NetworkTopology
                  embedded
                  network={r.network}
                  resources={r.devices.resources}
                  state={current[i]}
                  loadBuses={loadBuses}
                  voltage={step?.path.networks[i]?.voltage_bounds}
                  branchCurrent={
                    step?.path.networks[i]?.branch_current_pu_bounds
                  }
                  branchCurrentLabel="区间电流"
                  animated={animated && step !== undefined}
                  label={`${r.region}执行网络`}
                />
              </div>
            )}
            <section className={panel.subsection}>
              <h3>设备模型权限与连续网络边界</h3>
              <div className={panel.assumptions}>
                <EvidenceTable label="设备模型权限">
                  <thead>
                    <tr>
                      <th>设备</th>
                      <th>P 允许范围 / MW</th>
                      <th>Q 允许范围 / Mvar</th>
                      <th>P 响应系数</th>
                      <th>P 爬坡 / MW·min⁻¹</th>
                    </tr>
                  </thead>
                  <tbody>
                    {r.devices.resources.map((d) => (
                      <tr key={d.resource_id}>
                        <td>{d.resource_id}</td>
                        <td>{bounds(d.p)}</td>
                        <td>{bounds(d.q)}</td>
                        <td>{number(d.alpha_p)}</td>
                        <td>{number(d.ramp_p_mw)}</td>
                      </tr>
                    ))}
                  </tbody>
                </EvidenceTable>
                {step && (
                  <EvidenceTable label="母线电压区间">
                    <thead>
                      <tr>
                        <th>母线</th>
                        <th>电压区间 / pu</th>
                      </tr>
                    </thead>
                    <tbody>
                      {r.network.buses.map((b, j) => (
                        <tr key={b}>
                          <td>{b}</td>
                          <td>
                            {bounds(
                              step.path.networks[i]?.voltage_bounds?.[j],
                              6,
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </EvidenceTable>
                )}
              </div>
            </section>
          </section>
        ),
      )}
      {step && (
        <section className={panelClassName}>
          <h3 className={panel.subheading}>联合连续受电包络</h3>
          <p>
            P：{bounds(step.path.pcc_p_mw)} MW · Q：
            {bounds(step.path.pcc_q_mvar)} Mvar · 联合受电上限：
            {domain?.import_limit_mw} MW
          </p>
          <p className={styles.muted}>
            包络表示认证范围，并非某一时刻的精确 PCC 测量值。
          </p>
        </section>
      )}
    </div>
  );
}

export function ExecutionStages({
  stages,
}: {
  stages: NonNullable<SimulationResult['cluster_execution']>['stages'];
}) {
  if (!stages.length) return null;
  return (
    <section className={panelClassName}>
      <h2 className={panel.title}>执行阶段</h2>
      <EvidenceTable label="执行阶段及原因">
        <thead>
          <tr>
            <th>阶段</th>
            <th>状态</th>
            <th>原因</th>
          </tr>
        </thead>
        <tbody>
          {stages.map((stage) => (
            <tr key={stage.stage}>
              <th scope="row">{stage.stage}</th>
              <td>{stage.status}</td>
              <td>{reason(stage.reason)}</td>
            </tr>
          ))}
        </tbody>
      </EvidenceTable>
    </section>
  );
}

export function Reserve({
  execution: e,
  final = true,
  minute,
  onSelect,
}: {
  execution: ExecutionView;
  final?: boolean;
  minute: number;
  onSelect: (n: number) => void;
}) {
  const observations = reserveNodes(e),
    at = observations.find((o) => o.start_minute === minute);
  return (
    <ResultPanel title="双向备用：基础预留与完整交付证明">
      <p>
        基础功率与能量余量只是必要信息；完整证书还检查响应、持续支撑、区域网络及联合调用条件。电量回到基础范围并不自动代表恢复完成。
      </p>
      <div className={styles.timeline} aria-label="备用证书节点">
        {observations.map((o, i) => (
          <button
            key={`${o.start_minute}-${i}`}
            data-kind={o.status}
            aria-pressed={minute === o.start_minute}
            aria-label={`${o.start_minute} min：${statusLabels[o.status]}`}
            title={`${o.start_minute} min：${reason(o.reason)}`}
            onClick={() => onSelect(o.start_minute)}
          >
            {o.start_minute}
          </button>
        ))}
      </div>
      <p className={styles.muted}>
        绿色：完整证书通过；橙色：暂未获证明。数字是完成节点，点击查看对应证据。同一节点显示最后一次观测。
      </p>
      <h3 className={panel.subheading}>
        {minute} min 的完整备用证书 <Badge status={at?.status} />
      </h3>
      <p>
        {at
          ? reason(at.reason)
          : '该完成节点没有备用观测记录，不能推断已通过。'}
      </p>
      {at && (
        <EvidenceTable label="所选周期备用交付证据">
          <thead>
            <tr>
              <th>区域</th>
              <th>承诺 / MW（上、下方向）</th>
              <th>支撑时间 / min</th>
              <th>交付证书</th>
              <th>原因</th>
            </tr>
          </thead>
          <tbody>
            {at.regions.map((r) => (
              <tr key={r.inputs.region}>
                <td>{r.inputs.region}</td>
                <td>{number(r.inputs.required_mw, 9)}</td>
                <td>{r.inputs.support_minutes}</td>
                <td>
                  <Badge status={r.status} />
                </td>
                <td className={panel.tableText}>{reason(r.reason)}</td>
              </tr>
            ))}
          </tbody>
        </EvidenceTable>
      )}
      <h3 className={panel.subheading}>原期限恢复任务</h3>
      <p>
        首次缺额建立任务后保留原截止时间；滚动更新不会把截止时间顺延。
        {final
          ? '以下为本次运行最终归档状态。'
          : '以下为截至最新完成节点的任务状态，尚无最终结论。'}
        可点击已完成的首次发现、截止和关闭节点回看。
      </p>
      <EvidenceTable label={final ? '恢复任务最终状态' : '恢复任务当前状态'}>
        <thead>
          <tr>
            <th>区域 / 方向</th>
            <th>首次发现</th>
            <th>原截止</th>
            <th>实际关闭</th>
            <th>任务状态</th>
            <th>期限状态</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          {recoveryTasks(e).map((t, i) => (
            <tr key={i}>
              <td>
                {t.region} / {t.direction === 'up' ? '上调' : '下调'}
              </td>
              <td>
                <button onClick={() => onSelect(t.first_minute)}>
                  {t.first_minute} min
                </button>
              </td>
              <td>
                <button onClick={() => onSelect(t.deadline_minute)}>
                  {t.deadline_minute} min
                </button>
              </td>
              <td>
                {t.completed_minute == null ? (
                  '尚未关闭'
                ) : (
                  <button onClick={() => onSelect(t.completed_minute!)}>
                    {t.completed_minute} min
                  </button>
                )}
              </td>
              <td>
                <Badge status={t.status} />
              </td>
              <td>
                <Badge status={t.deadline_status} />
              </td>
              <td className={panel.tableText}>{reason(t.reason)}</td>
            </tr>
          ))}
        </tbody>
      </EvidenceTable>
      {!e.reserve_recovery_history?.length && <p>没有记录恢复任务。</p>}
    </ResultPanel>
  );
}

export function Evidence({
  result,
  emptyLabel,
}: {
  result?: SimulationResult;
  emptyLabel: string;
}) {
  return (
    <ResultPanel title="参考规划的经济性">
        {result?.reference_economics ? (
          <>
            <p>
              下列成本属于规划参考口径，用于解释优化模型的效果；它们不是整段分钟执行的实际结算成本，也不单独证明全部经济性指标通过。
            </p>
            <dl className={panel.facts}>
              <div>
                <dt>分布式参考经济成本</dt>
                <dd>
                  {number(
                    result.reference_economics.reference.economic_cost_cny,
                    2,
                  )}{' '}
                  元
                </dd>
              </div>
              <div>
                <dt>集中式参考经济成本</dt>
                <dd>
                  {number(
                    result.reference_economics.centralized_economic_cost_cny,
                    2,
                  )}{' '}
                  元
                </dd>
              </div>
              <div>
                <dt>相对参考差异</dt>
                <dd>{number(result.reference_economics.gap_percent, 3)} %</dd>
              </div>
              <div>
                <dt>可比性</dt>
                <dd>
                  {
                    {
                      comparable: '可比较',
                      not_converged: '协调未收敛',
                      nonpositive_baseline: '参考基数不为正',
                    }[result.reference_economics.comparison_status]
                  }
                </dd>
              </div>
            </dl>
          </>
        ) : (
          <p>{emptyLabel}</p>
        )}
    </ResultPanel>
  );
}

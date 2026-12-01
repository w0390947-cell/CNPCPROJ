import { useMemo, useState } from 'react';
import type {
  InventoryRegion,
  SingleFleetProfile,
} from '@/shared/api/generated/research-case';
import { CurveEditor } from './curve-editor';
import { EmptyTableRow, emptyValue } from './editor-empty';
import {
  curveClockLabel,
  displayCurveUnit,
  intervalLabel,
} from './curve-samples';
import { FleetCurveImport } from './fleet-curve-import';
import {
  fleetCurveLabels,
  fleetCurvePatch,
  fleetCurveSource,
  fleetCurves,
  type FleetCurve,
} from './fleet-curves';
import styles from './curves.module.css';

const groups = [
  ['wind', '风机'],
  ['pv', '光伏'],
  ['load', '负荷'],
  ['purchase_price', '电价'],
] as const;

type Group = (typeof groups)[number][0];
const emptyCurves: ReturnType<typeof fleetCurves> = {
  wind: [],
  pv: [],
  p_load_mw: [],
  q_load_mvar: [],
  purchase_price: [],
};

function details(curve: FleetCurve) {
  const { bus } = curve;
  return [
    curve.name === curve.id ? undefined : curve.id,
    bus &&
      (bus.name === bus.id
        ? `接入母线 ${bus.id}`
        : `接入母线 ${bus.name}（${bus.id}）`),
  ]
    .filter(Boolean)
    .join(' · ');
}

export function FleetForecasts({
  profile,
  region,
  readOnly,
  active,
  edit,
  emptyMessage,
}: {
  profile?: SingleFleetProfile;
  region?: InventoryRegion;
  readOnly: boolean;
  active: boolean;
  edit: (change: Partial<SingleFleetProfile>) => void;
  emptyMessage: string;
}) {
  const curves = useMemo(
    () => (profile && region ? fleetCurves(profile, region) : emptyCurves),
    [profile, region],
  );
  const [group, setGroup] = useState<Group>(
    !profile || curves.wind.length ? 'wind' : curves.pv.length ? 'pv' : 'load',
  );
  const [loadKind, setLoadKind] = useState<'p_load_mw' | 'q_load_mvar'>(
    'p_load_mw',
  );
  const [selected, setSelected] = useState('');
  const [search, setSearch] = useState('');
  const [view, setView] = useState<'curve' | 'period'>('curve');
  const [period, setPeriod] = useState(0);
  const candidates = curves[group === 'load' ? loadKind : group];
  const curve =
    candidates.find((item) => item.id === selected) ?? candidates[0];
  const source =
    profile && curve ? fleetCurveSource(profile, curve) : emptyValue;
  const query = search.trim().toLowerCase();
  const visible = candidates.filter(({ name, id, bus }) =>
    [name, id, bus?.name, bus?.id].some((field) =>
      field?.toLowerCase().includes(query),
    ),
  );
  const prices = profile?.purchase_price ?? [];
  const periods = prices.length;
  const time = Math.min(period, periods - 1);
  const curveMessage = profile ? '当前类别暂无曲线对象' : emptyMessage;

  function chooseGroup(next: Group) {
    setGroup(next);
    setSelected('');
    setSearch('');
  }

  function review(item: FleetCurve) {
    if (item.kind === 'p_load_mw' || item.kind === 'q_load_mvar') {
      chooseGroup('load');
      setLoadKind(item.kind);
    } else chooseGroup(item.kind);
    setSelected(item.id);
    setView('curve');
  }

  return (
    <div className={styles.forecasts}>
      <div className={styles.forecastHeader}>
        <fieldset className={styles.viewButtons} aria-label="预测曲线视图">
          <button
            type="button"
            aria-pressed={view === 'curve'}
            onClick={() => setView('curve')}
          >
            按对象
          </button>
          <button
            type="button"
            aria-pressed={view === 'period'}
            onClick={() => setView('period')}
          >
            按时段总览
          </button>
        </fieldset>
        <span>
          {!profile
            ? emptyMessage
            : readOnly
              ? '已保存版本 · 只读'
              : '修改直接应用到草稿，由页首统一保存'}
        </span>
      </div>
      <div className={styles.forecastWorkspace} hidden={view !== 'curve'}>
        <aside className={styles.forecastObjects} aria-label="曲线对象">
          <fieldset className={styles.groupButtons} aria-label="曲线类别">
            {groups.map(([id, label]) => (
              <button
                type="button"
                key={id}
                aria-pressed={group === id}
                onClick={() => {
                  if (group !== id) chooseGroup(id);
                }}
              >
                {label}
              </button>
            ))}
          </fieldset>
          <label>
            负荷分量
            <select
              value={group === 'load' ? loadKind : ''}
              disabled={group !== 'load'}
              onChange={(event) =>
                setLoadKind(
                  event.target.value === 'q_load_mvar'
                    ? 'q_load_mvar'
                    : 'p_load_mw',
                )
              }
            >
              {group !== 'load' && <option value="">{emptyValue}</option>}
              <option value="p_load_mw">有功负荷</option>
              <option value="q_load_mvar">无功负荷</option>
            </select>
          </label>
          <label>
            查找对象
            <input
              type="search"
              disabled={group === 'purchase_price' || candidates.length === 0}
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="名称、编号或母线"
            />
          </label>
          <ul className={styles.objectList}>
            {!visible.length && (
              <li className={styles.hint}>
                {candidates.length ? '未找到匹配的对象。' : curveMessage}
              </li>
            )}
            {visible.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  aria-pressed={item.id === curve?.id}
                  onClick={() => setSelected(item.id)}
                >
                  <strong>{item.name}</strong>
                  {details(item) && <small>{details(item)}</small>}
                </button>
              </li>
            ))}
          </ul>
        </aside>
        <div className={styles.forecastDetail}>
          <div className={styles.curveHeading}>
            <h3>{curve?.name ?? '对象曲线'}</h3>
            <span>
              {curve && profile
                ? `${fleetCurveLabels[curve.kind]} · ${profile.start.slice(0, 10)} ${curveClockLabel(profile.start, 0)}–${curveClockLabel(profile.start, periods * 15)}`
                : emptyValue}
            </span>
            <span>{(curve && details(curve)) || emptyValue}</span>
            <span>
              额定上限{' '}
              {curve?.maximum === undefined
                ? emptyValue
                : `${curve.maximum} MW`}
            </span>
          </div>
          <CurveEditor
            key={`${curve?.kind}:${curve?.id}:${profile?.start}:${periods}`}
            curve={{
              values: curve?.values ?? [],
              unit: curve?.unit ?? 'MW',
              step: 15,
              source,
            }}
            minimum={curve?.minimum}
            maximum={curve?.maximum}
            startClock={profile?.start}
            emptyMessage={curveMessage}
            readOnly={readOnly}
            showChart={active && view === 'curve'}
            onChange={(values, source) => {
              if (profile && curve)
                edit(fleetCurvePatch(profile, curve, values, source));
            }}
            renderTools={(apply) => (
              <FleetCurveImport
                curve={curve}
                start={profile?.start ?? ''}
                source={source}
                readOnly={readOnly}
                apply={apply}
              />
            )}
          />
        </div>
      </div>
      <div hidden={view !== 'period'}>
        <label>
          时段
          <select
            aria-label="总览时段"
            value={time}
            disabled={!periods}
            onChange={(event) => setPeriod(Number(event.target.value))}
          >
            {!periods && <option value={-1}>{emptyValue}</option>}
            {prices.map((_, index) => (
              <option key={index} value={index}>
                {intervalLabel(index, 15, profile?.start)}
              </option>
            ))}
          </select>
        </label>
        {view === 'period' && (
          <div className={styles.overviewTable}>
            <table aria-label="时段总览">
              <thead>
                <tr>
                  <th scope="col">对象</th>
                  <th scope="col">物理量</th>
                  <th scope="col">数值</th>
                  <th scope="col">曲线</th>
                </tr>
              </thead>
              <tbody>
                {!periods && (
                  <EmptyTableRow columns={4} message={emptyMessage} />
                )}
                {Object.values(curves)
                  .flat()
                  .map((item) => (
                    <tr key={`${item.kind}:${item.id}`}>
                      <th scope="row">
                        {item.name}
                        {item.name !== item.id && <small> · {item.id}</small>}
                      </th>
                      <td>{fleetCurveLabels[item.kind]}</td>
                      <td>
                        {item.values[time]} {displayCurveUnit(item.unit)}
                      </td>
                      <td>
                        <button
                          type="button"
                          aria-label={`查看 ${item.name} ${fleetCurveLabels[item.kind]}曲线`}
                          onClick={() => review(item)}
                        >
                          查看曲线
                        </button>
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

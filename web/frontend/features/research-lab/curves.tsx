import { useEffect, useRef, useState } from 'react';
import type { CurveFile } from '@/shared/api/generated/research-case';
import { download } from '@/shared/lib/download';
import { researchApi, type Draft, type RegionDraft } from './client';
import { CurveEditor, type EditableCurve } from './curve-editor';
import {
  bindingUnit,
  curveCsv,
  curveLabels,
  curveSteps,
  readCurveFile,
  readCurveSamples,
  sampleCount,
  unitScale,
  type CurveQuantity,
  type CurveStep,
} from './curve-samples';
import styles from './curves.module.css';

export function Curves({
  draft,
  region,
  change,
  setReading,
  setDirty,
  readOnly,
}: {
  draft: Draft;
  region: RegionDraft;
  change: (fn: (d: Draft) => void) => void;
  setReading: (reading: boolean) => void;
  setDirty: (dirty: boolean) => void;
  readOnly: boolean;
}) {
  const [kind, setKind] = useState<CurveQuantity>('load_p');
  const [selected, setSelected] = useState('');
  const [small, setSmall] = useState(false);
  const [step, setStep] = useState<CurveStep>(15);
  const [session, setSession] = useState<{
    key: string;
    curve: EditableCurve<CurveFile['unit']>;
  }>();
  const [version, setVersion] = useState(0);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const readTicket = useRef(0);
  const dirty = useRef(false);
  useEffect(
    () => () => {
      readTicket.current++;
      setReading(false);
      setDirty(false);
    },
    [setReading, setDirty],
  );

  const reactive = kind === 'load_q';
  const load = kind === 'load_p' || reactive;
  const resources = region.resources.filter(
    (r) => r.kind === (kind === 'wind_available' ? 'wind' : 'pv'),
  );
  const targets = load
    ? region.loads.map((l) => l.bus_id)
    : resources.map((r) => r.resource_id);
  const target = targets.includes(selected) ? selected : targets[0];
  const resource = resources.find((r) => !load && r.resource_id === target);
  const unit = bindingUnit(kind, small);
  const duration = region.intervals * 15;
  const count = sampleCount(duration, step);
  const selection = JSON.stringify([kind, target, duration]);
  const regionalFiles = (draft.curves ?? []).filter(
    (c) => c.region === region.region_id,
  );
  const bound = regionalFiles.find(
    (c) => c.quantity === kind && c.target === target,
  );
  const csv = bound?.csv;
  const boundStep = bound?.step_minutes ?? 15;
  const boundUnit = bound?.unit;
  const filename = bound?.filename;
  const parsed = (() => {
    if (csv === undefined || !boundUnit || !filename) return {};
    const boundCount = sampleCount(duration, boundStep);
    if (!boundCount)
      return { error: 'CSV 的采样间隔不能完整覆盖当前算例时域。' };
    if (boundUnit !== bindingUnit(kind, boundUnit.startsWith('k'))) {
      return { error: 'CSV 的单位与当前物理量不匹配。' };
    }
    try {
      return {
        curve: {
          values: readCurveSamples(csv, boundStep, boundCount),
          step: boundStep,
          unit: boundUnit,
          source: filename,
        },
      };
    } catch (e) {
      return { error: e instanceof Error ? e.message : String(e) };
    }
  })();
  const opened = session?.key === selection ? session.curve : undefined;
  const active = opened ?? parsed.curve;

  function markDirty(next: boolean) {
    dirty.current = next;
    setDirty(next);
  }

  function canDiscard() {
    return !dirty.current || confirm('放弃当前曲线未保存的修改？');
  }

  function reset(curve?: EditableCurve<CurveFile['unit']>) {
    markDirty(false);
    setSession(curve && { key: selection, curve });
    setVersion((current) => current + 1);
    setError('');
    setNotice('');
  }

  function replace(curve: CurveFile) {
    change((d) => {
      d.curves = [
        ...(d.curves ?? []).filter(
          (c) =>
            c.region !== curve.region ||
            c.quantity !== curve.quantity ||
            c.target !== curve.target,
        ),
        curve,
      ];
    });
    reset();
    setNotice('曲线已保存到当前草稿。点击页首的「保存算例」后可在仿真页选用。');
  }

  async function sampleFile(example: boolean) {
    const values = Array.from({ length: count }, (_, i) =>
      example && i >= Math.floor(count / 2) ? (small ? 10 : 0.01) : 0,
    );
    await download(
      kind + '-' + unit + (example ? '-step' : '') + '.csv',
      curveCsv(values, step),
      'text/csv;charset=utf-8',
    );
  }

  async function bind(file: File) {
    if (!target || !canDiscard()) return;
    const ticket = ++readTicket.current;
    setReading(true);
    setError('');
    try {
      const content = await readCurveFile(file);
      if (ticket !== readTicket.current) return;
      replace({
        filename: file.name,
        region: region.region_id,
        target,
        quantity: kind,
        unit,
        step_minutes: step,
        csv: content,
      });
    } catch (e) {
      if (ticket === readTicket.current) setError(String(e));
    } finally {
      if (ticket === readTicket.current) setReading(false);
    }
  }

  async function openPrediction() {
    if (!target || !canDiscard()) return;
    const ticket = ++readTicket.current;
    setReading(true);
    setError('');
    try {
      const view = await researchApi.inspect(draft, 0, false);
      if (ticket !== readTicket.current) return;
      const forecast = view.regions.find(
        (item) => item.region === region.region_id,
      );
      const bus = load
        ? target
        : forecast?.resources.find((item) => item.id === target)?.bus;
      const values = bus && forecast?.series[kind]?.[bus];
      if (!values || values.length !== sampleCount(duration, 15))
        throw Error('当前对象没有可读取的预测。');
      reset({
        values: values.map((value) => value * unitScale(unit)),
        unit,
        step: 15,
        source: '当前算例预测',
      });
    } catch (e) {
      if (ticket === readTicket.current)
        setError('读取当前预测失败。' + String(e));
    } finally {
      if (ticket === readTicket.current) setReading(false);
    }
  }

  return (
    <>
      <div className={styles.row}>
        <label>
          物理量
          <select
            value={kind}
            onChange={(e) => {
              if (!canDiscard()) return;
              setKind(e.target.value as CurveQuantity);
              reset();
            }}
          >
            {Object.entries(curveLabels).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          对象
          <select
            value={target ?? ''}
            disabled={!target}
            onChange={(e) => {
              if (!canDiscard()) return;
              setSelected(e.target.value);
              reset();
            }}
          >
            {targets.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </label>
      </div>
      {!target && <p>请先在“设备与负荷”中添加对应对象。</p>}
      {readOnly && (
        <p>曲线只读。需要调整时，请基于相应的单微网算例新建。</p>
      )}
      {target && !bound && !opened && <p>此对象使用算例自动生成的预测。</p>}
      {!bound && (
        <button
          type="button"
          disabled={!target || !sampleCount(duration, 15)}
          onClick={() => void openPrediction()}
        >
          读取当前预测（15 分钟）
        </button>
      )}
      {parsed.error && !opened && (
        <p role="alert">已绑定的 CSV 无法绘图。{parsed.error}</p>
      )}
      {active && target && (
        <CurveEditor
          key={JSON.stringify([selection, version])}
          curve={active}
          minimum={reactive ? undefined : 0}
          maximum={
            resource ? resource.p_max_mw * unitScale(active.unit) : undefined
          }
          readOnly={readOnly}
          newBinding={Boolean(opened)}
          onDirty={markDirty}
          onSave={(values) =>
            replace({
              filename: bound?.filename ?? `visual-${kind}.csv`,
              region: region.region_id,
              target,
              quantity: kind,
              unit: active.unit,
              step_minutes: active.step,
              csv: curveCsv(values, active.step),
            })
          }
        />
      )}
      {!readOnly && (
        <details className={styles.csvControls}>
          <summary>新建空白曲线与 CSV 文件</summary>
          <p>
            每个值为该区间的平均功率。预检时按时间加权换算为 15 分钟平均值。
          </p>
          <div className={styles.row}>
            <label>
              单位
              <select
                value={String(small)}
                onChange={(e) => setSmall(e.target.value === 'true')}
              >
                <option value="false">{bindingUnit(kind, false)}</option>
                <option value="true">{bindingUnit(kind, true)}</option>
              </select>
            </label>
            <label>
              采样间隔（分钟）
              <select
                value={step}
                onChange={(e) => setStep(Number(e.target.value) as CurveStep)}
              >
                {curveSteps.map((value) => (
                  <option key={value}>{value}</option>
                ))}
              </select>
            </label>
          </div>
          <div className={styles.row}>
            <button
              type="button"
              disabled={!target || !count}
              onClick={() => {
                if (canDiscard())
                  reset({
                    values: Array<number>(count).fill(0),
                    unit,
                    step,
                    source: '空白曲线',
                  });
              }}
            >
              新建空白曲线
            </button>
            <button
              type="button"
              disabled={!count}
              onClick={() =>
                void sampleFile(false).catch((e: unknown) =>
                  setError(String(e)),
                )
              }
            >
              下载当前时域 CSV 模板
            </button>
            <button
              type="button"
              disabled={!count}
              onClick={() =>
                void sampleFile(true).catch((e: unknown) => setError(String(e)))
              }
            >
              下载合成台阶样例
            </button>
            <label>
              上传并绑定
              <input
                type="file"
                disabled={!target || !count}
                accept=".csv,text/csv"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = '';
                  if (file) void bind(file);
                }}
              />
            </label>
          </div>
          {!count && <p>所选采样间隔须整除算例时长。</p>}
          <p>
            使用 UTF-8 CSV，首行为 minute,value。minute 从算例起点的第 0
            分钟开始。
          </p>
        </details>
      )}
      {error && <p role="alert">{error}</p>}
      {notice && <output>{notice}</output>}
      {regionalFiles.length > 0 && (
        <details>
          <summary>已绑定曲线（{regionalFiles.length} 条）</summary>
          <ul>
            {regionalFiles.map((curve) => (
              <li
                className={styles.row}
                key={JSON.stringify([curve.quantity, curve.target])}
              >
                <span>
                  {curveLabels[curve.quantity]} · {curve.target} ·{' '}
                  {curve.filename}
                </span>
                <button
                  type="button"
                  onClick={() => {
                    if (!canDiscard()) return;
                    setKind(curve.quantity);
                    setSelected(curve.target);
                    reset();
                  }}
                >
                  查看曲线
                </button>
                {!readOnly && (
                  <button
                    type="button"
                    onClick={() => {
                      if (!canDiscard()) return;
                      change((d) => {
                        d.curves = d.curves?.filter(
                          (c) =>
                            c.region !== curve.region ||
                            c.quantity !== curve.quantity ||
                            c.target !== curve.target,
                        );
                      });
                      reset();
                    }}
                  >
                    解除绑定
                  </button>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

import { useMemo, useRef, useState } from 'react';
import { download } from '@/shared/lib/download';
import { emptyValue } from './editor-empty';
import {
  curveCsv,
  curveSteps,
  displayCurveUnit,
  intervalLabel,
  readCurveFile,
  unitScale,
  type CurveStep,
  type CurveUnit,
} from './curve-samples';
import {
  fleetCurveLabels,
  importFleetCurve,
  type FleetCurve,
} from './fleet-curves';
import styles from './curves.module.css';

type Upload =
  | { name: string; state: 'reading' }
  | { name: string; state: 'ready'; text: string }
  | { name: string; state: 'error'; message: string };

export function FleetCurveImport({
  curve,
  start,
  source,
  readOnly,
  apply,
}: {
  curve?: FleetCurve;
  start: string;
  source: string;
  readOnly: boolean;
  apply: (values: number[], source: string) => void;
}) {
  const [step, setStep] = useState<CurveStep>(15);
  const [unit, setUnit] = useState<CurveUnit>(curve?.unit ?? 'MW');
  const [upload, setUpload] = useState<Upload>();
  const [applied, setApplied] = useState<{ name: string; source: string }>();
  const request = useRef(0);
  const duration = (curve?.values.length ?? 0) * 15;
  const label = curve ? fleetCurveLabels[curve.kind] : emptyValue;
  const alternateUnit =
    curve?.unit === 'MW' ? 'kW' : curve?.unit === 'Mvar' ? 'kvar' : undefined;
  const preview = useMemo(() => {
    if (!curve || upload?.state !== 'ready') return undefined;
    try {
      return { values: importFleetCurve(upload.text, curve, step, unit) };
    } catch (e) {
      return { error: e instanceof Error ? e.message : String(e) };
    }
  }, [curve, upload, step, unit]);

  async function read(file: File) {
    const ticket = ++request.current;
    setApplied(undefined);
    setUpload({ name: file.name, state: 'reading' });
    try {
      const text = await readCurveFile(file);
      if (ticket === request.current)
        setUpload({ name: file.name, state: 'ready', text });
    } catch (e) {
      if (ticket === request.current) {
        setUpload({
          name: file.name,
          state: 'error',
          message:
            e instanceof TypeError
              ? '请选择 UTF-8 编码的 CSV。'
              : e instanceof Error
                ? e.message
                : String(e),
        });
      }
    }
  }

  function exportCurve() {
    if (!curve) return;
    void download(
      curve.id + '-' + curve.kind + '.csv',
      curveCsv(
        curve.values.map((value) => value * unitScale(unit)),
        15,
      ),
      'text/csv;charset=utf-8',
    );
  }

  function applyPreview() {
    if (upload?.state !== 'ready' || !preview?.values) return;
    const importSource = `${upload.name} · ${step} 分钟采样 · ${displayCurveUnit(unit)}`;
    apply(preview.values, importSource);
    setApplied({ name: upload.name, source: importSource });
    setUpload(undefined);
  }

  return (
    <>
      <div className={styles.row}>
        <button type="button" disabled={!curve} onClick={exportCurve}>
          导出当前曲线 CSV（{curve ? displayCurveUnit(unit) : emptyValue}）
        </button>
      </div>
      {!readOnly && (
        <details className={styles.csvControls}>
          <summary>导入 CSV</summary>
          <p>
            目标 · {curve?.name ?? emptyValue}
            {curve && curve.name !== curve.id ? ' · ' + curve.id : ''} · {label}
          </p>
          <fieldset disabled={!curve}>
            <div className={styles.row}>
              <label>
                CSV 采样间隔（分钟）
                <select
                  value={step}
                  disabled={curve?.kind === 'purchase_price'}
                  onChange={(event) =>
                    setStep(
                      curveSteps.find(
                        (value) => value === Number(event.target.value),
                      ) ?? 15,
                    )
                  }
                >
                  {curveSteps.map((value) => (
                    <option
                      key={value}
                      value={value}
                      disabled={duration % value !== 0}
                    >
                      {value}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                CSV 数值单位
                <select
                  value={unit}
                  onChange={(event) =>
                    setUnit(
                      event.target.value === alternateUnit
                        ? alternateUnit
                        : (curve?.unit ?? 'MW'),
                    )
                  }
                >
                  <option value={curve?.unit ?? 'MW'}>
                    {curve ? displayCurveUnit(curve.unit) : emptyValue}
                  </option>
                  {alternateUnit && (
                    <option value={alternateUnit}>
                      {displayCurveUnit(alternateUnit)}
                    </option>
                  )}
                </select>
              </label>
              <label>
                选择 CSV 文件
                <input
                  type="file"
                  accept=".csv,text/csv"
                  onChange={(event) => {
                    const selected = event.target.files?.[0];
                    if (selected) void read(selected);
                    event.target.value = '';
                  }}
                />
              </label>
            </div>
          </fieldset>
          <p className={styles.hint}>
            首行写 <code>minute,value</code>，从相对第 0 分钟开始，覆盖{' '}
            {curve ? duration : emptyValue} 分钟（
            {curve ? duration / step : emptyValue} 条数据）。
          </p>
          {upload?.state === 'reading' && (
            <output>正在读取 {upload.name}</output>
          )}
          {upload?.state === 'error' && (
            <p role="alert">
              {upload.name} · {upload.message}
            </p>
          )}
          {upload?.state === 'ready' && preview?.error && (
            <p role="alert">
              {upload.name} · {preview.error}
            </p>
          )}
          {curve && upload?.state === 'ready' && preview?.values && (
            <div className={styles.csvPreview}>
              <output>
                {upload.name} 已通过校验 · {preview.values.length} 个 15
                分钟时段
              </output>
              <div className={styles.valueTable}>
                <table aria-label="CSV 导入预览">
                  <thead>
                    <tr>
                      <th scope="col">时段</th>
                      <th scope="col">当前值</th>
                      <th scope="col">
                        导入值（{displayCurveUnit(curve.unit)}）
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {preview.values.map((value, i) => (
                      <tr key={i}>
                        <th scope="row">{intervalLabel(i, 15, start)}</th>
                        <td>{curve.values[i]}</td>
                        <td>{value}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <button type="button" onClick={applyPreview}>
                应用到草稿
              </button>
            </div>
          )}
          {applied && source === applied.source && (
            <output>{applied.name} 已应用到当前曲线。</output>
          )}
        </details>
      )}
    </>
  );
}

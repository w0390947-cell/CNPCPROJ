import {
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type SubmitEvent,
} from 'react';
import { CurveChart } from './curve-chart';
import { EmptyTableRow, emptyValue } from './editor-empty';
import {
  displayCurveUnit,
  intervalLabel,
  sampleNumber,
  validateSample,
  type CurveStep,
  type CurveUnit,
} from './curve-samples';
import styles from './curves.module.css';

const pageSize = 48;

function formText(form: HTMLFormElement, name: string) {
  const input = new FormData(form).get(name);
  return typeof input === 'string' ? input : '';
}

export type EditableCurve<Unit extends CurveUnit = CurveUnit> = {
  values: number[];
  unit: Unit;
  step: CurveStep;
  source: string;
};

type CurveSnapshot = Pick<EditableCurve, 'values' | 'source'>;
type History = {
  staged?: CurveSnapshot;
  past: CurveSnapshot[];
  next: CurveSnapshot[];
};

type CurveEditorProps = {
  curve: EditableCurve;
  minimum?: number;
  maximum?: number;
  readOnly: boolean;
  startClock?: string;
  showChart?: boolean;
  emptyMessage?: string;
} & (
  | {
      onChange: (values: number[], source: string) => void;
      renderTools: (
        apply: (values: number[], source: string) => void,
      ) => ReactNode;
      onSave?: never;
      onDirty?: never;
      newBinding?: never;
    }
  | {
      newBinding: boolean;
      onSave: (values: number[]) => void;
      onDirty: (dirty: boolean) => void;
      onChange?: never;
      renderTools?: never;
    }
);

export function CurveEditor({
  curve,
  minimum,
  maximum,
  readOnly,
  newBinding,
  onSave,
  onDirty,
  onChange,
  renderTools,
  startClock,
  showChart = true,
  emptyMessage = '暂无曲线数据',
}: CurveEditorProps) {
  const [history, setHistory] = useState<History>({
    past: [],
    next: [],
  });
  const [preview, setPreview] = useState<{ index: number; value: number }>();
  const dragValue = useRef<typeof preview>(undefined);
  const [index, setIndex] = useState(0);
  const [page, setPage] = useState(0);
  const [from, setFrom] = useState(0);
  const [through, setThrough] = useState(0);
  const [mode, setMode] = useState<'set' | 'percent'>('set');
  const [error, setError] = useState('');
  const current = history.staged ?? curve;
  const { values } = current;
  const empty = values.length === 0;
  const tariff = curve.unit === 'CNY/MWh';
  const quantity = tariff ? '电价' : '功率';
  const unit = displayCurveUnit(curve.unit);
  const dirty = values.some((value, i) => value !== curve.values[i]);
  const first = page * pageSize;
  const end = Math.min(values.length, first + pageSize);
  const badIndex = values.findIndex((value) =>
    validateSample(value, minimum, maximum, quantity),
  );
  const sample = (i: number) => intervalLabel(i, curve.step, startClock);
  const intervals = useMemo(
    () =>
      Array.from({ length: values.length }, (_, i) => (
        <option key={i} value={i}>
          {intervalLabel(i, curve.step, startClock)}
        </option>
      )),
    [values.length, curve.step, startClock],
  );

  function update({
    current,
    past,
    next,
  }: Omit<History, 'staged'> & { current: CurveSnapshot }) {
    setHistory({ past, next, staged: onChange ? undefined : current });
    if (onChange) onChange(current.values, current.source);
    else
      onDirty?.(current.values.some((value, i) => value !== curve.values[i]));
    setError('');
  }

  function commit(next: number[], source?: string) {
    if (
      (source === undefined || source === current.source) &&
      next.every((value, i) => value === values[i])
    )
      return;
    update({
      current: {
        values: next,
        source: source ?? (onChange ? '手工编辑' : current.source),
      },
      past: [...history.past.slice(-29), current],
      next: [],
    });
  }

  function point(value: number) {
    const message = validateSample(value, minimum, maximum, quantity);
    if (message) {
      setError(message);
      return;
    }
    commit(values.map((previous, i) => (i === index ? value : previous)));
    setError('');
  }

  function batch(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const input = sampleNumber(formText(event.currentTarget, 'adjustment'));
    if (through < from || !Number.isFinite(input)) {
      setError(
        through < from
          ? '结束时段应在起始时段之后或与其相同。'
          : '请输入有限的调整值。',
      );
      return;
    }
    const changed = values.map((current, i) => {
      if (i < from || i > through) return current;
      return mode === 'set'
        ? input
        : Number((current * (1 + input / 100)).toPrecision(12));
    });
    for (let i = from; i <= through; i++) {
      const message = validateSample(changed[i], minimum, maximum, quantity);
      if (message) {
        setError(`${sample(i)}：${message}`);
        return;
      }
    }
    commit(changed);
    setError('');
  }

  function movePage(next: number) {
    setPage(next);
    setIndex(next * pageSize);
  }

  const table = (
    <table aria-label="时段数据">
      <thead>
        <tr>
          <th scope="col">时段</th>
          <th scope="col">
            {quantity}（{unit}）
          </th>
        </tr>
      </thead>
      <tbody>
        {empty && <EmptyTableRow columns={2} message={emptyMessage} />}
        {values.slice(first, end).map((value, offset) => {
          const rowIndex = first + offset;
          return (
            <tr
              key={rowIndex}
              aria-current={onChange && index === rowIndex ? 'true' : undefined}
            >
              <th scope="row">
                {onChange && !readOnly ? (
                  <button type="button" onClick={() => setIndex(rowIndex)}>
                    {sample(rowIndex)}
                  </button>
                ) : (
                  sample(rowIndex)
                )}
              </th>
              <td>{value}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );

  const plot =
    showChart &&
    (empty ? (
      <div className={styles.emptyChart} aria-label="预测曲线阶梯图">
        {emptyMessage}
      </div>
    ) : (
      <CurveChart
        values={
          preview
            ? values.map((value, i) =>
                i === preview.index ? preview.value : value,
              )
            : values
        }
        scaleValues={values}
        step={curve.step}
        unit={curve.unit}
        first={onChange ? 0 : first}
        count={onChange ? values.length : pageSize}
        current={index}
        minimum={minimum}
        maximum={maximum}
        from={from}
        through={through}
        startClock={startClock}
        drag={
          readOnly
            ? undefined
            : {
                start: (i) => {
                  setIndex(i);
                  if (onChange) setPage(Math.floor(i / pageSize));
                  dragValue.current = undefined;
                },
                move: (i, value) => {
                  const rounded = Number(value.toPrecision(8));
                  const bounded = Math.max(
                    minimum ?? -Infinity,
                    Math.min(maximum ?? Infinity, rounded),
                  );
                  if (!Number.isFinite(bounded)) return;
                  dragValue.current = { index: i, value: bounded };
                  setPreview(dragValue.current);
                },
                finish: () => {
                  const current = dragValue.current;
                  dragValue.current = undefined;
                  setPreview(undefined);
                  if (current)
                    commit(
                      values.map((value, i) =>
                        i === current.index ? current.value : value,
                      ),
                    );
                },
                cancel: () => {
                  dragValue.current = undefined;
                  setPreview(undefined);
                },
              }
        }
      />
    ));
  return (
    <section
      className={styles.editor}
      aria-label={tariff ? '可视化电价曲线' : '可视化预测曲线'}
    >
      <div className={styles.row}>
        <strong>{current.source}</strong>
        <span>
          {empty
            ? emptyValue
            : `${curve.step} 分钟 / ${unit} · ${values.length} 个区间`}
        </span>
        {dirty && <output>有改动待保存</output>}
      </div>
      {onChange ? (
        <div className={styles.curveData}>
          {plot}
          <div className={styles.valueTable}>{table}</div>
        </div>
      ) : (
        plot
      )}
      {(onChange || values.length > pageSize) && (
        <div className={styles.row} aria-label="曲线显示区间">
          <button
            type="button"
            disabled={page === 0}
            onClick={() => movePage(page - 1)}
          >
            上一段
          </button>
          <span>
            {onChange
              ? empty
                ? emptyValue
                : `表格第 ${first + 1}–${end} 个时段`
              : `第 ${first * curve.step}–${end * curve.step} 分钟`}
          </span>
          <button
            type="button"
            disabled={end >= values.length}
            onClick={() => movePage(page + 1)}
          >
            下一段
          </button>
        </div>
      )}
      {!readOnly && (
        <fieldset className={styles.editControls} disabled={empty}>
          <form
            className={styles.row}
            onSubmit={(event) => {
              event.preventDefault();
              point(sampleNumber(formText(event.currentTarget, 'power')));
            }}
          >
            <label>
              单个时段
              <select
                value={index}
                onChange={(event) => setIndex(Number(event.target.value))}
              >
                {empty && <option value={0}>{emptyValue}</option>}
                {values.slice(first, end).map((_, offset) => (
                  <option key={first + offset} value={first + offset}>
                    {sample(first + offset)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              {quantity}（{unit}）
              <input
                aria-label={`时段${quantity}`}
                name="power"
                inputMode="decimal"
                key={`${index}:${values[index]}`}
                defaultValue={
                  values[index] === undefined ? '' : String(values[index])
                }
                required
              />
            </label>
            <button type="submit">修改时段</button>
            {preview && (
              <span>
                {sample(preview.index)} · {preview.value} {unit}
              </span>
            )}
          </form>
          <details>
            <summary>批量调整连续时段</summary>
            <form className={styles.row} onSubmit={batch}>
              <label>
                起始时段
                <select
                  value={from}
                  onChange={(event) => setFrom(Number(event.target.value))}
                >
                  {empty && <option value={0}>{emptyValue}</option>}
                  {intervals}
                </select>
              </label>
              <label>
                结束时段（含）
                <select
                  value={through}
                  onChange={(event) => setThrough(Number(event.target.value))}
                >
                  {empty && <option value={0}>{emptyValue}</option>}
                  {intervals}
                </select>
              </label>
              <label>
                操作
                <select
                  value={mode}
                  onChange={(event) =>
                    setMode(
                      event.target.value === 'percent' ? 'percent' : 'set',
                    )
                  }
                >
                  <option value="set">设为同一{quantity}</option>
                  <option value="percent">按百分比增减</option>
                </select>
              </label>
              <label>
                {mode === 'set' ? `${quantity}（${unit}）` : '变化（%）'}
                <input name="adjustment" inputMode="decimal" required />
              </label>
              <button type="submit">调整所选时段</button>
            </form>
          </details>
          {error && <p role="alert">{error}</p>}
          {badIndex >= 0 && (
            <p role="alert">
              {sample(badIndex)}：
              {validateSample(values[badIndex], minimum, maximum, quantity)}
            </p>
          )}
          <div className={styles.row}>
            <button
              type="button"
              disabled={!history.past.length}
              onClick={() => {
                const last = history.past.at(-1);
                if (last)
                  update({
                    current: last,
                    past: history.past.slice(0, -1),
                    next: [current, ...history.next],
                  });
              }}
            >
              撤销
            </button>
            <button
              type="button"
              disabled={!history.next.length}
              onClick={() => {
                const [next, ...rest] = history.next;
                if (next)
                  update({
                    current: next,
                    past: [...history.past, current],
                    next: rest,
                  });
              }}
            >
              重做
            </button>
            {dirty && (
              <button
                type="button"
                onClick={() => update({ current: curve, past: [], next: [] })}
              >
                放弃未保存修改
              </button>
            )}
            {onSave && (
              <button
                type="button"
                disabled={badIndex >= 0 || (!dirty && !newBinding)}
                onClick={() => onSave(values)}
              >
                {tariff ? '保存电价曲线到草稿' : '保存曲线到草稿'}
              </button>
            )}
          </div>
        </fieldset>
      )}
      {renderTools?.(commit)}
      {!onChange && readOnly && (
        <details>
          <summary>本段{quantity}数值</summary>
          {table}
        </details>
      )}
    </section>
  );
}

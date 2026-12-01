import { useEffect, useRef, useState } from 'react';
import type { TariffCurve } from '@/shared/api/generated/research-case';
import { download } from '@/shared/lib/download';
import { researchApi } from './client';
import { CurveEditor, type EditableCurve } from './curve-editor';
import {
  curveCsv,
  readCurveFile,
  readCurveSamples,
  sampleCount,
  validateSample,
} from './curve-samples';
import styles from './curves.module.css';

const step = 15;
const unit = 'CNY/MWh';
const tariffFilename = 'purchase-tariff.csv';

function tariffSamples(csv: string, count: number) {
  const values = readCurveSamples(csv, step, count, '电价');
  for (const [index, value] of values.entries()) {
    const issue = validateSample(value, 0, undefined, '电价');
    if (issue) throw Error(`CSV 第 ${index + 2} 行：${issue}`);
  }
  return values;
}

export function TariffEditor({
  start,
  periods,
  tariff,
  cluster,
  readOnly,
  onChange,
  setReading,
  setDirty,
}: {
  start: string;
  periods: number;
  tariff?: TariffCurve | null;
  cluster: boolean;
  readOnly: boolean;
  onChange: (tariff?: TariffCurve) => void;
  setReading: (reading: boolean) => void;
  setDirty: (dirty: boolean) => void;
}) {
  const [session, setSession] = useState<EditableCurve>();
  const [version, setVersion] = useState(0);
  const [error, setError] = useState('');
  const dirty = useRef(false);
  const pending = useRef<AbortController>(undefined);
  useEffect(
    () => () => {
      pending.current?.abort();
      setReading(false);
      setDirty(false);
    },
    [setReading, setDirty],
  );

  const count = sampleCount(periods * step, step);
  const binding = (() => {
    if (!tariff) return {};
    if (!count) return { error: '算例时域无效，无法显示已配置的电价。' };
    try {
      const curve: EditableCurve = {
        values: tariffSamples(tariff.csv, count),
        step,
        unit,
        source: tariff.filename,
      };
      return { curve };
    } catch (issue) {
      return { error: issue instanceof Error ? issue.message : String(issue) };
    }
  })();
  const curve = session ?? binding.curve;
  const visibleError = error || (!session && binding.error);

  function markDirty(value: boolean) {
    dirty.current = value;
    setDirty(value);
  }

  function canDiscard() {
    return !dirty.current || confirm('放弃未保存的电价修改？');
  }

  function reset(next?: EditableCurve) {
    setSession(next);
    setVersion((current) => current + 1);
    setError('');
    markDirty(false);
  }

  function save(next?: TariffCurve) {
    onChange(next);
    reset();
  }

  function read(action: (signal: AbortSignal) => Promise<void>) {
    if (!count || !canDiscard()) return;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    const { signal } = controller;
    setReading(true);
    setError('');
    void action(signal)
      .catch((issue: unknown) => {
        if (!signal.aborted)
          setError(issue instanceof Error ? issue.message : String(issue));
      })
      .finally(() => {
        if (!signal.aborted) setReading(false);
      });
  }

  return (
    <section className={styles.editor} aria-label="分时购电电价">
      <h3>分时购电电价</h3>
      <p>
        {cluster
          ? '全体成员使用集群统一电价。'
          : '此曲线用于本算例的购电成本。'}{' '}
        每 15 分钟一个值，单位元/MWh。
      </p>
      <div className={styles.row}>
        <button
          type="button"
          disabled={!count}
          onClick={() =>
            read(async (signal) => {
              const response = await researchApi.defaultTariff(
                start,
                periods,
                signal,
              );
              if (signal.aborted) return;
              if (response.price_cny_per_mwh.length !== count)
                throw Error('返回的默认电价与算例时域不一致。');
              reset({
                values: response.price_cny_per_mwh,
                step,
                unit,
                source: '默认购电电价',
              });
            })
          }
        >
          读取默认电价
        </button>
        <button
          type="button"
          disabled={!count}
          onClick={() => {
            void download(
              tariffFilename,
              curveCsv(Array(count).fill(0), step),
              'text/csv;charset=utf-8',
            ).catch((issue: unknown) => setError(String(issue)));
          }}
        >
          下载电价 CSV 模板
        </button>
        {!readOnly && (
          <>
            <label>
              导入电价 CSV
              <input
                type="file"
                accept=".csv,text/csv"
                disabled={!count}
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = '';
                  if (!file) return;
                  read(async (signal) => {
                    if (file.name.length > 160)
                      throw Error('电价文件名须在 160 字符以内。');
                    const csv = await readCurveFile(file);
                    if (signal.aborted) return;
                    tariffSamples(csv, count);
                    save({
                      filename: file.name,
                      step_minutes: step,
                      unit,
                      csv,
                    });
                  });
                }}
              />
            </label>
            {tariff && (
              <button
                type="button"
                onClick={() => {
                  if (canDiscard()) save();
                }}
              >
                恢复默认电价
              </button>
            )}
          </>
        )}
      </div>
      {!tariff && <p>当前算例使用默认电价。</p>}
      {!readOnly && <p>CSV 首行为 minute,value，分钟从算例起点的 0 开始。</p>}
      {visibleError && <p role="alert">{visibleError}</p>}
      {curve && (
        <CurveEditor
          key={version}
          curve={curve}
          minimum={0}
          readOnly={readOnly}
          newBinding={session != null || tariff == null}
          onDirty={markDirty}
          onSave={(values) =>
            save({
              filename: tariffFilename,
              step_minutes: step,
              unit,
              csv: curveCsv(values, step),
            })
          }
        />
      )}
    </section>
  );
}

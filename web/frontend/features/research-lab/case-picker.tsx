import { useEffect, useState } from 'react';
import type { EditorCaseCatalog } from '@/shared/api/generated/research-case';
import { researchApi } from './client';
import { emptyValue } from './editor-empty';
import css from './case-catalog.module.css';
import styles from './style.module.css';

export function CasePicker({
  open,
}: {
  open: (caseId: string) => Promise<void>;
}) {
  const [cases, setCases] = useState<EditorCaseCatalog['cases']>();
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    researchApi.editorCases().then(
      (catalog) => {
        if (active) setCases(catalog.cases);
      },
      (cause: unknown) => {
        if (active)
          setError(cause instanceof Error ? cause.message : '读取算例失败');
      },
    );
    return () => {
      active = false;
    };
  }, []);

  const available = Boolean(cases?.length);
  const status = !cases
    ? '正在读取算例…'
    : !available
      ? '暂无已保存的算例。可从下方创建草稿。'
      : '';

  return (
    <section className={css.card} aria-labelledby="case-picker-heading">
      <h3 id="case-picker-heading">打开已有算例</h3>
      <div className={css.openRow}>
        <label className={css.field} htmlFor="research-case-picker">
          <span>按名称选择算例</span>
          <select
            id="research-case-picker"
            value={selected}
            disabled={!available}
            onChange={(event) => setSelected(event.target.value)}
          >
            <option value="">{available ? '请选择算例' : emptyValue}</option>
            {cases?.map((item) => (
              <option key={item.case_id} value={item.case_id}>
                {item.title}
                {'intervals' in item
                  ? ` · ${item.regions.join('、')} · ${item.intervals} 个时段`
                  : item.regions.length > 1 &&
                    ` · ${item.regions.length} 个成员`}
                {cases.some(
                  (other) => other !== item && other.title === item.title,
                ) && ` · 编号 ${item.case_id.slice(0, 12)}`}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className={styles.primary}
          disabled={!selected}
          onClick={() => void open(selected)}
        >
          打开算例
        </button>
      </div>
      {error ? (
        <p className={`${css.error} ${css.status}`} role="alert">
          目录读取失败。{error}
        </p>
      ) : (
        <output className={css.status}>{status}</output>
      )}
    </section>
  );
}

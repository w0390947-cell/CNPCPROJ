import { useState } from 'react';
import { codedRegionText } from '../../shared/lib/coded-region-display';
import { isPackagedRegion } from '../../shared/lib/region-presentation';
import type { NetworkResearchCase } from '@/shared/api/generated/research-case';
import { newRegionCase } from './custom-region';
import css from './case-catalog.module.css';
import styles from './style.module.css';

export function CreateRegion({
  create,
}: {
  create: (draft: NetworkResearchCase) => void;
}) {
  const [id, setId] = useState('');
  const [name, setName] = useState('');
  const [invalidField, setInvalidField] = useState<'id' | 'name'>();
  function submit() {
    const regionId = id.trim();
    const title = name.trim();
    if (
      !/^[A-Z][A-Z0-9_]{0,31}$/.test(regionId) ||
      isPackagedRegion(regionId) ||
      codedRegionText(regionId) !== regionId
    ) {
      setInvalidField('id');
      return;
    }
    if (!title) {
      setInvalidField('name');
      return;
    }
    setInvalidField(undefined);
    const day = new Date(Date.now() + 8 * 3600_000).toISOString().slice(0, 10);
    create(newRegionCase(regionId, title, day + 'T00:00:00+08:00'));
  }
  return (
    <details className={css.creation} id="create-region-case">
      <summary>从零创建新区域</summary>
      <div className={css.body}>
        <p className={css.hint}>
          创建只含一条 PCC 母线的单微网草稿，之后可添加接线、设备、负荷和曲线。
        </p>
        <div className={css.fields}>
          <div className={css.field}>
            <label htmlFor="new-region-id">新区域编号</label>
            <input
              id="new-region-id"
              value={id}
              maxLength={32}
              placeholder="TEST_D"
              aria-invalid={invalidField === 'id' || undefined}
              aria-describedby={`new-region-id-hint${invalidField === 'id' ? ' new-region-id-error' : ''}`}
              onChange={(event) => {
                setId(event.target.value);
                if (invalidField === 'id') setInvalidField(undefined);
              }}
            />
            <span id="new-region-id-hint" className={css.hint}>
              以大写字母开头，最多 32
              位，可含大写字母、数字和下划线。请避开项目预置名称。
            </span>
            {invalidField === 'id' && (
              <span id="new-region-id-error" className={css.error} role="alert">
                请输入符合规则的独立区域编号。
              </span>
            )}
          </div>
          <div className={css.field}>
            <label htmlFor="new-region-name">新区域名称</label>
            <input
              id="new-region-name"
              value={name}
              maxLength={80}
              aria-invalid={invalidField === 'name' || undefined}
              aria-describedby={
                invalidField === 'name' ? 'new-region-name-error' : undefined
              }
              onChange={(event) => {
                setName(event.target.value);
                if (invalidField === 'name') setInvalidField(undefined);
              }}
            />
            {invalidField === 'name' && (
              <span
                id="new-region-name-error"
                className={css.error}
                role="alert"
              >
                请输入区域名称。
              </span>
            )}
          </div>
        </div>
        <button className={styles.primary} type="button" onClick={submit}>
          创建区域算例
        </button>
      </div>
    </details>
  );
}

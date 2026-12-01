import { useState } from 'react';
import type {
  NetworkResearchCase,
  SavedCase,
} from '@/shared/api/generated/research-case';
import { researchApi } from './client';
import css from './case-catalog.module.css';
import styles from './style.module.css';

export function ComposeCluster({
  draft,
  install,
  act,
}: {
  draft?: NetworkResearchCase;
  install: (draft: NetworkResearchCase) => void;
  act: (work: () => Promise<void>) => Promise<void>;
}) {
  const [cases, setCases] = useState<SavedCase[]>([]);
  const [selected, setSelected] = useState<Record<string, string>>({});
  const [title, setTitle] = useState('集群协调研究');
  const [limit, setLimit] = useState('20');
  const [loaded, setLoaded] = useState(false);
  const groups = new Map<string, SavedCase[]>();
  for (const v of cases) {
    const group = groups.get(v.regions[0]) ?? [];
    group.push(v);
    groups.set(v.regions[0], group);
  }
  const memberIds = Object.values(selected).filter(Boolean);

  async function loadMembers() {
    const catalog = await researchApi.cases(false);
    setCases(catalog.cases);
    setSelected(
      Object.fromEntries(
        (draft?.member_sources ?? draft?.member_cases ?? []).flatMap(
          (member) => {
            const saved = catalog.cases.find(
              (item) => item.case_id === member.case_id,
            );
            return saved ? [[saved.regions[0], saved.case_id]] : [];
          },
        ),
      ),
    );
    if (draft?.cluster_limits) {
      setTitle(draft.title);
      setLimit(String(draft.cluster_limits.import_limit_mw));
    }
    setLoaded(true);
  }

  async function compose() {
    if (draft && !confirm('以所选单微网算例组合新的集群草稿？')) return;
    install(
      await researchApi.compose({
        title: title.trim(),
        cluster_import_limit_mw: Number(limit),
        case_ids: memberIds,
      }),
    );
  }

  return (
    <details className={css.creation} id="compose-cluster-case">
      <summary>组合集群算例</summary>
      <div className={css.body}>
        <p className={css.hint}>从已保存的单微网算例中选择成员。</p>
        <button type="button" onClick={() => void act(loadMembers)}>
          读取单微网算例
        </button>
        {loaded && (
          <>
            <div className={css.steps}>
              <section aria-labelledby="cluster-member-selection-heading">
                <h3 id="cluster-member-selection-heading">按区域选择成员</h3>
                <p className={css.hint}>
                  {groups.size < 2
                    ? '可用区域不足。请先保存至少两个不同区域的单微网算例。'
                    : '每个区域可选一个算例，至少选择两个不同区域。'}
                </p>
                <div className={css.fields}>
                  {Array.from(groups, ([region, entries]) => (
                    <label
                      className={css.field}
                      key={region}
                      htmlFor={`cluster-member-${region}`}
                    >
                      <span>{region}</span>
                      <select
                        id={`cluster-member-${region}`}
                        value={selected[region] ?? ''}
                        onChange={(e) =>
                          setSelected({ ...selected, [region]: e.target.value })
                        }
                      >
                        <option value="">不加入集群</option>
                        {entries.map((v) => (
                          <option key={v.case_id} value={v.case_id}>
                            {v.region_name} · {v.title}
                            {entries.some(
                              (other) => other !== v && other.title === v.title,
                            ) && ` · 编号 ${v.case_id.slice(0, 12)}`}
                          </option>
                        ))}
                      </select>
                    </label>
                  ))}
                </div>
              </section>
              <section aria-labelledby="cluster-draft-parameters-heading">
                <h3 id="cluster-draft-parameters-heading">集群参数</h3>
                <div className={css.fields}>
                  <label className={css.field} htmlFor="cluster-draft-title">
                    <span>集群算例名称</span>
                    <input
                      id="cluster-draft-title"
                      value={title}
                      maxLength={100}
                      onChange={(e) => setTitle(e.target.value)}
                    />
                  </label>
                  <label
                    className={css.field}
                    htmlFor="cluster-draft-import-limit"
                  >
                    <span>
                      集群总受电上限 <small>MW</small>
                    </span>
                    <input
                      id="cluster-draft-import-limit"
                      type="number"
                      step="any"
                      value={limit}
                      onChange={(e) => setLimit(e.target.value)}
                    />
                  </label>
                </div>
              </section>
            </div>
            <button
              className={styles.primary}
              type="button"
              disabled={
                memberIds.length < 2 || !title.trim() || !(Number(limit) > 0)
              }
              onClick={() => void act(compose)}
            >
              创建集群草稿
              <span aria-live="polite">（{memberIds.length} 个区域）</span>
            </button>
          </>
        )}
      </div>
    </details>
  );
}

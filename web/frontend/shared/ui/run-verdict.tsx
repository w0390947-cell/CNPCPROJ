import { Download } from 'lucide-react';
import type { ReactNode } from 'react';
import type { SimulationResult } from '@/shared/api/simulation-client';
import {
  validationAnchor,
  validationExplanation,
  validationStatus,
} from '../lib/execution-display-text';
import { panelClassName } from './result-panel';
import panel from './result-panel.module.css';
import styles from './run-verdict.module.css';

const statusLabels = {
  passed: '通过',
  violated: '未通过',
  unknown: '无法确认',
  not_computed: '未执行',
  not_applicable: '不适用',
} as const;

type CheckItem = SimulationResult['validation_items'][number];

export type DescribeRunCheck = (item: CheckItem) =>
  | {
      statusLabel: string;
      explanation: string;
      values: readonly { label: string; value: string }[];
    }
  | undefined;

export function RunVerdict({
  result,
  emptyLabel,
  failedOnly,
  onToggleFilter,
  onExport,
  anchorPrefix = 'single',
  renderLocation,
  describeCheck,
}: {
  result?: SimulationResult | null;
  emptyLabel: string;
  failedOnly: boolean;
  onToggleFilter: () => void;
  onExport: () => void;
  anchorPrefix?: 'single' | 'cluster';
  renderLocation?: (item: CheckItem) => ReactNode;
  describeCheck?: DescribeRunCheck;
}) {
  const checks = (result?.validation_items ?? []).map((item) => ({
    item,
    status: validationStatus(item),
  }));
  const counts = { passed: 0, violated: 0, unknown: 0, not_computed: 0, not_applicable: 0 };
  for (const check of checks) counts[check.status]++;
  const visible = failedOnly
    ? checks.filter(({ status }) => status === 'violated')
    : checks;
  const summary = !result
    ? '尚未校核'
    : !checks.length
      ? '未记录判据'
      : result.executive_summary.overall_passed &&
          counts.passed + counts.not_applicable === checks.length
        ? counts.not_applicable ? '适用项全部通过' : '全部通过'
        : '请复核下方判据';

  return (
    <section className={panelClassName} aria-label="运行结论">
      <h2 className={panel.title}>运行结论</h2>
      <p>本次算例校核 · {summary}</p>
      {result?.executive_summary.headline && (
        <p>{result.executive_summary.headline}</p>
      )}
      {checks.length > 0 && (
        <dl
          className={`${panel.facts} ${panel.planMetrics} ${panel.compactFacts}`}
        >
          <div>
            <dt>通过</dt>
            <dd>{counts.passed} 项</dd>
          </div>
          <div>
            <dt>未通过</dt>
            <dd>{counts.violated} 项</dd>
          </div>
          <div>
            <dt>证据不足</dt>
            <dd>{counts.unknown} 项</dd>
          </div>
          <div>
            <dt>未执行</dt>
            <dd>{counts.not_computed} 项</dd>
          </div>
          {counts.not_applicable > 0 && <div><dt>不适用</dt><dd>{counts.not_applicable} 项</dd></div>}
        </dl>
      )}
      {!result && <p>{emptyLabel}</p>}
      <div className={styles.actions}>
        <button
          type="button"
          disabled={!checks.length}
          aria-pressed={failedOnly}
          onClick={onToggleFilter}
        >
          {failedOnly && checks.length ? '查看全部' : '仅看未通过'}
        </button>
        <button type="button" disabled={!result} onClick={onExport}>
          <Download size={16} aria-hidden="true" />
          导出本次结果 JSON
        </button>
      </div>
      {visible.length > 0 && (
        <ul className={styles.checks} aria-label="校核判据">
          {visible.map(({ item, status }, index) => {
            const anchor = validationAnchor(item, anchorPrefix);
            const location = renderLocation?.(item);
            const description = describeCheck?.(item);
            const values =
              description?.values ??
              (item.actual != null || item.limit != null
                ? [
                    {
                      label: '记录值',
                      value: metricValue(item.actual, item.unit),
                    },
                    {
                      label: '判据值',
                      value: metricValue(item.limit, item.unit),
                    },
                  ]
                : []);
            return (
              <li key={`${anchor}-${index}`}>
                <section id={anchor} tabIndex={-1}>
                  <h3 className={styles.checkHeading}>
                    <span className={styles.checkName}>
                      {item.scope && <small>{item.scope}</small>}
                      {item.label}
                    </span>
                    <span className={styles.status} data-status={status}>
                      {description?.statusLabel ?? statusLabels[status]}
                    </span>
                  </h3>
                  <div className={styles.checkBody}>
                    <p>
                      {(description?.explanation ??
                        validationExplanation(item, result)) ||
                        '本项尚无计算结果。'}
                    </p>
                    {values.length > 0 && (
                      <dl className={`${panel.facts} ${panel.reactive}`}>
                        {values.map(({ label, value }) => (
                          <div key={label}>
                            <dt>{label}</dt>
                            <dd>{value}</dd>
                          </div>
                        ))}
                      </dl>
                    )}
                    <code>{item.code}</code>
                    {location && (
                      <div className={styles.actions}>{location}</div>
                    )}
                  </div>
                </section>
              </li>
            );
          })}
        </ul>
      )}
      {failedOnly && checks.length > 0 && !visible.length && (
        <p>本次算例没有未通过项。</p>
      )}
    </section>
  );
}

function metricValue(value: CheckItem['actual'], unit: CheckItem['unit']) {
  return value == null ? '未记录' : `${value}${unit ? ` ${unit}` : ''}`;
}

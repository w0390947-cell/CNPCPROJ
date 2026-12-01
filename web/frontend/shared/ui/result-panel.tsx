import type { ReactNode } from 'react';
import workspace from './execution-workspace.module.css';
import styles from './result-panel.module.css';

export const panelClassName = `${workspace.panel} ${styles.panel}`;

export function ResultPanel({
  title,
  children,
  id,
  label,
  className,
}: {
  title: string;
  children: ReactNode;
  id?: string;
  label?: string;
  className?: string;
}) {
  return (
    <section
      className={className ? `${panelClassName} ${className}` : panelClassName}
      id={id}
      tabIndex={id ? -1 : undefined}
      aria-label={label}
    >
      <h2 className={styles.title}>{title}</h2>
      {children}
    </section>
  );
}

export type PlanMetric = {
  label: string;
  value: string;
  unit: string;
  note: string;
};

export function ReferenceChartFrame({
  title,
  series,
  children,
  descriptionId,
  note,
}: {
  title: string;
  series: readonly { label: string; color: string; kind: 'line' | 'area' }[];
  children: ReactNode;
  descriptionId?: string;
  note?: ReactNode;
}) {
  return (
    <section
      className={`${styles.referenceChart} chart-panel`}
      aria-label={title}
    >
      <div className={styles.referenceHeader}>
        <h3 className={styles.subheading}>{title}</h3>
        <span className={styles.referenceUnit}>有功计划 · MW</span>
      </div>
      <ul className={styles.referenceLegend} aria-label="有功功率图例">
        {series.map(({ label, color, kind }) => (
          <li key={label}>
            <i
              data-kind={kind}
              style={{ backgroundColor: color }}
              aria-hidden="true"
            />
            {label}
          </li>
        ))}
      </ul>
      <div className={styles.referencePlot} aria-describedby={descriptionId}>
        {children}
      </div>
      {note}
    </section>
  );
}

export function PlanningDecisionPanel({
  id,
  title = '滚动规划与执行决策',
  navigation,
  summary,
  status,
  decision,
  reasons,
  emptyLabel,
  details,
  detailsLabel = '规划与校核明细',
  detailsMode = 'collapsible',
}: {
  id: string;
  title?: string;
  navigation?: ReactNode;
  summary?: ReactNode;
  status?: { code: string; label: string };
  decision?: string;
  reasons?: readonly string[];
  emptyLabel: string;
  details?: ReactNode;
  detailsLabel?: string;
  detailsMode?: 'collapsible' | 'inline';
}) {
  return (
    <ResultPanel id={id} title={title}>
      <div className={styles.planningHeader}>
        {navigation}
        <p>
          {summary ?? emptyLabel}
          {status && (
            <>
              {' · '}
              <span className={workspace.badge} data-status={status.code}>
                {status.label}
              </span>
            </>
          )}
        </p>
      </div>
      {decision && <p>{decision}</p>}
      {reasons?.map((reason) => (
        <p key={reason}>{reason}</p>
      ))}
      {details &&
        (detailsMode === 'inline' ? (
          <section className={styles.subsection}>
            <h3 className={styles.subheading}>{detailsLabel}</h3>
            <div className={styles.detailBody}>{details}</div>
          </section>
        ) : (
          <details className={`${styles.disclosure} ${styles.subsection}`}>
            <summary className={styles.subheading}>{detailsLabel}</summary>
            <div className={styles.disclosureBody}>{details}</div>
          </details>
        ))}
    </ResultPanel>
  );
}

export function PlanMetrics({ metrics }: { metrics: readonly PlanMetric[] }) {
  return (
    <dl className={`${styles.facts} ${styles.planMetrics}`}>
      {metrics.map(({ label, value, unit, note }) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>
            {value} {unit}
            <small>{note}</small>
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function EvidenceTable({
  label,
  children,
  wrapText = false,
}: {
  label: string;
  children: ReactNode;
  wrapText?: boolean;
}) {
  const className = wrapText
    ? `${styles.tableScroll} ${styles.wrapText}`
    : styles.tableScroll;
  return (
    // oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- The table viewport must be keyboard scrollable.
    <section className={className} aria-label={label} tabIndex={0}>
      <table>{children}</table>
    </section>
  );
}

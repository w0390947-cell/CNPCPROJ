'use client';

import { useMemo } from 'react';
import styles from './result-panel.module.css';

export function EvidenceJson({
  label,
  value,
}: {
  label: string;
  value: unknown;
}) {
  const json = useMemo(() => JSON.stringify(value, null, 2), [value]);
  return (
    <section className={`${styles.subsection} ${styles.jsonSection}`}>
      <h3>{label}</h3>
      <pre className={styles.evidenceJson}>{json}</pre>
    </section>
  );
}

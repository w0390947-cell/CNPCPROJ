import type { ReactNode } from 'react';
import { panelClassName } from '@/shared/ui/result-panel';
import panel from '@/shared/ui/result-panel.module.css';
import styles from './run-conditions.module.css';

const title = '仿真设置';

export function RunSettingField({
  label,
  children,
  wide = false,
}: {
  label: string;
  children: ReactNode;
  wide?: boolean;
}) {
  return (
    <div className={wide ? styles.wide : undefined}>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export function RunSettingsPanel({
  notice,
  children,
  actions,
}: {
  notice?: ReactNode;
  children: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <section
      className={panelClassName}
      id="simulation-settings"
      tabIndex={-1}
      aria-label={title}
    >
      <h2 className={panel.title}>{title}</h2>
      {notice}
      <dl className={styles.fields}>{children}</dl>
      {actions}
    </section>
  );
}

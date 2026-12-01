import type { compactRunStatus, jobProgressPresentation } from './model';
import css from './status.module.css';

export function RunStatus({
  label,
  tone,
  windowProgress,
}: ReturnType<typeof compactRunStatus> & {
  windowProgress?: ReturnType<typeof jobProgressPresentation>['windowProgress'];
}) {
  return (
    <output
      className={css.status}
      data-tone={tone}
      aria-label="仿真状态"
      aria-live="polite"
    >
      <span>
        <span className={css.label}>{label}</span>
        {windowProgress && (
          <span className={css.completed}>
            {' · '}
            {tone === 'success' ? '' : '已完成 '}
            {windowProgress.completed}
          </span>
        )}
      </span>
      {windowProgress && (
        <span className={css.details}>
          {windowProgress.window}
          {' · '}
          <span className={css.period}>{windowProgress.period}</span>
          {windowProgress.action && ` · ${windowProgress.action}`}
        </span>
      )}
    </output>
  );
}

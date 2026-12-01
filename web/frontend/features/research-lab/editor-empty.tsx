import css from './style.module.css';

export const emptyCaseHint = '请先打开或创建算例';
export const emptyValue = '—';

export function EmptyTableRow({
  columns,
  message,
}: {
  columns: number;
  message: string;
}) {
  return (
    <tr className={css.emptyRow}>
      <td colSpan={columns}>{message}</td>
    </tr>
  );
}

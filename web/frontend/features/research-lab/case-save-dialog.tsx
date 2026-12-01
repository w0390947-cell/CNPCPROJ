import { useEffect, useRef } from 'react';
import styles from './style.module.css';

export function CaseSaveDialog({
  original,
  choose,
  cancel,
}: {
  original: string;
  choose: (mode: 'copy' | 'update') => void;
  cancel: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const panel = dialog.current;
    if (!panel) return;
    panel.showModal();
    return () => panel.close();
  }, []);

  return (
    <dialog
      ref={dialog}
      className={styles.saveDialog}
      aria-labelledby="case-save-heading"
      aria-describedby="case-save-help"
      onCancel={(event) => {
        event.preventDefault();
        cancel();
      }}
    >
      <h2 id="case-save-heading">保存算例</h2>
      <p id="case-save-help">
        可创建一个独立算例，或将当前草稿保存为「{original}」的最新版本。
      </p>
      <div className={styles.caseActions}>
        <button type="button" onClick={cancel}>
          取消
        </button>
        <button type="button" onClick={() => choose('copy')}>
          保存为新算例
        </button>
        <button type="button" onClick={() => choose('update')}>
          修改原有算例
        </button>
      </div>
    </dialog>
  );
}

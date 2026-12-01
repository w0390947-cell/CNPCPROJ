import type {
  DeviceCommandEvent,
  DeviceCommandReceipt,
} from '@/shared/api/generated/single-execution';
import { EvidenceTable, ResultPanel } from './result-panel';
import styles from './result-panel.module.css';

const labels = {
  executing: '执行中',
  reached: '已达到目标',
  rejected: '本周期拒绝',
  expired: '到期未达到目标',
  released_early: '已提前交回自动控制',
  unconfirmed: '响应未确认',
};

function power(p?: number | null, q?: number | null) {
  const value = (n?: number | null) =>
    n == null ? '—' : n.toLocaleString('zh-CN', { maximumFractionDigits: 6 });
  return `${value(p)} / ${value(q)}`;
}

export function RunCommandReceipts({
  events,
  receipts,
  minute,
  completed,
  onSelect,
}: {
  events?: readonly DeviceCommandEvent[];
  receipts?: readonly DeviceCommandReceipt[];
  minute: number;
  completed: number;
  onSelect: (minute: number) => void;
}) {
  if (!events?.length && !receipts?.length) return null;
  return (
    <ResultPanel title="设备 P/Q 指令回执" label="设备 P/Q 指令回执">
      <p>第 {minute} 分钟完成节点</p>
      {receipts?.length ? (
        <EvidenceTable label="本周期设备 P/Q 指令回执">
          <thead>
            <tr>
              <th>区域 / 设备</th>
              <th>请求 P / Q（MW / Mvar）</th>
              <th>采用 P / Q（MW / Mvar）</th>
              <th>实际 P / Q（MW / Mvar）</th>
              <th>回执</th>
              <th>原因</th>
            </tr>
          </thead>
          <tbody>
            {receipts.map(({ request, accepted, status, ...row }) => (
              <tr key={request.event_id}>
                <th scope="row">
                  {request.target} / {request.device_id}
                </th>
                <td>{power(request.p_mw, request.q_mvar)}</td>
                <td>{power(row.applied_p_mw, row.applied_q_mvar)}</td>
                <td>{power(row.actual_p_mw, row.actual_q_mvar)}</td>
                <td>
                  {accepted ? '已受理 · ' : ''}
                  {labels[status]}
                </td>
                <td className={styles.tableText}>{row.reason}</td>
              </tr>
            ))}
          </tbody>
        </EvidenceTable>
      ) : (
        <p>所选分钟未记录设备指令回执。</p>
      )}
      {!!events?.length && (
        <details className={styles.disclosure}>
          <summary className={styles.subheading}>查看编排的设备指令</summary>
          <div className={styles.disclosureBody}>
            <EvidenceTable label="编排设备指令">
              <thead>
                <tr>
                  <th>区域 / 设备</th>
                  <th>请求 P / Q（MW / Mvar）</th>
                  <th>下发分钟</th>
                  <th>到期分钟</th>
                </tr>
              </thead>
              <tbody>
                {events.map((event) => (
                  <tr key={event.event_id}>
                    <th scope="row">
                      {event.target} / {event.device_id}
                    </th>
                    <td>{power(event.p_mw, event.q_mvar)}</td>
                    <td>
                      <button
                        type="button"
                        disabled={event.start_minute >= completed}
                        onClick={() => onSelect(event.start_minute + 1)}
                      >
                        第 {event.start_minute} 分钟
                      </button>
                    </td>
                    <td>
                      第 {event.start_minute + event.validity_minutes} 分钟
                    </td>
                  </tr>
                ))}
              </tbody>
            </EvidenceTable>
          </div>
        </details>
      )}
    </ResultPanel>
  );
}

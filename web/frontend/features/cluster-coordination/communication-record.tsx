import type { SimulationResult } from '@/shared/api/simulation-client';
import { EvidenceJson } from '@/shared/ui/evidence-json';
import { EvidenceTable, panelClassName } from '@/shared/ui/result-panel';
import panel from '@/shared/ui/result-panel.module.css';

export function CommunicationRecord({
  result,
  index,
}: {
  result: SimulationResult;
  index: number;
}) {
  const row = result.admm_history[index];
  const trace = row?.coordination;
  if (!row && !result.communication) return null;
  return (
    <section className={panelClassName} id="cluster-communication">
      <h2 className={panel.title}>协调轮次与通信</h2>
      {row && (
        <p>
          原始残差 {row.primal_residual} / 阈值 {row.primal_tolerance} ·
          对偶残差 {row.dual_residual} / 阈值 {row.dual_tolerance} ·
          新鲜区域报文 {row.fresh_region_count} · 后备区域{' '}
          {row.fallback_regions.join('、') || '无'}
        </p>
      )}
      {trace && (
        <>
          <p>
            通信轮次 {trace.communication_tick} · 协调轮次{' '}
            {trace.coordination_epoch} ·{' '}
            {trace.global_updated ? '已更新全局参考' : '保持已有参考'}
          </p>
          <EvidenceTable label="各区域通信状态">
            <thead>
              <tr>
                <th>区域</th>
                <th>连接</th>
                <th>响应</th>
                <th>采用方式</th>
                <th>响应发出轮次</th>
              </tr>
            </thead>
            <tbody>
              {trace.regions.map((r) => (
                <tr key={r.region}>
                  <td>{r.region}</td>
                  <td>{r.outage ? '失联' : '连通'}</td>
                  <td>{r.fresh ? '本轮新鲜' : '本轮无新鲜报文'}</td>
                  <td>{r.fallback ? '后备' : '协调'}</td>
                  <td>{r.response_sent_tick ?? '未知'}</td>
                </tr>
              ))}
            </tbody>
          </EvidenceTable>
        </>
      )}
      {result.communication?.event_executions?.map((e) => (
        <p key={e.window.event_id}>
          {e.window.event_id} · {e.window.target ?? '全局'} · 计划轮次{' '}
          {e.window.start}–{e.window.end} · 实际覆盖{' '}
          {e.observed_ticks.join('、') || '未到达'} · 匹配 {e.matched_messages}{' '}
          条报文，丢弃 {e.dropped_while_active} 条
        </p>
      ))}
      {result.communication && (
        <EvidenceJson
          label="报文收发与事件覆盖原文"
          value={result.communication}
        />
      )}
    </section>
  );
}

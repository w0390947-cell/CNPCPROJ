import { storageEnergy } from '@/shared/lib/device-energy';
import { useState } from 'react';
import { EvidenceJson } from '@/shared/ui/evidence-json';
import { EvidenceTable, panelClassName } from '@/shared/ui/result-panel';
import panel from '@/shared/ui/result-panel.module.css';
import type { ClusterExecution } from '@/shared/api/generated/cluster-execution';

export function ReserveDeliveryRecord({
  execution,
  minute,
  onSelect,
}: {
  execution: ClusterExecution;
  minute: number;
  onSelect: (minute: number) => void;
}) {
  const safety = execution.safety;
  const steps = safety?.steps ?? [];
  const index = minute - 1;
  const step =
    steps[index]?.minute === index
      ? steps[index]
      : steps.find((row) => row.minute === index);
  const observations = execution.minute_reserves ?? [];
  const recordedMinutes = Array.from(
    new Set(observations.map((row) => row.minute)),
  );
  const [recordedMinute, setRecordedMinute] = useState<number>();
  const legacySelection = !steps.length && recordedMinutes.length > 0;
  const currentMinute = legacySelection
    ? (recordedMinute ?? recordedMinutes[0])
    : minute;
  const first = observations.find(
    (row) => row.deficient || row.delivery_status === 'unknown',
  );
  const observed = observations.filter((row) => row.minute === currentMinute);
  const hasRawEvidence = Boolean(
    execution.cluster_transitions?.length ||
    execution.reserve_observations?.length,
  );
  if (!steps.length && !observations.length && !hasRawEvidence) return null;
  return (
    <section className={panelClassName}>
      <h2 className={panel.title}>分钟执行与备用交付</h2>
      {first && (
        <button
          type="button"
          onClick={() =>
            legacySelection
              ? setRecordedMinute(first.minute)
              : onSelect(first.minute)
          }
        >
          定位最早备用不足或交付未知 · {first.region} · {first.minute} 分钟
        </button>
      )}
      {legacySelection && (
        <label>
          备用观测分钟
          <select
            value={currentMinute}
            onChange={(event) =>
              setRecordedMinute(Number(event.currentTarget.value))
            }
          >
            {recordedMinutes.map((value) => (
              <option key={value} value={value}>
                {value} 分钟
              </option>
            ))}
          </select>
        </label>
      )}
      {!step && !legacySelection && (
        <p>
          {minute === 0 && steps.length
            ? '第 0 分钟为执行前初态。'
            : `第 ${minute} 分钟尚无执行记录。`}
        </p>
      )}
      {observed.map((row) => (
        <p key={row.region}>
          {row.region} · 电量 {row.energy_mwh} MWh · 备用需求 {row.required_mw}{' '}
          MW · 可用向上 / 向下 {row.available_up_mw} / {row.available_down_mw}{' '}
          MW · {row.delivery_status ?? '交付状态未知'}
        </p>
      ))}
      {step && safety && (
        <>
          <p>
            控制来源 {step.source} · 该步结束时的备用认证{' '}
            {step.reserve?.status ?? '未记录'}
            {step.reason && ' · ' + step.reason}
          </p>
          <EvidenceTable label="所选区间的实际备用调用与交付">
            <thead>
              <tr>
                <th>区域</th>
                <th>初始 / 结束电量 MWh</th>
                <th>备用要求 MW</th>
                <th>区域备用认证</th>
                <th>实际调用与交付 MW</th>
              </tr>
            </thead>
            <tbody>
              {safety.domain.regions.map((r, i) => {
                const certificate = step.reserve?.regions.find(
                  (c) => c.inputs.region === r.region,
                );
                const actual = step.actual_reserve_delivery?.[i];
                return (
                  <tr key={r.region}>
                    <th>{r.region}</th>
                    <td>
                      {storageEnergy(step.before[i]) ?? '未知'} /{' '}
                      {storageEnergy(step.after[i]) ?? '未知'}
                    </td>
                    <td>
                      {certificate?.inputs.required_mw ?? r.required_reserve_mw}
                    </td>
                    <td>
                      {certificate?.status ?? '未记录'} {certificate?.reason}
                    </td>
                    <td>
                      {actual ? (
                        <>
                          请求 {actual.requested_pcc_up_mw} · 实际{' '}
                          {actual.delivered_up_mw
                            ? '[' +
                              actual.delivered_up_mw.low +
                              ', ' +
                              actual.delivered_up_mw.high +
                              ']'
                            : '未知'}{' '}
                          · {actual.certified ? '已获证' : '未获证'}{' '}
                          {actual.reason}
                        </>
                      ) : (
                        '该区间无交付观测'
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </EvidenceTable>
        </>
      )}
      {hasRawEvidence && (
        <EvidenceJson
          label="区域采用、联合决策与备用认证原文"
          value={{
            transitions: execution.cluster_transitions,
            certificates: execution.reserve_observations,
          }}
        />
      )}
    </section>
  );
}

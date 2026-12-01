import type {
  SingleInitialPreview,
  StartupAssessment,
} from '@/shared/api/generated/research-case';
import { initialSourceLabel } from '@/shared/lib/initial-source';

export function ClusterStartupDetails({
  name,
  devices,
  initial,
  startup,
}: {
  name: string;
  devices: SingleInitialPreview['devices'];
  initial: SingleInitialPreview['initial'];
  startup: StartupAssessment;
}) {
  return (
    <details>
      <summary>
        {name} 初始出力 · {startup.certified ? '校核通过' : '未通过启动校核'}
      </summary>
      <p>
        {startup.reason} 并网点有功 {startup.pcc_mw?.low.toFixed(6) ?? '未取得'}{' '}
        MW
      </p>
      <table>
        <thead>
          <tr>
            <th>设备</th>
            <th>有功 (MW)</th>
            <th>无功 (Mvar)</th>
          </tr>
        </thead>
        <tbody>
          {devices.resources.map((device, i) => (
            <tr key={device.resource_id}>
              <th>{device.resource_id}</th>
              <td>
                {initial.p_mw[i]}{' '}
                {initialSourceLabel(startup.sources[device.resource_id]?.p_mw)}
              </td>
              <td>
                {initial.q_mvar[i]}{' '}
                {initialSourceLabel(
                  startup.sources[device.resource_id]?.q_mvar,
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

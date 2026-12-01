import type {
  InitialReading,
  SingleFleetProfile,
} from '@/shared/api/generated/research-case';
import css from './style.module.css';

function Reading({
  label,
  reading,
  change,
}: {
  label: string;
  reading?: InitialReading | null;
  change: (value?: InitialReading) => void;
}) {
  return (
    <>
      <input
        type="number"
        step="any"
        aria-label={label}
        placeholder="自动计算"
        key={reading?.value ?? 'auto'}
        defaultValue={reading?.value ?? ''}
        onBlur={({ currentTarget: input }) => {
          if (!input.validity.valid) return;
          if (!input.value) change();
          else if (Number.isFinite(input.valueAsNumber))
            change({
              source: reading?.source ?? 'specified',
              value: input.valueAsNumber,
            });
        }}
      />
      {reading && (
        <select
          aria-label={label + '来源'}
          value={reading.source}
          onChange={(event) =>
            change({
              ...reading,
              source:
                event.target.value === 'measured' ? 'measured' : 'specified',
            })
          }
        >
          <option value="specified">用户指定</option>
          <option value="measured">现场实测</option>
        </select>
      )}
    </>
  );
}

export function FleetStartupEditor({
  profile,
  edit,
}: {
  profile: SingleFleetProfile;
  edit: (patch: Partial<SingleFleetProfile>) => void;
}) {
  return (
    <section className={css.inspectionTable}>
      <h3>设备初始出力</h3>
      <p>
        留空的分量由仿真计算。填写的分量按原值校核，可分别标记为实测或指定。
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
          {(['wind', 'pv', 'storage', 'svg'] as const).flatMap((kind) =>
            (profile[kind] ?? []).map((row) => (
              <tr key={row.id}>
                <th scope="row">{row.id}</th>
                {(['initial_p', 'initial_q'] as const).map((axis) => {
                  const legacyQ =
                    axis === 'initial_q' && 'startup_mvar' in row
                      ? row.startup_mvar
                      : undefined;
                  const reading =
                    row[axis] ??
                    (legacyQ != null
                      ? { value: legacyQ, source: 'specified' as const }
                      : undefined);
                  return (
                    <td key={axis}>
                      <Reading
                        label={
                          row.id +
                          (axis === 'initial_p' ? ' 初始有功' : ' 初始无功')
                        }
                        reading={reading}
                        change={(value) =>
                          edit({
                            [kind]: profile[kind]?.map((device) =>
                              device.id === row.id
                                ? {
                                    ...device,
                                    [axis]: value,
                                    ...(legacyQ != null
                                      ? { startup_mvar: undefined }
                                      : {}),
                                  }
                                : device,
                            ),
                          })
                        }
                      />
                    </td>
                  );
                })}
              </tr>
            )),
          )}
        </tbody>
      </table>
    </section>
  );
}

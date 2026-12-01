'use client';

import { useState, useSyncExternalStore, type SubmitEvent } from 'react';
import { useRouter } from 'next/navigation';
import { maxSolveBudgetSeconds } from '@/shared/api/generated/research-case';
import {
  preferencesSnapshot,
  readPreferences,
  samplingSteps,
  savePreferences,
  subscribeToPreferences,
} from '@/shared/lib/simulation-preferences';
import {
  PlatformHeader,
  PlatformNavigation,
} from '@/shared/ui/platform-chrome';
import workspace from '@/shared/ui/scientific-workspace.module.css';
import styles from './style.module.css';

const singleBudgetFields = [
  { name: 'single_solve_seconds_first', label: '第一档' },
  { name: 'single_solve_seconds_second', label: '第二档' },
  { name: 'single_solve_seconds_third', label: '第三档' },
] as const;

export function SimulationSettings() {
  const router = useRouter();
  const snapshot = useSyncExternalStore<string | undefined>(
    subscribeToPreferences,
    preferencesSnapshot,
    () => undefined,
  );
  const saved = readPreferences(snapshot ?? '');
  const [feedback, setFeedback] = useState<{
    message: string;
    kind: 'success' | 'error';
  }>();
  function save(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (name: string) => Number(data.get(name));
    const step = samplingSteps.find((s) => s === value('sample_step_seconds'));
    if (!step) return;
    try {
      savePreferences({
        sample_step_seconds: step,
        time_limit_seconds: value('time_limit_seconds'),
        single_solve_seconds: [
          value(singleBudgetFields[0].name),
          value(singleBudgetFields[1].name),
          value(singleBudgetFields[2].name),
        ],
        regional_plan_workers: value('regional_plan_workers'),
        admm_max_iterations: value('admm_max_iterations'),
        load_fraction: value('load_percent') / 100,
        renewable_fraction: value('renewable_percent') / 100,
        seed: value('seed'),
        correlation_seconds: value('correlation_seconds'),
      });
      setFeedback({
        message: '已保存模型配置，新建仿真时生效。',
        kind: 'success',
      });
    } catch (cause) {
      setFeedback({
        message:
          cause instanceof RangeError
            ? '保存失败。' + cause.message
            : '保存失败，请检查浏览器是否允许本地存储。',
        kind: 'error',
      });
    }
  }
  return (
    <div className={`control-room ${workspace.scope} ${workspace.palette}`}>
      <a className="skip-link" href="#settings">
        跳到设置
      </a>
      <PlatformHeader />
      <PlatformNavigation
        activeItem="settings"
        onNavigate={(item) => {
          if (item.id !== 'settings') router.push(item.href);
        }}
      />
      <main className="workspace" id="settings" aria-label="设置" tabIndex={-1}>
        <form
          className={styles.form}
          onSubmit={save}
          onChange={() => setFeedback(undefined)}
          onInvalidCapture={(event) => {
            if (!(event.target instanceof HTMLElement)) return;
            const advanced = event.target.closest('details');
            if (advanced) advanced.open = true;
          }}
        >
          <div className={styles.columns}>
            <section
              className={styles.panel}
              aria-labelledby="sampling-heading"
            >
              <header className={styles.panelHeading}>
                <h2 id="sampling-heading">采样与求解</h2>
                <span>单微网与集群</span>
              </header>
              <fieldset
                key={snapshot}
                className={styles.fields}
                disabled={snapshot === undefined}
                aria-labelledby="sampling-heading"
              >
                <fieldset
                  className={styles.sampling}
                  aria-describedby="sampling-help"
                >
                  <legend>分钟内仿真步长</legend>
                  <div className={styles.samplingOptions}>
                    {samplingSteps.map((step) => (
                      <label className={styles.samplingOption} key={step}>
                        <input
                          type="radio"
                          name="sample_step_seconds"
                          value={step}
                          defaultChecked={
                            snapshot !== undefined &&
                            saved.sample_step_seconds === step
                          }
                        />
                        <span className={styles.step}>{step} 秒</span>
                        <small>每分钟 {60 / step + 1} 个采样点</small>
                      </label>
                    ))}
                  </div>
                  <p className={styles.help} id="sampling-help">
                    步长越大，设备响应和网络校核的计算量越少，也越容易遗漏短时波动或越限。
                  </p>
                </fieldset>
                <fieldset aria-describedby="single-solver-budget-help">
                  <legend>单微网求解分级预算（秒）</legend>
                  <div className={styles.singleBudgetInputs}>
                    {singleBudgetFields.map(({ name, label }, index) => (
                      <div className={styles.field} key={name}>
                        <label htmlFor={name}>{label}</label>
                        <input
                          id={name}
                          name={name}
                          type="number"
                          min="0"
                          max={maxSolveBudgetSeconds}
                          step="any"
                          required
                          defaultValue={saved.single_solve_seconds[index]}
                        />
                      </div>
                    ))}
                  </div>
                  <p className={styles.help} id="single-solver-budget-help">
                    每档大于 0 且不超过 {maxSolveBudgetSeconds} 秒，按档递增。满足超时重试条件时进入下一档。
                  </p>
                </fieldset>
                <div className={styles.field}>
                  <label htmlFor="solver-budget">集群求解器单次预算（秒）</label>
                  <input
                    id="solver-budget"
                    name="time_limit_seconds"
                    type="number"
                    min="0"
                    max={maxSolveBudgetSeconds}
                    step="any"
                    required
                    defaultValue={saved.time_limit_seconds}
                    aria-describedby="solver-budget-help"
                  />
                  <p className={styles.help} id="solver-budget-help">
                    大于 0，最多 {maxSolveBudgetSeconds} 秒。
                  </p>
                </div>
              </fieldset>
            </section>
            <section
              className={styles.panel}
              aria-labelledby="coordination-heading"
            >
              <header className={styles.panelHeading}>
                <h2 id="coordination-heading">集群协调</h2>
                <span>仅集群</span>
              </header>
              <fieldset
                key={snapshot}
                className={styles.fields}
                disabled={snapshot === undefined}
                aria-labelledby="coordination-heading"
              >
                <div className={styles.field}>
                  <label htmlFor="coordination-iterations">最大协调轮次</label>
                  <input
                    id="coordination-iterations"
                    name="admm_max_iterations"
                    type="number"
                    min="4"
                    max="1000"
                    required
                    defaultValue={saved.admm_max_iterations}
                    aria-describedby="coordination-iterations-help"
                  />
                  <p className={styles.help} id="coordination-iterations-help">
                    可设为 4 至 1000 轮。
                  </p>
                </div>
                <div className={styles.field}>
                  <label htmlFor="regional-workers">区域规划并行数</label>
                  <select
                    id="regional-workers"
                    name="regional_plan_workers"
                    defaultValue={saved.regional_plan_workers}
                    aria-describedby="regional-workers-help"
                  >
                    <option value="1">1（串行）</option>
                    <option value="2">2</option>
                    <option value="3">3</option>
                  </select>
                  <p className={styles.help} id="regional-workers-help">
                    内存有限时可选择串行，让各区域依次完成规划。
                  </p>
                </div>
              </fieldset>
            </section>
          </div>
          <details className={styles.advanced}>
            <summary>高级模型配置</summary>
            <fieldset
              key={snapshot}
              className={styles.advancedContent}
              disabled={snapshot === undefined}
              aria-label="分钟内执行扰动"
            >
              <div className={styles.columns}>
                <fieldset className={styles.fields}>
                  <legend>扰动幅度</legend>
                  <div className={styles.field}>
                    <label htmlFor="load-percent">负荷扰动幅度（%）</label>
                    <input
                      id="load-percent"
                      type="number"
                      name="load_percent"
                      min="0"
                      max="20"
                      step="any"
                      required
                      defaultValue={saved.load_fraction * 100}
                      aria-describedby="load-percent-help"
                    />
                    <p className={styles.help} id="load-percent-help">
                      0 至 20%
                    </p>
                  </div>
                  <div className={styles.field}>
                    <label htmlFor="renewable-percent">风光扰动幅度（%）</label>
                    <input
                      id="renewable-percent"
                      type="number"
                      name="renewable_percent"
                      min="0"
                      max="50"
                      step="any"
                      required
                      defaultValue={saved.renewable_fraction * 100}
                      aria-describedby="renewable-percent-help"
                    />
                    <p className={styles.help} id="renewable-percent-help">
                      0 至 50%
                    </p>
                  </div>
                </fieldset>
                <fieldset className={styles.fields}>
                  <legend>扰动序列</legend>
                  <div className={styles.field}>
                    <label htmlFor="disturbance-seed">执行扰动随机种子</label>
                    <input
                      id="disturbance-seed"
                      type="number"
                      name="seed"
                      min="0"
                      max={Number.MAX_SAFE_INTEGER}
                      required
                      defaultValue={saved.seed}
                      aria-describedby="disturbance-seed-help"
                    />
                    <p className={styles.help} id="disturbance-seed-help">
                      决定运行期间的扰动序列。预测曲线种子在算例编辑页设置。
                    </p>
                  </div>
                  <div className={styles.field}>
                    <label htmlFor="disturbance-correlation">
                      扰动相关时间（秒）
                    </label>
                    <input
                      id="disturbance-correlation"
                      type="number"
                      name="correlation_seconds"
                      min="1"
                      max={Number.MAX_SAFE_INTEGER}
                      required
                      defaultValue={saved.correlation_seconds}
                      aria-describedby="disturbance-correlation-help"
                    />
                    <p
                      className={styles.help}
                      id="disturbance-correlation-help"
                    >
                      相邻扰动节点的间隔，须为正整数。
                    </p>
                  </div>
                </fieldset>
              </div>
            </fieldset>
          </details>
          <div className={styles.saveBar}>
            <p className={styles.help}>
              配置保存在当前浏览器，供新提交的仿真使用。
            </p>
            <div className={styles.saveAction}>
              <button type="submit" disabled={snapshot === undefined}>
                保存设置
              </button>
              <output aria-live="polite" data-kind={feedback?.kind}>
                {feedback?.message}
              </output>
            </div>
          </div>
        </form>
      </main>
    </div>
  );
}

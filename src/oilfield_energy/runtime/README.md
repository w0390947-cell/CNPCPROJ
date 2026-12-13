# 技术运行设施

本包负责受控进程、任务租约、日志存储、保留策略和周期生命周期。它接收注入的处理器，不读取业务模块来判断电压、能量、恢复许可或命令有效性。

`atomic_json.write_atomic_json` 以 UTF-8 写入同目录临时文件，完成后替换目标，编码失败时清理临时文件。作业和实时日志共用该入口。序列化模式由调用方指定，作业结果继续使用紧凑编码。

`algorithm_trace` 定义版本化的模块活动与交接记录。工作进程通过注入的观察协议提交元数据，记录与同一次任务尝试绑定。开始、结束和交接事件以进程内单调时间计时，提交顺序用于分页和历史回放。日志写入失败时保留已经提交的前缀，计算流程继续按原任务状态处理。

进程、线程、连接和文件有明确拥有者及关闭顺序。取消任务与撤销现场动作分别处理；缓存及保留不能删除仍需保存的原始证据。模块导入不启动线程或创建运行资源。

`worker_process` 是登记的公开技术边界：独占、无缓冲二进制所有权管道先关闭，再按 `WorkerShutdownBudget` 等待、terminate、kill。它只保证有限的进程等待，末次超时/OS 失败传播，不等于硬实时或整项计算预算。`worker_lifetime` 在 Windows 同时隔离 Python stdin、OS 标准句柄与 CRT fd 0，使提前监听能与 NumPy 导入及后代启动共存。默认仿真启动入口在重型导入前启用监听；旧兼容入口保留原生命周期语义。验证与限制见 ADR-0071。

`job_budget` / `worker_deadline` 拥有总时间和队列容量边界。`JobExecutionLimits` 在装配时重新校验；默认总时间 3600 秒（含排队、启动、求解及结果准备），8 项等待容量，0.05 秒监听间隔，允许的总时间上限为 7 天。它们是离线运行配置，不是模型时长或性能承诺。启动器通过 `WorkerLauncher` 注入，默认安装模块启动；可信启动配置不能来自 HTTP 请求。`clock` 端口须为快速、非阻塞的单调时钟，不回调协调者。

每个 worker 有独立监听，无客户端/协调者轮询也会停止过期计算。完成与过期在结果准备后统一裁决，过期不发布成功。队列过期在协调者维护时记录失败，不重新发放预算；Web 已有独立维护循环。最终原子状态提交和停止系统调用受 OS/文件系统制约，不宣称硬实时。`execution_policy.json` v1 保存原配置和墙钟追溯时间；单调时钟不跨重启恢复，历史终态目录不回填新文件。模式由 `python -m tools.export_job_runtime_schema --check` 验证。

`job_files` 承接本地作业状态和结果 JSON 的原子写入。`result.json` 沿用紧凑编码。工作进程和协调者共用文件规则，状态和历史结构由仿真工作流定义。

受管作业已具备上述时间/队列边界；同步研究/批量 CLI 的整批隔离、CPU/内存配额和多平台性能仍按迁移计划推进。生命周期测试注入的冻结历史结果只用于协议验证。详细决策见 [ADR-0072](../../../docs/architecture/decisions/0072-job-total-budget.md)。

维护角色和边界以[模块登记](../../../docs/architecture/modules.toml)为准；当前各技术子模块供装配代码使用，不宣称对外发布独立 API。验证入口为 `tests/unit/runtime/`、`tests/integration/service/test_managed_parallel.py` 和 `tests/integration/dispatch/test_parallel_regions.py`。相关行为变更须验证故障与资源回收路径。

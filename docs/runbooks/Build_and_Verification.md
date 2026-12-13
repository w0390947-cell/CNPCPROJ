# 构建、验证与支持范围

后端使用 `.python-version` 中的 Python 3.12 作为开发、CI 和部署验证基线。`pyproject.toml` 的安装元数据允许 Python 3.10 及以上，发布时以实际执行的支持矩阵为准。Python 的依赖解析来自 `uv.lock`，前端依赖来自 `web/frontend/package-lock.json`。

| 环境 | 入口 | 当前证据 |
|---|---|---|
| Windows x64，Python 3.12 | PowerShell，本地 CLI 和后端 | 3.12.1 隔离 wheel 运行了 30 分钟单微网，复算安全和跟踪通过。 |
| Windows x64，Python 3.14 | 隔离 wheel 探测 | 3.14.0 通过同一短算例探测，属于补充验证。 |
| Ubuntu 24.04 x64，Python 3.12 | Bash、后端和 systemd | WSL2 的 Python 3.12.3 已验证锁定安装、后端检查、独立 wheel 和三地区 24 个静态网络场景。托管运行及目标机 systemd 验收另有验证要求。 |
| 前端，Node.js 22.13 及以上 | `npm ci --include=dev` 和 `npm run build` | PR 配置覆盖 Node.js 22，本地已运行类型、契约、页面回放和生产构建。 |

SCIP 由 PySCIPOpt 提供，凸协调使用 CVXPY 及锁定的开源后端。验收时记录操作系统、架构、Python 与 NumPy 版本、求解器版本及具体求解能力。CPU 线程、内存、磁盘和总时限随运行用途和实际算例测量。固定集群算例的运行证据单独查看迁移记录。

项目内仍以 `uv sync --locked --python 3.12` 安装完整运行环境。安装 wheel 时，基础包面向电网和量测契约及现场资料入口。`numerical` 提供数值后端，`reporting` 提供图表依赖，`web` 包含 Web 及仿真依赖，`full` 提供全部控制台功能。使用 pip 安装全套功能时，在 wheel 路径后指定 `[full]`。日常开发在完整环境另加 `--extra field-dev`。[uv 安装和同步说明](https://docs.astral.sh/uv/concepts/projects/sync/)

`requirements.txt` 是 `uv.lock` 的含摘要导出，Ubuntu 兼容入口 `requirements-ubuntu.lock` 引用该文件。重新生成使用 `uv --quiet export --locked --format requirements.txt --no-dev --no-emit-project --no-header --output-file requirements.txt`。历史交付如需复用原依赖，使用随交付包冻结的安装输入。

## PR 检查

| GitHub 检查 | 命令与范围 | 负责人 | 时限 |
|---|---|---|---|
| `Python (ubuntu-24.04)`、`Python (windows-2025)` | `uv lock --check`，锁定安装，`tools.check_architecture`，生成契约，核心数值、严格类型及已迁移目录的 Ruff 检查。新增架构差距、失效基线或漂移均导致失败。 | 项目技术负责人和各模块维护负责人 | 每个平台 25 分钟 |
| `Frontend types, tests and build` | 锁定安装，`tsc --noEmit --incremental false`，任务状态契约、页面结果身份回放、前端注册边界、共享传输 lint/格式和生产构建。类型、接口和构建失败均阻断该检查。 | 前端维护负责人 | 20 分钟 |

命令顺序和参数见 [CI 定义](../../.github/workflows/quality.yml)。本地按该顺序使用 Python 3.12、uv 0.10.8，以及 `npm ci`。对模型、故障恢复或现场适用性有影响的改动，按 [ENG-ARCH-001](../../docs3/Code_Organization_Standard.md) 的风险矩阵补充对应验收。托管检查及分支保护以仓库实际设定和运行记录为准。

后端 CI 将 `OPENBLAS_NUM_THREADS` 和 `OMP_NUM_THREADS` 固定为 1，与本次 Windows 全量分片和候选复算的验证环境一致。部署使用自身的资源配置和实际测得的时限。

HTTP 路由以 FastAPI 的 OpenAPI 为源。`python -m tools.export_economic_contracts` 一起生成 OpenAPI 快照、浏览器 HTTP 操作和相关结果契约，CI 用同一命令的 `--check` 参数核对生成物。WebSocket 状态以独立作业状态模式校验。

已定义 UTC 19:17 的每日验证及手动触发入口。后端执行全量测试并构建 wheel 和 sdist。独立锁定环境验证基础包、完整 wheel 和 sdist，基础包执行合成固定潮流，完整 wheel 执行小规模 N−1。后端证据包括 JUnit、制品摘要、生产依赖审计和已安装包的许可证清单，预留每个平台 180 分钟。前端附加全量 Node.js 测试，并保存构建及生产依赖清单。以对应候选的实际执行记录判定是否通过。

报告环境采用 Python 3.12 和相应锁定的 Pillow 13。安装元数据仍允许 Python 3.10 在兼容环境使用基础包。Python 3.10 的历史报告依赖仍解析到 Pillow 12，生产候选的安全验证范围为 Python 3.12。

## 候选制品与回退

候选分别保留 wheel、构建环境、依赖及许可证清单、前端产物和锁文件，记录字节摘要及安装证据。部署前在官方支持平台安装同一候选并核对摘要，运行启动、取消、历史结果回读和受影响的真实数值用例。使用项目对应的 Python 环境启动进程，冻结现场与历史输入。需要回退时按已验证应用、接口和存量文件模式逐项恢复；原始资料和备份位置见[归档手册](Local_Project_Archives.md)。

公开候选的评审范围以获准发布的具体文件和源码摘要为准。第 53 批的 1,664 份文件已重新验证摘要。比较清单 `archives/organization-20261210/local-review-candidate-comparison.json` 记录它与整顿起点的 658 个路径差异，并标出已知的并行研究资料。发布评审时据此检查共享实现中的变更归属，按批准范围重建候选，再核对制品、契约和运行证据的版本。模块评审职责见[模块登记](../architecture/modules.toml)。

起点快照相对整顿开始时的 Git 提交有 51 条受控路径的内容变化和 5 条提交树以外的路径。第 53 批与其中 46 条受控路径存在重叠，冻结的共享实现和生成契约也已包含研究字段 `finite_energy_return_schedule`。公开范围需要逐项确认重叠路径中的实际改动。起点比较与第 47、50、53、54 批之间的变化见本地 `archives/organization-20261210/local-review-source-lineage.json`。

## 作业资源和部署验收

| 运行范围 | 应用自带的边界 |
|---|---|
| Web 受管研究任务 | 每个任务管理器单个重型子进程、最多 8 个排队任务、默认 3,600 秒总预算。总预算从入队开始，并覆盖导入和结果准备。 |
| 研究会话存储 | 默认保留期 24 小时，容量达到 5,000,000,000 字节时阻断新任务进入。需要长久保存的证据按归档手册转存。 |
| CLI 集群批量 | 默认单次最多 1,048,576 字节、64 个请求，所有任务消耗同一个总预算。 |
| 数值库线程 | 启用线程限制的子进程启动时为未设置的 BLAS 数值库和 OpenMP 线程变量填入 1，保留操作环境的显式值。 |

应用级边界和宿主机资源限制配套使用。部署责任方按代表性负载为研究服务和在线控制分配独立 CPU、内存及工作目录限额，保存实测峰值、超限结果和恢复记录。发布验收验证研究任务处于容量或资源上限时在线控制仍在时限内响应，以及进程取消或资源终止后没有发布部分结果。现有隔离候选使用合成输入核对队列、任务所有权和取消回收。目标宿主的 CPU 与内存配额和在线优先级需以部署现场的演练验收。

现场固定时刻潮流按已批准的台账、运行方式、测点映射和同刻量测验收。整顿候选已用合成资料验证入口和输出。现场多时段优化另需带版本的逐母线时序映射，确认计量范围、单位与倍率、PCC 方向及资料质量，再实现并验收 `FieldCaseBuilder.build()` 的 `ProjectCase` 构造。两条路径的输入范围与调用入口见[固定时刻潮流说明](../../docs3/Field_Snapshot_Power_Flow.md)和[现场数据文件说明](../../docs3/guides/Field_Dataset_Files.md)。

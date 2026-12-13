# 延安六区单微网优化正式实验

本批次运行杏河、化子坪、坪桥、榆树、沙集和新寨的优化版。脚本校验 `configs/cases/` 中六份输入的完整 SHA-256。这六份文件与本机 Web 算例库的正式优化版一致。批次使用独立算例库和结果目录。

## 在 Windows 本机启动

项目的 `.venv` 已配置好时，在项目根目录的 PowerShell 中运行：

```powershell
.\tools\run_yanan_optimized_cases.ps1
```

脚本在当前窗口显示进度。运行期间保持该窗口开启。加 `-Check` 只核对输入，预检通过后去掉该参数即可开始正式实验。默认结果目录为 `results/yanan-single-optimized/formal-windows-01/`。重复执行命令可续接同一批次。新批次可以通过 `-OutputDirectory` 指定目录，通过 `-JobHours` 设置单个任务的实际时间上限。

上一轮同名 Windows 批次已终止并归档，历史结果位置见[本地归档手册](../runbooks/Local_Project_Archives.md)。当前默认目录供新一轮任务使用。

## 在 Ubuntu 工作站启动

在 Ubuntu 工作站使用 Python 3.12。从当前仓库安装时，`requirements-ubuntu.lock` 读取由 `uv.lock` 导出的版本和摘要。恢复历史交付时使用该交付包随附的依赖文件。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-ubuntu.lock
.venv/bin/python -m pip install --no-deps -e .
.venv/bin/python -B -m tools.run_yanan_optimized_cases --background
```

启动批次和恢复同一批次时应保持 Python 与依赖版本一致。

加 `--check` 可先只核对输入及任务设置。正式命令启动后，关闭终端不会停止后台批次。通过 `tail -f results/yanan-single-optimized/formal-01/batch.log` 查看进度。用 `Ctrl+C` 退出该查看命令。需要停止批次进程时，可向启动时给出的当前批次 PID 发送 `TERM`，让它记录已提交的任务状态并关闭求解进程。

## 配置与归档

- 每区执行 24 小时仿真，含 96 个 15 分钟规划时段，共 1,440 个执行分钟。采样间隔为 **1 秒**，启用储能，扰动沿用 Web 默认参数。参考计划和滚动求解沿用 **180、600、1800 秒**三档。
- 批次与六区 Web 优化提交默认采用购电量优先。求解与执行分别记录模型购电量和并网点实际计量。两版合计降幅按各区实际全天购电量分别求和后计算。
- 每个任务默认可用 **24 小时实际运行时间**，包含计算、校核和发布结果。这给六个任务提供最多约六天的串行任务预算。新批次可用 `--job-hours` 指定其它上限，已开始的批次保留其冻结配置。24 小时是本轮单任务上限，全天完成情况以实际执行记录为准。
- Ubuntu 默认输出目录为 `results/yanan-single-optimized/formal-01/`。在各自平台重复执行同一命令可复核或续接该批次。脚本认领已提交的任务编号，跳过已归档的终态，向下运行尚未提交的区域。进程中断后，从批次任务记录续接。已经中断的单项保留原状态。要重做整批实验，可指定新的输出目录。
- 每个区域的子目录保留提交请求、冻结输入、任务时限、状态和正式结果文件。任务超时时保留后端已报告的完整窗口进度及错误码。汇总 `summary.json` 分列全天覆盖、实际计量、校核结论和可用的全天购电及储能费用。终态为 `complete` 表示实算记录覆盖 1,440 分钟，校核结果以汇总字段和正式结果为准。
- 批次复用 Web 的研究提交与独立求解进程，计算结果保存在本机，后台启动不依赖浏览器。批次日志、清单和结果目录属于本地实验产物。

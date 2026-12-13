# 本地资料与历史结果

| 资料 | 保存位置 | 维护方式 |
|---|---|---|
| 客户原件 | 本地受限资料区，当前分布见本地盘点 | 记录来源与字节摘要。标准化输入保留转换记录和源摘要。 |
| 已交付文件 | `archives/deliverables/` | 按交付日期和主题保存完整交付包及随包清单。 |
| 历史运行和验证 | `archives/` 中已建立的重放资料，以及盘点登记的既有 `artifacts/`、`results/` 目录 | 保留原请求、输入、版本、状态和已发布结果。重放脚本所用目录随入口验证。 |
| 在用会话与现场初始化 | `results/web_sessions/`、`artifacts/field-initialization/`，以及各工具显式配置的目录 | 依据作业租约和持久化规则管理。先确认作业状态与恢复路径，再转入历史归档。 |
| 算例库 | `artifacts/research-versions/` | 仅发布经过确认的数据库、配方及小时算例证据，保留独立备份。 |

## 算例库同步与恢复

Web 服务默认在项目根目录下的 `artifacts/research-versions/` 读取算例。指定自定义状态目录的服务使用该目录下的 `research-versions/`。首次部署时，先检查目标是否已有数据。对非空目录先停服并独立备份，在另一个目录验证新副本后再切换。

- `cases.sqlite3` 通过 [Git LFS](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-git-large-file-storage) 保存完整文件。Git 提交中记录内容摘要和大小。新机器需先安装 Git LFS 并执行 `git lfs install`，再执行 `git clone`。已有干净工作区可执行 `git pull --ff-only` 和 `git lfs pull`。离线部署应从取回实际数据库的工作区复制完整算例目录。
- 根目录中以 64 位十六进制摘要命名的 JSON 保存早期配方。新寨小时验证还需要 `hourly/<算例编号>/current.json` 及对应摘要子目录的 `inputs.json`、`result.json`。文件内容参与摘要校验，不要转换换行或手工格式化。
- 本次首次入库覆盖 18 个当前网络算例、238 个历史版本、7 个独立配方和两组小时验证记录。配方与网络算例有重合。旧版小时结果的风光合计仅在校验时由逐设备曲线计算，原件保持不变。Web 历史任务、通用仿真结果和 SQLite 事务日志仍在本地。

在项目 Python 环境中运行 `python -m tools.verify_research_catalog`。检查其他位置可加 `--catalog <算例目录>`。校验涵盖 SQLite 完整性、外键、版本摘要、成员引用和小时证据。确定是干净克隆时，用 `git lfs ls-files -l` 对照校验输出的 SHA-256，并用 `git status --short -- artifacts/research-versions` 检查文件有无缺失或本地修改。

更新时先同步再编辑，尽量由一台机器负责写入。保存后停止可能写入算例的服务与脚本，确认无活动事务。若存在未合并的日志，先通过 SQLite 完成恢复，不要删除日志。检查新增资料的公开权限后再提交。可在已激活的项目环境中执行以下命令。

```bash
python -m tools.verify_research_catalog
git add -- artifacts/research-versions
git lfs status
git diff --cached --stat
git commit -m "Update research case catalog"
git push
```

如果两台机器各自修改了数据库，保留两套完整副本，选择一套作为基线，在应用中逐项重做另一套改动并复核版本。不要文本合并 SQLite 文件或强制覆盖分支。每次推送变更后的数据库会按整份新文件计入 [Git LFS 存储用量](https://docs.github.com/en/billing/concepts/product-billing/git-lfs)，适合按已确认的算例批次提交。

## 查找与校验

延安六区单微网仿真数据的 2026 年 12 月 9 日交付包位于 `archives/deliverables/2026-12-09-yanan-single-grid/`，原位置为 `output/`。ZIP 和八份展开文件的原路径、现路径及 SHA-256 记录在本地 `archives/organization-20261210/yanan-single-delivery-move.json`。PowerShell 可用 `Get-FileHash -Algorithm SHA256 -LiteralPath <文件路径>` 核对字节摘要。

同日的七份延安单微网参考说明原位于项目根目录，现收录于 `archives/references/2026-12-09-yanan-single-grid/`。文件摘要见 `archives/organization-20261210/yanan-root-reference-move.json`。

Windows 旧批次 `formal-windows-01` 已整体归档到 `archives/runs/yanan-single-optimized/formal-windows-01/`。归档保留两区全天、四区部分覆盖的原状态。移动前后核对了全部 20,664 个文件的摘要。恢复检查使用本地 `archives/organization-20261210/yanan-formal-windows-01-files.json`。

现行版的三批旧运行已从 `results/yanan-single-current/` 迁到 `archives/runs/yanan-single-current/`。保留了首批启动日志、第二批汇总和第三批六区完整结果。旧报告内从 `results/yanan-single-current/20261203T175546Z/` 开始的引用，可在归档目录下使用同一相对路径。33 个文件的原路径、现路径和摘要见 `archives/organization-20261210/yanan-current-run-move.json`。

旧消融、计算质量、执行计费和执行网络的 21 个测试目录已整体迁入 `archives/qa/`，目录名保持一致。清单 `archives/organization-20261210/historical-verification-move-verified.json` 列明类别、旧位置及最终位置，初始清单记录 3784 个文件的 SHA-256。模型验证手册直接引用的旧运行及独立 XML 仍按原路径保留。

另有 8 个历史模型、网络反馈、固定并联元件及组织验证目录归入同一位置。11,699 个文件原摘要记录在 `archives/organization-20261210/historical-installation-archive-plan.json`，实际路径及验证结果见同目录的 `historical-installation-archive-verified.json`。

15 个停用的消融、潮流恢复、协调和网络验收目录也迁入 `archives/qa/`。移动前核对了在用进程和源码引用，移动后重新校验了 16,018 个文件的 SHA-256。原路径、成员摘要和归档核验分别见本地 `historical-qa-followup-plan.json` 和 `historical-qa-followup-verified.json`。

36 组 2026 年 11 月 15 日论文编辑材料迁入 `archives/references/paper-20261115-editorial/`，139 个文件均已核对原始摘要。两组与现行稿件互相链接的资料在原路径登记。批次证据见本地 `paper-editorial-archive-plan.json` 和 `paper-editorial-archive-verified.json`。

客户原件目录及三个单列参考文件共 27 项，摘要见本地 `archives/organization-20261210/customer-source-locations.json`。两份同名的《西交大-资料提供.pdf》摘要不同，均在各自来源路径保留，引用时以具体路径与摘要识别。

受保护目录内的 24 份原件保持原有字节。原件中的 279 处旧位置引用可在本地 `archives/organization-20261210/protected-document-link-audit.json` 按原文件和行号查找，索引列出能核对的路径、原件摘要或历史 Git 提交。其他本地历史文档的旧引用见同目录的 `other-historical-document-link-audit.json`。其中包含按历史提交恢复的山城 2026-09-15 合成配方及其摘要，并保留仍需核定原版本的条目。

从 `archives/organization-20261210/local-archive-catalog.json` 可按旧路径找现位置。目录索引覆盖本地运行、交付、参考资料和验证归档，共 464 条目录或文件定位记录，其中 98 条附有移动验证清单。沙集修复批次仍被在用的对照文档引用，原位置保留并登记。索引说明原地记录的查找路径，字节验收以各批次 SHA-256 清单为准。

`archives/organization-20261210/local-inventory.json` 保存整顿时的本地目录、文件数量、容量和部分源码引用。它是一次时点盘点，保留遇到的重解析点和遍历错误。拟归档的对象还需核查活动进程、绝对路径、未受控文档和运行配置。迁移先记录原路径与目标路径，核对同名对象、成员文件及摘要，移动后从新位置重新核验。恢复时使用对应批次的移动记录和字节摘要，避免覆盖新一轮任务或原始证据。

本地资料与源代码独立交付。项目技术负责人维护目录和恢复过程，资料责任方确认客户原件的访问与保留要求。迁移历史和已验证范围见[迁移记录](../architecture/Migration_Record.md)。

## 备份与恢复演练

| 对象 | 本地维护目标 | 备份频率 |
|---|---|---|
| 客户原件、台账版本和交付包 | 保留每次接收、批准或交付时的原始版本。以 4 小时内恢复一套代表性资料并核对摘要作为演练目标。 | 接收、批准或交付后立即备份。 |
| 需要长期保留的研究运行及审计证据 | 保留每个已归档运行的请求、输入、结果与审计。以 4 小时内从清单定位并恢复一个批次作为演练目标。 | 发布归档时备份，整理或版本迁移前额外备份。 |

自动清理的 Web 工作目录是短期存储。需要保留的运行应在保留期限内进入上述归档。维护人将备份放到经资料责任方批准、权限不宽于原件的独立存储。每次迁移发布前以及每季度选取一个批次演练，并记录所用存储、访问核对、缺失资料、起止时刻和验证结果。生产存储的位置、备份周期和恢复承诺以所在环境批准的运维安排为准。

1. 从归档索引定位原件与摘要清单。确认恢复目标独立于在用目录，核对目标权限和容量。
2. 校验原件字节与清单，再将同批状态、结果和绑定输入复制到恢复目录。Web 结果按状态文件中的任务 ID 建目录，让读取器使用原任务身份。
3. 用受支持的读取器核对关键查询、来源版本、运行状态及结果覆盖。读取会话副本时使用明确的保留策略，避免演练触发历史资料清理。
4. 核对恢复前后所有成员的摘要。记录恢复耗时和失败项。检查通过后由资料责任方决定是否将副本移交到使用环境。

本次在独立 Windows 目录从延安旧批次恢复 30 份文件。现行作业读取器解析六区各 96 点的单微网结果，读取到本地执行及网络校核证据，原件和恢复副本的摘要均匹配。演练使用归档完成后五分钟的注入时钟，完成时间为 1.836 秒。记录位于本地 `archives/organization-20261210/yanan-restore-rehearsal.json`。

整顿开始时的源码及未提交内容保存在本地 `archives/organization-20261210/source-before.zip`。回退演练逐一读取 1,482 份归档成员，核对内部清单及独立起点快照，全部匹配。记录见同目录的 `source-rollback-rehearsal.json`。需要复看旧代码时可先恢复到独立目录，再核对标识和依赖；当前工作区已有并行改动。

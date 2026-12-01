# 现场拓扑、设备与量测的文件化维护说明

本文说明如何通过一份清单加载现场资料，并在指定时刻保持设备输入固定执行 AC 潮流。实现入口是 `oilfield-field`，与原有优化入口并存。

**以后调整已支持的拓扑、线路/变压器参数、设备接入母线、额定参数、测点映射、运行方式或量测，只需修改对应资料文件、更新版本并重新校验封存。** 新设备数学模型、新协议或超出当前求解器能力的网络，仍需要开发代码。真实拓扑图可以作为附件保存，但程序不会自动从图片/PDF 识别一次接线。

仓库示例是明确标记的模拟资料，未声称已经接入山城真实网络。设置 `synthetic=false` 本身不能把示例变为真实资料。

## 1. 文件组织

参考 [统一 SC 文件集生成入口](../../examples/shancheng_dataset/README.md)，先运行 `oilfield-sim generate --output artifacts/unified-sc-001`。以下结构中的 manifest 与量测文件均由同一台账导出：

```text
某一资料版本目录/
├── manifest.json
├── network.json
├── devices.json
├── point_mapping.json
├── operating_modes.json
├── settings.json
├── measurements.csv
└── attachments/              # 可选：原始拓扑图、参数表、确认记录
```

| 角色 role | 内容 | 数量/约束 |
|---|---|---|
| `network` | 网络 ID、基准量、母线、支路、线路、变压器、固定并联元件、开关和资料来源 | 恰好一个；不重复存放运行方式 |
| `devices` | 风/光/储/SVG 独立设备、接入母线、P/Q/S 边界，负荷、计量范围、明确零负荷母线 | 恰好一个 |
| `point_mapping` | 数据源列定义，点号到设备/负荷/母线的映射，P/Q/状态/V、单位、方向与倍率 | 恰好一个 |
| `operating_modes` | 网络 ID、各运行方式的开关/支路状态和分接头、默认方式、选择依据及有效期 | 恰好一个 |
| `settings` | 资料完整/映射/计量确认标志，最大数据年龄和时差，电压/容量/收敛设置 | 恰好一个 |
| `measurements` | CSV 或受既有解析器支持的 XLSX 长表量测 | 至少一个，每个必须被数据源引用 |
| `attachment` | 原始图纸、参数表、签认材料等原件 | 可多个；只归档，不参与自动建模 |

资料不放入 Python 源文件。建议正式资料放在项目外的受控版本目录；脱敏模拟样例可以进入 `examples/`。命令行允许指定项目外清单的绝对路径，但清单里的各文件引用必须是它所在目录内部的相对路径。

## 2. 清单与版本

清单使用 `schema_version: "field-dataset-v1"`，包含以下字段：

| 字段 | 语义 |
|---|---|
| `dataset_id` | 同一套现场/研究资料的稳定标识；所有结构化文档必须相同 |
| `revision` | 整套组合的发布版本；任一引用内容改变都应发布新版本 |
| `source` | 资料来源说明 |
| `synthetic` | 是否模拟资料；必须是 JSON 布尔值 |
| `files` | 文件引用数组：`file_id`、`role`、`path`、`version`、`sha256` |

文件 ID 只允许英文字母、数字、`_`、`-`、`.`，必须以字母或数字开头，最长 80 字符。ID 和相对路径按不区分大小写检查唯一性。路径用 `/`，禁止绝对路径、反斜杠、`..`、空路径段或越出资料目录的符号链接。

结构化文档统一外壳如下；各文件的 `payload` 字段从完整示例复制、按真实资料录入：

```json
{
  "schema_version": "field-document-v1",
  "dataset_id": "your-site",
  "version": "2",
  "synthetic": false,
  "role": "devices",
  "payload": {}
}
```

上例只展示外壳，空 `payload` 不能通过业务校验。文档版本必须等于清单对应 `files[].version`；不同文件可以有不同版本。CSV、XLSX、附件的版本记录在清单中。

`sha256` 是原始文件字节摘要，换行或空格变化也会改变摘要。`check/run` 拒绝缺摘要或摘要不匹配；只有显式 `seal` 可以重算摘要。版本号不能代替内容摘要；程序也不充当历史版本注册中心，团队须保证已发布版本目录不再修改。

生成的 JSON Schema 见 [清单模式](../../contracts/field_dataset/manifest.schema.json) 和 [文档外壳模式](../../contracts/field_dataset/document.schema.json)。外壳模式不涵盖全部电气语义；最终以跨文件校验与既有严格快照解析器的检查为准，不能只通过 JSON Schema 就认为可计算。

## 3. 数据映射要求

`devices.json` 将设备与母线显式关联；2 台风机应分别录入，不能为了方便擅自合并。负荷采用明确的总负荷计量口径和 `scope_members`，避免同时输入总表和分表导致重复统计。确无负荷的母线列入 `zero_load_bus_ids`；缺失量测不能填零。

`point_mapping.json` 的 `sources` 使用 `file_id` 引用清单中 role 为 measurements 的文件；禁止再添加 `path` 形成第二个路径来源。其余源列定义沿用既有 `MeasurementSource` 契约。每个点明确目标类型、目标 ID、数量 P/Q/status/V、单位、倍率、方向及瞬时值语义。

程序会检查设备/负荷母线是否存在、点覆盖是否完整、计量是否重复、数据质量与新鲜度、量测时间偏差及设备投运状态。P/Q 按映射显式归一化，形成逐母线净需求，送入 AC 潮流；不会调用优化器重算设备状态。完整量测格式和电气符号见 [固定时刻现场潮流说明](../Field_Snapshot_Power_Flow.md)。

`operating_modes.json` 是运行方式的唯一权威来源。默认方式可用 `--mode` 覆盖；指定时刻必须落在且只落在该方式一个有效区间中，按左闭右开 `[valid_from, valid_until)` 处理。程序不根据资料文件更新时间猜测运行方式。

## 4. 安装与首次验证

从项目根目录使用已经建立的 Python 环境安装项目：

```powershell
.\.venv\Scripts\python.exe -m pip install -e .
```

无需设置 `PYTHONPATH` 或在代码里修改 `sys.path`。以下命令使用带时区的目标时刻和随仓库提供的模拟资料；如果输出目录已存在，请换一个名称，系统不会覆盖历史结果。

```powershell
.\.venv\Scripts\oilfield-field.exe check `
  --manifest artifacts/unified-sc-001/manifest.json `
  --at "2026-09-15T12:00:00+08:00" --demo `
  --output artifacts/field-check-001

.\.venv\Scripts\oilfield-field.exe run `
  --manifest artifacts/unified-sc-001/manifest.json `
  --at "2026-09-15T12:00:00+08:00" --demo `
  --output artifacts/field-run-001
```

同一入口也可使用 `python -m oilfield_energy.entrypoints.field_dataset`。从仓库外调用时使用清单、输出的绝对路径，内部文件仍相对清单定位。

| 操作 | 是否检查固定摘要 | 是否构造指定运行点 | 是否执行 AC 潮流 |
|---|---|---|---|
| `check` | 是 | 是 | 否 |
| `seal` | 显式重算摘要 | 是 | 否 |
| `run` | 是 | 是 | 是 |

`check/seal` 成功是 `validated`，安全状态仍为 `unknown`。它们不是电网安全验证，也不是资料真实性或验收批准。

## 5. 以后如何更新资料

例如线路参数更正、风机更换母线或新增一批量测：

1. 从最近已发布的资料建立新的工作副本，保留旧目录不动。
2. 修改对应文件；拓扑/设备变化时同步修正必要的设备、点号与运行方式引用。不能只换一张拓扑图而不更新结构化网络。
3. 更新被修改结构化文件的 `version` 和清单相应版本；更新整套 `revision`。未变化文件可以沿用原版本。
4. 明确本次校验时刻及运行方式。保持 `synthetic` 与实际来源一致；未确认的资料不能强行填写确认标志。
5. 显式执行封存，输出一个新目录：

```powershell
.\.venv\Scripts\oilfield-field.exe seal `
  --manifest "D:/field-data/shancheng-draft/manifest.json" `
  --at "2026-09-13T12:00:00+08:00" `
  --output artifacts/shancheng-release-002
```

真实资料不使用 `--demo`；模拟工作副本则必须加 `--demo`。首次起草清单时可省略摘要或置为 null，只有 `seal` 接受这种状态。

6. 检查 `completion.json` 存在，且 `dataset_run.json.status` 为 `validated`。失败包可能也保存了输入归档，不能仅凭存在 `dataset/manifest.json` 就判定发布成功。
7. 使用成功封存输出中的清单运行；原始工作副本不会被命令改写：

```powershell
.\.venv\Scripts\oilfield-field.exe run `
  --manifest artifacts/shancheng-release-002/dataset/manifest.json `
  --at "2026-09-13T12:00:00+08:00" `
  --output artifacts/shancheng-run-002
```

这一步验证的是指定时刻，不能证明文件中其他所有历史时刻都有效。更换时刻仍需重新构造并检查运行点。

## 6. 结果、失败与重放

一次成功计算通常包含：

```text
结果目录/
├── dataset/manifest.json             # 规范化路径和实际摘要，可再次作为输入
├── dataset/files/<file_id>/content.*  # 捕获时的文件字节
├── original_manifest.json            # 原始清单字节
├── request.json                      # 兼容旧固定时刻入口的完整请求
├── snapshot.json
├── power_flow.json
├── buses.csv / branches.csv / system.csv
├── runtime.json                      # 实现摘要、依赖、平台、启动时刻
├── dataset_run.json                  # 业务状态和诊断
└── completion.json                   # 最后发布，各输出文件的摘要
```

具体文件随操作与失败阶段变化：校验操作输出 `validation.json`，没有潮流结果；输入捕获前失败时没有资料副本；计算阶段失败仍保留可用诊断。`runtime.json` 的代码摘要不是代码备份，需要另行保留对应安装包/源码与依赖环境。

| 状态 | 含义 | 退出码 |
|---|---|---|
| `validated` | 指定运行点的资料校验通过，未计算网络安全 | 0 |
| `secure` | 本次 AC 潮流在当前模型与限制下通过 | 0 |
| `violation` | 已完成潮流，存在越限，原始结果保留 | 0 |
| `invalid_input` | 资料缺失/不一致/无效，不能计算可靠状态 | 2 |
| `not_converged` | 潮流不收敛，不能确认安全 | 2 |

退出码 0 只表示操作完成，不能作为群控放行条件。下游必须检查状态、有效性与适用条件；越限不会被自动调度消除。失败原因可能位于 `dataset_run.json` 或求解阶段的 `power_flow.json` 中。

复算时直接将历史结果的 `dataset/manifest.json` 传给 `run`，使用原来的 `--at/--mode/--demo` 与兼容软件环境，并输出新目录。原始资料目录移动、删除或更新都不影响已归档字节。结果目录不是抗篡改存储；下游消费前可按 `completion.json` 校验输出摘要，生产发布应配合只读权限与归档制度。

## 7. 能力范围与维护入口

本次接通的是离线文件集到**固定时刻 AC 潮流**，不会自动把优化调度、所有分钟控制入口或在线遥测服务全部切换到这份清单。既有 `oilfield-opt field-power-flow` 单请求入口保留。支持的网络/相数/运行方式及固定设备 P/Q 模型仍受既有求解器限制；真实资料缺失时不能声称已完成山城现场计算。

代码位置：`modules/measurements` 管捕获规则，`workflows/field_dataset` 管流程与端口，`bootstrap` 管实现接线，`entrypoints` 管命令。详见 [架构决策](../architecture/decisions/0001-field-dataset-files.md) 和 [模块登记](../architecture/modules.toml)。

开发检查（先安装 `pip install -e ".[field-dev]"`）：

```powershell
python -m pytest tests/unit/measurements tests/workflows tests/architecture -q --import-mode=importlib
python -m pyright --project configs/quality/field_dataset_pyright.json --pythonpath .venv/Scripts/python.exe
python -m ruff check --config configs/quality/field_dataset_ruff.toml src/oilfield_energy/modules src/oilfield_energy/workflows src/oilfield_energy/bootstrap src/oilfield_energy/entrypoints src/oilfield_energy/__init__.py tests/unit/measurements tests/workflows tests/architecture tools/export_field_dataset_schemas.py
python tools/export_field_dataset_schemas.py --output contracts/field_dataset
```

生成模式后必须再次运行架构测试核对一致性。修改求解接线还必须运行既有固定状态、现场快照和全项目回归测试，并测试实际安装包。当前仓库未接入远程 CI，本地检查通过不等于托管平台已经配置了强制合并门禁。

# 延安六区集群取电试验

本目录按 [goal.md](../../docs/goal.md) 独立试验，不写入正式算例、仿真服务、现行控制器或第三方仓库。结论见[阶段报告](REPORT.md)，开源取舍见[调研记录](SOURCES.md)。当前研究日为北京时间 2025-09-01。网络与装机来自项目算例，曲线含合成部分，不能当作现场实测验收。

## 复跑要求

从仓库根目录运行。主环境使用本项目锁定的 Python 3.12、NumPy、SciPy 和 PySCIPOpt。现成的 `.venv` 可直接使用。需要原机只读算例库 `artifacts/research-versions/cases.sqlite3`，以及 `archives/runs/yanan-single-current/20261203T175546Z` 六个子目录中的 frozen-input.json、result.json。集群版本为 dfe1f4c1b37a379ef651ad9bbe1828063940d629bbf9b5def0764b1697facd76。若更换机器，应按项目权限迁移这些内部资料，禁止用单网结果直接代替集群基准。

每个基准约数分钟。参数 workers 是进程数。每一组种子在各方案中保持一致。文件写入 `artifacts/cluster-energy/<seed>-1440`，同参数重跑会刷新本实验目录中对应的派生记录。先完成基准再启动相同种子的比较。

```powershell
$py = '.\.venv\Scripts\python.exe'
foreach ($seed in 20261110, 20261111) {
    & $py -B -m experiments.cluster_energy.baseline --seed $seed --workers 3
    & $py -B -m experiments.cluster_energy.bounds --seed $seed
    & $py -B -m experiments.cluster_energy.cuts --seed $seed
    & $py -B -m experiments.cluster_energy.headroom --seed $seed
    & $py -B -m experiments.cluster_energy.flex --seed $seed
    & $py -B -m experiments.cluster_energy.trial --mode knots --seed $seed --stride 1 --iterations 6
    foreach ($mode in 'dynamic', 'protected') {
        & $py -B -m experiments.cluster_energy.trial --mode $mode --seed $seed --stride 1 --reserve .025 --iterations 6
    }
    foreach ($mode in 'early', 'nativecap') {
        & $py -B -m experiments.cluster_energy.trial --mode $mode --seed $seed --stride 1 --reserve .025 --iterations 6 --workers 4
    }
}
& $py -B -m experiments.cluster_energy.audit
& $py -B -m experiments.cluster_energy.synthetic
$where = Join-Path 'artifacts/cluster-energy' ('test-'+[guid]::NewGuid().ToString('N'))
& $py -B -m pytest experiments/cluster_energy/test_cluster_energy.py tests/workflows/test_local_operation.py tests/numerical/test_economic_headroom_screen.py -q --basetemp $where
```

其余筛查使用以下命令。60 秒稀疏取样仅供排序，完整比较用 1 秒。短窗仅核对局部现象，未独立匹配窗口起止电量，不计算独立收益。

```powershell
foreach ($mode in 'idle','e5','e15','e30','c15') {
    & $py -B -m experiments.cluster_energy.trial --mode $mode --stride 60
}
& $py -B -m experiments.cluster_energy.trial --mode e15 --stride 1 --start 720 --stop 750
& $py -B -m experiments.cluster_energy.trial --mode e30 --stride 1
& $py -B -m experiments.cluster_energy.trial --mode feedback --stride 1 --reserve .025 --iterations 6
$regions = Get-ChildItem archives/runs/yanan-single-current/20261203T175546Z -Directory | Select-Object -ExpandProperty FullName
& $py -B -m experiments.optimization_goal.screen_native_headroom @regions --output artifacts/cluster-energy/independent-new.json
```

最后一项是六个单网归档的交叉检查。该工具拒绝覆盖已有输出。独立的 oemof 试验使用另外的 Python 环境。已安装时仅执行最后一条。

```powershell
uv venv --python 3.12 tmp/cluster-solph
uv pip install --python tmp/cluster-solph/Scripts/python.exe -r experiments/cluster_energy/solph-requirements.txt
.\tmp\cluster-solph\Scripts\python.exe -B experiments/cluster_energy/solph_probe.py
```

## 数据契约

- `baseline.py` 读取冻结成员摘要，调用项目原有 `prepare_local_region(cluster=True)` 和逐分钟 `RegionalOperation.minute`。天内各区相互独立，按相同秒标合并复核总 P、Q 和功率因数。项目基准按 15 分钟光伏历史受电变化、风险计数和恢复等待调整，风机跟随可用量，储能遵从原日表和 SOC，SVG 采用原测点。未修改任一控制参数。
- 每区 NPZ 保存 86,400 行 `load`、`q`、`available`、`pq`，分别对应逐节点有功、无功、逐设备可用量和区域 PCC 的有功无功。功率单位 MW、Mvar。时间为左端秒。非风光列可能有设备额定值，不能计入可再生能源。基准 JSON 另存输入、分钟记录及二进制摘要。原始数据留在本机。
- `bounds.py` 和 `cuts.py` 才能使用未来实际可用量做乐观估计。前者按 15 分钟建立弃电可行、无网损、独立储能功率及库存的线性松弛，用原项目有理数对偶核算。线性变功率的秒左端偏差每台每段按额定 MW 乘一秒计入。后者按独立时间段累计刚性负荷减风光，每段都允许储能从满电放至下限，效率取一，且不要求各段之间实际能补满。按每个时间段再扣两秒额定放电量余量。选择不重叠区间求和，输入负荷向下、可用量向上取整为 10⁻⁹ MW。整数和除以 3.6×10¹² 得 MWh。
- `schedule.py` 比较储能待机、不同长度梯形功率与费用导向。每个块的功率起止为零，电量跨块传递。`reserve.py` 用分线受电空间和公布的负荷、风光预报构造 15 分钟端点，加入负荷及出力波动裕量、支路容量余量、功率斜率和逐台能量约束。第二次求解固定充放电方向，跨零前先回零，避免同时充放电。所有日末电量对齐现行版。
- `ac.py` 对每批样本执行带变比、并联补偿和双端容量检查的交流前推回代，每批首、中、末点与正式点潮流核对。每轮 SVG 用本馈线无功误差分配修正。高变比馈线额外保留受电空间，电压接近上限时减少容性补偿。`knots` 使用瞬时点反馈，用于研究设备响应代价。
- `dynamic.py` 对全部设备调用项目 `execute_tube_command`，一分钟一条指令，状态按项目线性过渡采样。初始有功按第零秒风光可用量、储能零功率，初始无功取原设备起始值。控制器仅利用公开预报和第零秒测量。`feedback.py` 对风光单独换用项目 15 秒段响应和对应爬坡，储能和 SVG 继续沿用分钟轨迹。每 30 秒后半段仅使用截至下发前 2 秒的两个样本，按当前仿真的插值性质计算可用量下界。无该扰动模型保证的现场系统不可套用此外推。
- `trial-*.json` 文件名包含模式、种子、起止分钟、采样秒、受电裕量 MW 和无功迭代次数。结果含 `summary` 与 `regions`。费用含正向取电费和双向储能吞吐费，不增加跨区交易。各区累计正向取电后求和，再与同输入基准相除。区域根进线与登记站端分别统计。对同端并联支路按台账份额分开累计，开路不虚构零值。未计量到任何交换的站端不判达标。
- `synthetic.py` 给出三个自建两母线区域、三种日照水平，原控制器和两兆瓦时电池日表保持不变。全部输入存放在 `artifacts/cluster-energy/synthetic`。实际工作需要另行提供现场同日负荷、可用风光和初态，当前不能从净交换量倒推出完整可用量。

## 补充复核

- `early` 使用 6 秒和 24 秒两段，第二段下发时仅读取本周期第 3、4 秒量测。单进线且区域功率因数门槛至少 0.95 时把基础受电裕量提高至 0.045 MW。文件名仍标命令行传入的 0.025，下发路径按实际裕量保存。
- `nativecap` 使用相同的基础裕量规则。风电跟随可用功率，光伏按各馈线当分钟限额比例分配。用负荷下包络减风电上包络、储能和裕量，取两端较小值，负值置零。使用 `*-response-*.npz` 内的储能、无功列和 `*-localcaps-*.npz` 中的分线限额。风光有功以本地跟随方式替代该分钟文件中的风光有功列。该模式与现行模型一致地假设就地跟随，不承诺设备能瞬时达到指令。
- `audit.py` 在两组基准、上界和 nativecap 齐备后，从保存的限额和状态重算全天潮流、库存、取电费及电量差。相同数值的重新运行也会改变基准计时与文件摘要，重跑基准后要同步重跑上界和候选。使用现存基准继续比较可跳过生成步骤。
- `headroom.py` 与 `flex.py` 仅做离线条件分析，与上界一样可读取全日实现值。前者分别改变效率、容量及流动范围，后者在每个区域、从零点起固定分块内保持负荷总量不变。输出中 max 表示允许每时段负荷在原值 0 至 2 倍内调整后的最小购电量，fraction 表示达标所需最小统一相对调节上限，moved 表示达标所需最小单向移出量。三个问题独立求解，只有最后一个优化移出总量。各情形均不修改原始设备与负荷。

验收时必须检查所有未通过项。候选数值结果不能单独用作投运许可，保护策略、测量误差、执行延迟、通信故障和连续区间还需要专门验证。

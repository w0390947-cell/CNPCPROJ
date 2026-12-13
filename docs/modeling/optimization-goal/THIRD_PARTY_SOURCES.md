# 第三方实现与试验数据

本表补充[研究来源](RESEARCH_REFERENCES.md)中已有的求解器、交流计算和标准引用。气象计算依赖仅用于生成独立试验输入，装在 tmp/optimization-goal/weather-v43，未替换项目依赖或原始数据。

| 来源 | 版本和用途 | 范围与追溯 |
| --- | --- | --- |
| [NASA POWER Hourly API](https://power.larc.nasa.gov/docs/services/api/temporal/hourly/) | API v2.10.5，头部标明 MERRA2、SYN1DEG、POWER | 延安市级格点 109.5°E、36.6°N，2024 年 1、4、7、10 月各 14–16 日 UTC。参数 WS50M、ALLSKY_SFC_SW_DWN、T2M。感谢 NASA Langley Research Center POWER Project 提供公开数据。原始数据和散列见 power-yanan-*.json 及对应 *.case.manifest.json。 |
| [pvlib-python](https://github.com/pvlib/pvlib-python/tree/v0.13.1) | 0.13.1，Faiman 温度与 PVWatts 直流出力 | 假设水平面、温度系数 −0.004/°C、96% 变流效率。 |
| [windpowerlib](https://github.com/wind-python/windpowerlib) | 0.2.2，power_curve 和随包 OEDB 参考功率曲线 | AD116/5000 归一化到各机组额定容量，90 m 参考高度。参考表 SHA-256 写入每份清单。实机功率曲线待现场确认。 |

复现用 `uv pip install --python .venv/Scripts/python.exe --target tmp/optimization-goal/weather-v43 --only-binary :all: pvlib==0.13.1 windpowerlib==0.2.2 pandas==2.3.3 numpy==2.3.4`。调用在 experiments/optimization_goal/seasonal_supply.py。运行求解及计量时撤去该依赖目录。原包的许可证、数据条款和署名以随包文件及来源发布页为准。

### 离散交换功率组合检索

复用项目环境已有的 [SciPy cKDTree](https://github.com/scipy/scipy/blob/main/scipy/spatial/_ckdtree.pyx)，本机 scipy 1.18.1。版权为 2001–2002 Enthought, Inc. 及 2003 起 SciPy Developers，BSD 三条款，完整分发声明保留于 .venv/Lib/site-packages/scipy-1.18.1.dist-info/LICENSE.txt，SHA256 f0f5c56b298ec9795df1199edc328a987242716d14a1bde6813112e22dc15f99。只调用已安装库。

# 启动与部署

**首次克隆前请安装 [Git LFS](https://git-lfs.com/) 并运行 `git lfs install`。** 算例数据库随仓库发布。已克隆且本地没有算例修改时，可在仓库根目录运行 `git lfs pull`。若旧工作区已有本地算例，请先停服并备份整个 `artifacts/research-versions/`，避免更新时覆盖原先被忽略的文件。详见[算例库同步与恢复](docs/runbooks/Local_Project_Archives.md#算例库同步与恢复)。

延安六区单微网优化的 Windows 和 Ubuntu 批量入口见 [正式实验运行说明](docs/modeling/yanan-optimized-batch.md)。

## 工程规范与迁移

代码组织以 [ENG-ARCH-001 2.0.0](docs3/Code_Organization_Standard.md) 为准。公开边界登记在 [modules.toml](docs/architecture/modules.toml)，现有架构差距登记在[基线清单](docs/architecture/debt-baseline.toml)。

工作流、数据边界和术语见[系统上下文](docs/architecture/System_Context.md)。

工程整顿的阶段、退出条件和已验收批次见[迁移计划](docs/architecture/Migration_Plan.md)与[迁移记录](docs/architecture/Migration_Record.md)。

本地资料、交付包和历史结果的位置及完整性校验见[归档手册](docs/runbooks/Local_Project_Archives.md)。

环境支持、CI 命令与候选验证见[构建和验证手册](docs/runbooks/Build_and_Verification.md)。

开发时可运行 `python -m tools.check_architecture` 检查新增静态差距；原始差距和精确存量分别报告。静态门禁通过不代表全项目或现场能力已全面合规。共享设备响应与能量核算见[现行模型说明](docs/modeling/Shared_Device_Model.md)。

## 设备主模型与历史结果

离线公平对照的新合同、四种共同有限路径库方法、分层候选接入及实施边界见[公平基线实现说明](docs/modeling/Fair_Baseline_Implementation.md)。`python -m oilfield_energy.entrypoints.baseline_inputs`准备输入，`python -m oilfield_energy.entrypoints.baseline_study`运行并回放；已接入真实求解器，尚未完成全部论文实验，不能将小规模贯通输出作为方法排名。

专利一和专利二的正式同步仿真共用 `cluster-device-v1`：先按滞后关系计算执行周期末的 P/Q，再规定周期内沿初末功率线性过渡。储能分别以固定充、放电效率沿该轨迹积分，换向时分开计算充电与放电电量，并校核功率过零处的周期内能量极值。即使响应系数为 1，初末功率不同时也存在过渡电量；停机过程不能按零电量处理。

单微网现行联合规划模型为 `single-pq-planning-v4`。默认 SCIP 路径用同一套分钟 P/Q 约束构造经济参考和滚动计划，并逐套计算储能过渡及保持段的电量。计划见证与分钟执行证据分别记录。集群粗计划的可达性版本为 `storage-reachability-v2`，计入首个执行子步的线性过渡及其后的保持。凸协调和线性规划仍是参考松弛，以正负功率梯形近似跨零段。

能量恢复指令计及随后功率归零的电量，只有停止后的能量与原任务期限、区间相容时才保留任务保证。未获认证仍表示构造未获证明，不表示物理问题无解。PCC 目标、SOC 边界、备用期限与安全限额不因模型统一而放宽。

自由换向时的精确积分通过附加非凸二次约束交给 SCIP 求解；启用这些轨迹约束的物理问题不能再概括为纯 MISOCP。求解器名称、求解时间、可行性与最优性应分别报告；增加模型精度不代表经济最优性已经得到证明。

旧单微网结果可按其原版本读取；旧设备模型及旧规划证据不能用新执行器重新认证。不要通过修改版本字段将历史轨迹重新标为当前证据。现场有界异步接口中独立声明并验证的硬件响应条件，仍须由对应时间认证校核；一分钟模型的响应系数不能证明这些现场条件。

## 1. 环境准备

- Python：使用 3.12 执行以下命令。
- Node.js：22.13.0 或更高版本，并安装随附的 npm。
- Windows 使用 PowerShell；Linux 以下以 Ubuntu 24.04、Bash 和 systemd 为例。
- 首次安装依赖需要联网。请在目标机器重新安装依赖，不要复制其他系统的 `.venv`、`node_modules` 或构建产物。
- 上传源码时保留 `web/frontend/.openai/hosting.json`、`web/frontend/package-lock.json` 和 `src/oilfield_energy/bootstrap/assets/`，避免漏传隐藏目录及运行数据。

以下 Windows 路径 `C:\path\to\CNPCPROJ`、Linux 路径 `/srv/cnpcproj`、部署账户 `deploy`、IP 和域名均需按实际环境替换。除明确切换目录的步骤外，命令在项目根目录执行。

## 2. Windows 本机启动

### 2.1 首次安装

安装 Python 和 Node.js 后，打开 PowerShell：

```powershell
Set-Location 'C:\path\to\CNPCPROJ'
py -3.12 --version
node --version
npm.cmd --version

py -3.12 -m pip install --user uv==0.10.8
py -3.12 -m uv lock --check
py -3.12 -m uv sync --locked --python 3.12
py -3.12 -m uv pip check
.\.venv\Scripts\python.exe -m tools.verify_research_catalog

Set-Location '.\web\frontend'
npm.cmd ci --include=dev
```

没有 `py` 启动器时，可将 `py -3.12` 替换为已安装的 Python 3.12 命令，例如 `python`。以下步骤直接调用虚拟环境中的程序，无需激活环境或修改 PowerShell 执行策略。

### 2.2 启动后端

在第一个 PowerShell 窗口执行，并保持窗口开启：

```powershell
Set-Location 'C:\path\to\CNPCPROJ'
& '.\.venv\Scripts\oilfield-web.exe'
```

仿真 API 监听 `127.0.0.1:8000`。内置算例可直接从 Web 目录选择。设备 P/Q 调试可在算例的「事件编排」中设置「设备 P/Q 指令」，并从本次仿真的「仿真过程」查看响应。

### 2.3 启动前端

另开一个 PowerShell 窗口：

```powershell
Set-Location 'C:\path\to\CNPCPROJ\web\frontend'
$env:NEXT_PUBLIC_API_BASE_URL = 'http://127.0.0.1:8000'
npm.cmd run dev -- --hostname 127.0.0.1 --port 3000
```

浏览器访问 `http://127.0.0.1:3000`。

### 2.4 检查与停止

在第三个 PowerShell 窗口检查后端：

```powershell
Invoke-RestMethod 'http://127.0.0.1:8000/api/health'
```

按以下顺序确认启动成功：

1. 健康检查返回 `status: ok`，且 `solvers` 包含 `SCIP`。
2. 访问 `http://127.0.0.1:3000`，确认页面加载正常、后端服务在线。
3. 在“单微网优化”确认可选择算例、配置并运行。从“运行记录”打开已完成任务，核对执行回放。
4. 开展自建算例实验时，点击左侧“编辑研发算例”，或从业务页面的同名快捷入口进入。可修改接线和设备、上传预测曲线、冻结版本并核对后端运行结果。

后端接口文档地址为 `http://127.0.0.1:8000/docs`。Web 算例使用保存的仿真时域。独立单微网快速接口 `/api/simulations/quick` 使用内置算例的 15 分钟时段，`steps: 4` 对应一小时。命令 `oilfield-opt run --steps 4` 的单微网部分也使用这段时域，并在 `single_result.json` 保存结果及质量报告。该命令的集群部分仍以 `--steps` 指定全天采样点数。

独立设备调试已退役，旧页面和设备接口随新版下线。已有遥测日志仍位于 `artifacts/system-demo-live/`，可作为历史归档读取。

停止时，在前后端各自的窗口按 `Ctrl+C`。以后启动只需重复 2.2 和 2.3；依赖变化时重新执行安装命令。

### 在新工作站复现新寨全天优化输入

[新寨单微网输入](configs/cases/xinzhai-day.json)包含设备、网络、合成负荷及风光可用功率等完整规划输入。仿真日从北京时间 2025-09-01 00:00 开始，全天共 96 个 15 分钟时段。在工作站本机启动后端后，从仓库根目录将文件导入空白算例库。

Windows PowerShell：

```powershell
Invoke-RestMethod -Method Post -ContentType 'application/json' -InFile 'configs/cases/xinzhai-day.json' -Uri 'http://127.0.0.1:8000/api/research/cases/c314d4549d605e0fa296632ae3854c1e'
```

Ubuntu：

```bash
curl --fail-with-body -H 'Content-Type: application/json' --data-binary @configs/cases/xinzhai-day.json \
  http://127.0.0.1:8000/api/research/cases/c314d4549d605e0fa296632ae3854c1e
```

返回的 `input_sha256` 应为 `0bf2efaad46ff0cab55c957c3e1456f3d17328d06ebf902d8e4d6f45ff9e0279`。核对后，在工作站本机打开 Web 的“单微网优化”，选择“新寨单微网”。导入只保存输入，运行仿真需在页面另行启动。

## 3. Linux 服务器部署

按以下步骤部署为同域访问：网页和 `/api/` 共用服务器 IP 或域名，由 Nginx 转发。前后端分别绑定服务器本机的 3000、8000 端口；客户端访问 Nginx 的 80 或 443 端口。

### 3.1 安装环境与依赖

准备一个具有 sudo 权限的普通部署账户，以下以 `deploy` 为例。使用该账户登录并安装系统依赖。另行安装满足版本要求的 Node.js，记录其绝对路径供 systemd 使用。安装 uv 0.10.8 并将其加入 `PATH`。[uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/)

```bash
sudo apt update
sudo apt install -y python3.12 python3.12-venv nginx curl git-lfs
git lfs install
python3.12 --version
node --version
npm --version
uv --version
command -v node

sudo install -d -o deploy -g deploy /srv/cnpcproj
```

将完整源码上传或检出到 `/srv/cnpcproj`，确保部署账户拥有该目录的读写权限，然后安装依赖：

```bash
cd /srv/cnpcproj
uv lock --check
uv sync --locked --python 3.12
uv pip check
.venv/bin/python -m tools.verify_research_catalog

cd web/frontend
npm ci --include=dev
```

保留 `--include=dev`，构建所需的 Vite 和插件也在开发依赖中。运行账户需要能够写入项目下的 `artifacts/` 和 `results/`；网页任务结果位于 `results/web_sessions/`。

### 3.2 配置 Linux 自托管构建

在**服务器部署副本**中切换为 [vinext 的 Node.js standalone 构建](https://github.com/cloudflare/vinext#cli-reference)。本节使用 `node dist/standalone/server.js` 启动；仓库的 `npm start` 执行 Wrangler 本地预览，不用于本节部署。

在 `/srv/cnpcproj/web/frontend` 中先备份配置：

```bash
cp -n vite.config.ts vite.config.ts.bak
cp -n next.config.ts next.config.ts.bak
```

将该副本的 `vite.config.ts` 替换为：

```typescript
import tailwindcss from '@tailwindcss/postcss';
import vinext from 'vinext';
import { defineConfig } from 'vite';

export default defineConfig({
  css: { postcss: { plugins: [tailwindcss()] } },
  plugins: [vinext()],
});
```

将该副本的 `next.config.ts` 替换为：

```typescript
export default { output: 'standalone' };
```

选择用户最终访问的地址，在**构建前**设置 API 地址。以下二选一，IP 或域名需替换为实际值：

```bash
# 局域网：访问 http://192.168.1.100
export NEXT_PUBLIC_API_BASE_URL='http://192.168.1.100'

# 公网：改用最终 HTTPS 域名
# export NEXT_PUBLIC_API_BASE_URL='https://energy.example.com'

npm run build
test -f dist/standalone/server.js
```

确认构建成功并生成 `dist/standalone/server.js` 后，再配置后台服务；构建失败时不要启动旧产物。

地址必须包含 `http://` 或 `https://`，不带末尾 `/`，也不附加 `/api`。它会写入浏览器脚本，不能填写服务器的 `127.0.0.1`，也不能留空或使用相对路径，因为 WebSocket 连接需要完整 URL。换域名、IP、端口或切换 HTTPS 后，都要重新构建。

### 3.3 配置后台服务

创建 `/etc/systemd/system/cnpc-api.service`，写入：

```ini
[Unit]
Description=CNPC simulation API
After=network.target

[Service]
Type=simple
User=deploy
Group=deploy
WorkingDirectory=/srv/cnpcproj
Environment=PYTHONUNBUFFERED=1
Environment=MPLBACKEND=Agg
ExecStart=/srv/cnpcproj/.venv/bin/oilfield-web
Restart=on-failure
RestartSec=5
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
```

使用 `oilfield-web` 启动，并只运行一个后端实例。不要替换为 `uvicorn oilfield_energy.web_api:app`，该方式不会装配设备模拟服务；不要为后端增加多个 worker。

创建 `/etc/systemd/system/cnpc-frontend.service`，写入：

```ini
[Unit]
Description=CNPC Web frontend
After=network.target cnpc-api.service

[Service]
Type=simple
User=deploy
Group=deploy
WorkingDirectory=/srv/cnpcproj/web/frontend
Environment=NODE_ENV=production
Environment=HOST=127.0.0.1
Environment=PORT=3000
ExecStart=/usr/bin/node /srv/cnpcproj/web/frontend/dist/standalone/server.js
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

将 `/usr/bin/node` 换成 3.1 中 `command -v node` 返回的实际路径。systemd 不会自动加载交互式 Shell 中的 Node.js 版本管理器。
前端绑定地址使用 `HOST`，不要替换成 `HOSTNAME`。

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now cnpc-api cnpc-frontend
sudo systemctl status cnpc-api cnpc-frontend --no-pager
curl --fail http://127.0.0.1:8000/api/health
curl --fail -I http://127.0.0.1:3000
```

### 3.4 配置局域网访问

创建 `/etc/nginx/sites-available/cnpcproj`，将 `server_name` 换成服务器 IP；公网部署则填写实际域名。

```nginx
map $http_upgrade $cnpc_connection_upgrade {
    default upgrade;
    ''      close;
}

server {
    listen 80;
    listen [::]:80;
    server_name 192.168.1.100;

    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $cnpc_connection_upgrade;
        proxy_read_timeout 3600s;
        proxy_buffering off;
    }

    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

`/api/` 的 `proxy_pass` 后不添加 `/`，以保留接口路径；`Upgrade` 和 `Connection` 用于 [Nginx WebSocket 转发](https://nginx.org/en/docs/http/websocket.html)。网页与接口同域访问，无需扩大后端跨域白名单。

```bash
sudo ln -s /etc/nginx/sites-available/cnpcproj /etc/nginx/sites-enabled/cnpcproj
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
```

符号链接只需创建一次。若启用了主机防火墙，允许局域网客户端访问 TCP 80；后端 8000 和前端 3000 保持仅本机可访问。在另一台电脑检查：

```bash
curl --fail http://192.168.1.100/api/health
```

访问 `http://192.168.1.100`，按 2.4 检查页面和任务结果。需要检查实时推送时，在浏览器开发者工具的网络面板查看 `/api/simulations/.../stream`，确认 WebSocket 握手返回 `101` 并持续收到状态。

### 3.5 配置公网域名与 HTTPS

1. 将域名解析到服务器公网 IP；若配置 AAAA 记录，IPv6 也必须可达。需要路由器端口映射时，将 TCP 80、443 转发到服务器。
2. 将 Nginx 的 `server_name` 改为实际域名，执行 `sudo nginx -t` 和 `sudo systemctl reload nginx`。确认云安全组和主机防火墙允许 TCP 80、443。
3. 按 3.2 将 API 地址设为最终的 `https://` 域名，重新构建后执行 `sudo systemctl restart cnpc-frontend`。
4. 配置访问认证和证书，再通过最终域名验证访问。

当前服务没有内置登录认证。公网入口可在 Nginx 增加 HTTP Basic 认证，保护网页和全部 API：

```bash
sudo apt install -y apache2-utils certbot python3-certbot-nginx
sudo htpasswd -c /etc/nginx/cnpcproj.htpasswd operator
sudo chown root:www-data /etc/nginx/cnpcproj.htpasswd
sudo chmod 640 /etc/nginx/cnpcproj.htpasswd
```

密码由终端提示输入；以后新增账户时去掉 `-c`，避免覆盖原文件。在 Nginx 的 `server` 块中、两个 `location` 块之外增加：

```nginx
auth_basic "CNPC";
auth_basic_user_file /etc/nginx/cnpcproj.htpasswd;
```

申请证书并启用 HTTP 跳转 HTTPS：

```bash
sudo nginx -t
sudo systemctl reload nginx
sudo certbot --nginx -d energy.example.com --redirect
sudo certbot renew --dry-run
```

按提示完成证书申请，确认 Certbot 的续期定时任务已启用。也可使用已有证书；[Certbot 的 Nginx 配置说明](https://certbot.eff.org/instructions?ws=nginx&os=pip)提供了申请和续期检查步骤。启用 HTTPS 后再在浏览器输入登录凭据。

在客户端验证，`curl` 会提示输入密码：

```bash
curl --fail -u operator https://energy.example.com/api/health
```

打开 `https://energy.example.com`，按 2.4 检查页面和任务结果，并确认 WebSocket 使用 `wss://` 地址且握手成功。

### 3.6 更新、日志与停止

更新前等待运行中的仿真结束，然后停止服务：

```bash
sudo systemctl stop cnpc-frontend cnpc-api
```

服务停止后，备份需要保留的 `artifacts/`、`results/`、服务器构建配置及 Nginx 配置。

更新源码后，保留或重新应用 3.2 的自托管配置，再执行：

```bash
cd /srv/cnpcproj
uv lock --check
uv sync --locked --python 3.12
uv pip check
.venv/bin/python -m tools.verify_research_catalog

cd web/frontend
npm ci --include=dev
export NEXT_PUBLIC_API_BASE_URL='https://energy.example.com'
npm run build
test -f dist/standalone/server.js
```

确认安装及构建成功后，启动服务：

```bash
sudo systemctl start cnpc-api cnpc-frontend
```

局域网部署应将 API 地址换回实际的 `http://服务器IP`。启动成功后重新执行健康检查和网页验证。

```bash
# 查看日志；Ctrl+C 退出日志跟踪，不会停止服务
sudo journalctl -u cnpc-api -u cnpc-frontend -n 100 -f

# 停止应用服务
sudo systemctl stop cnpc-frontend cnpc-api

# 如需取消开机自启
sudo systemctl disable cnpc-frontend cnpc-api
```

## 4. 命令行启动（可选）

命令行计算只需安装 Python 依赖，无需启动 Web 服务或安装前端依赖。以下命令从项目根目录执行，按需要选择。

### 4.1 Windows PowerShell

```powershell
# 查看全部命令和参数
& '.\.venv\Scripts\python.exe' run_model.py --help

# 默认完整运行，包含单微电网和集群计算，全天 96 个计划点
& '.\.venv\Scripts\python.exe' run_model.py --steps 96 --output results/run-001

# 多层级滚动控制（每次使用新的输出目录）
& '.\.venv\Scripts\python.exe' run_model.py cluster --output results/cluster-001

```

### 4.2 Linux Bash

```bash
.venv/bin/python run_model.py --help
.venv/bin/python run_model.py --steps 96 --output results/run-001
.venv/bin/python run_model.py cluster --output results/cluster-001
```

`oilfield-opt` 与 `run_model.py` 使用相同入口。计算完成后，以终端显示的结果路径为准。完整模拟耗时较长，保持进程运行，勿将启动成功当作计算完成。

重新执行默认完整运行或集群运行时，更换 `--output`，不要复用已存在的研究输出目录。其他输入选项通过 `--help` 查看。

独立光伏群控功能已移除。正式协同优化仍使用[动态规划安全阈值](docs/modeling/Planning_Security_Thresholds.md)，接口变更与旧结果迁移见 [ADR 0060](docs/architecture/decisions/0060-retire-standalone-pv-group-control.md)。

# SuperTrainer 跑训助手（RunTrainer）

Windows 桌面跑步训练助手：接入佳明（Garmin）/ 高驰（COROS）手表数据，基于杰克·丹尼尔斯 VDOT 体系自动生成周期化课表，融合挪威双乳酸阈值等前沿方法，由 AI 担任每日教练。

## 功能

- **多数据源（设置页切换）**：
  - **佳明官方 Personal API**（2026-10-21 开放）：在 Garmin Connect 网页「设置 → Personal API」自助创建只读 Key 粘贴进应用，应用用 `ApiKey → 24h Bearer Token` 换取访问；支持中国区（`personal.connectapi.garmin.cn`）/ 国际区。读取活动列表、活动详情（官方 FIT 下载 → 逐点采样/圈）、日汇总/睡眠/HRV 健康数据
  - **佳明账号密码**（兼容旧方式，garminconnect 非官方库）
  - **高驰 COROS 官方 MCP**：OAuth 2.0 浏览器授权（本地回环回调 + PKCE），自动刷新令牌；读取跑步活动、圈数据、FIT 采样、睡眠/HRV/静息心率/压力
- **课表引擎**：确定性规则生成（E/M/T/I/R/LR + 阈值/间歇/重复跑轮换），VDOT 配速表驱动，周期化（基础→早期→过渡→最终→减量），周跑量渐进 + 每 4 周 down week，容量上限护栏
- **一天两练**：可选每周 N 天二练（T 日按挪威双阈值法拆成一天两练——上午 LT1 巡航阈 ≈84%VDOT + 下午 LT2 乳酸阈 ≈88%VDOT，形态按文献菜单轮换、按跑力缩量、间隔 ≥6 小时；或强度课 + 傍晚放松跑）；**职业双练模式**效仿职业运动员——休息日轻松跑单练、其余每天两练，减量/比赛周自动恢复常规
- **力量课穿插**：每周 0–2 次力量课安排在轻松填充日（不占跑量、不进减量周）
- **AI 教练**：服务商可插拔——DeepSeek（付费）/ 智谱 GLM（免费）/ Ollama（本地离线）/ **自定义 OpenAI 兼容接口**（Base URL、模型名、API Key 都在设置页内部填写，Key 只存 Windows 凭据管理器）。每日按睡眠/HRV/静息心率/压力给出建议（keep/modify/decrease/rest/add_easy），护栏校验 + 用户批准双保险；聊天式问答
- **教练按需读运动数据**：问到指定时间段（「11 月跑了多少」「上周三那次跑」「最近 30 天睡眠」「总共跑了多少」）时，从本地数据库精确查出汇总 + 逐次明细 + 健康均值，作为数据块注入提示词——数字不靠模型回忆
- **教练实时读数据源接口**：问题涉及「最新 / 刚跑 / 同步 / 手表 / 佳明 / 高驰」时，经当前数据源适配器轻量读取最近 48 小时活动 + 2 天健康后再作答（60 秒冷却；失败自动降级为本地库数据）
- **智能训练识别（不再按跑量硬配课表）**：先独立识别每次跑步的真实类型（间歇 / 重复 / 阈值 / 稳态 / 轻松 / 恢复 / 长距离），再按「类型相容 + 距离匹配」与计划课配对；类型不符不算完成，未匹配的跑步如实标为计划外训练。用于日历/仪表盘完成标记、计划进度、课表-活动关联、能力评估与教练上下文
- **课表自适应（自动提议 + 人工批准）**：每次同步后由本地规则引擎按今日决策（睡眠/HRV/静息心率/负荷/连续训练/相邻强度/实际训练识别）自动生成未来几天的课表调整建议（降为轻松/恢复跑、减量等），全部为待处理，必须在教练页点「批准并应用到课表」才生效；也可一键让 AI 教练重新评估
- **能力预估**：综合近期比赛/手表 VO2max/间歇能力/配速-心率趋势（同配速心率下降 = 有氧进步），可自动微调课表 VDOT
- **手表同步**：活动（含分段结构）+ 睡眠/HRV/压力/身体电量，365 天回填分批断点续传，每 5 分钟自动同步
- **手动导入**：FIT 文件（fitparse）/ CSV 模板，去重归档
- 日历按训练类型着色 + 完成状态；配速-心率对照趋势图；健康数据图表；黑红暗色主题

## 技术栈

Python 3.12+ · pywebview(Edge WebView2) · 原生 ES Modules + Alpine.js + ECharts 5（全本地无 CDN）· SQLite(WAL) · 佳明官方 Personal API / garminconnect（非官方，兼容）/ 高驰官方 MCP（OAuth 2.0）· OpenAI 兼容多服务商（DeepSeek / 智谱 / Ollama / 自定义）

## 目录结构

```
src/runtrainer/
├─ app.py / config.py        # webview 窗口、静态服务、%APPDATA%\RunTrainer 数据目录
├─ db/                       # 短连接 + migrations/000N_*.sql + repos/
├─ domain/                   # 纯函数层：vdot / plan_engine / workout_catalog / ability / load_metrics / guardrails
├─ garmin/                   # adapter 隔离：garminconnect / mock / fit / csv / sync_service
├─ ai/                       # deepseek_client / prompt_builder / contracts / coach_service
├─ services/                 # plan_service / settings_service（凭据仅存 Windows 凭据管理器）
├─ api/bridge.py             # JS 唯一入口，统一 {ok,data,error} 信封
└─ utils/
web/                         # index.html + css + js/pages + vendor
tests/                       # pytest（VDOT 锚点、引擎不变量、护栏、FIT 解析、导入去重、教练流）
tools/                       # 开发/验证脚本（重建计划、UI 验证、数据回填等）
```

## 下载运行（源码方式，Windows 10/11）

需要：**Python 3.12+**（python.org 安装时勾选 Add to PATH）与 Git（可选，下载 zip 亦可）。

```powershell
git clone https://github.com/runner2778/runtrainer.git
cd runtrainer

python -m venv .venv
.venv\Scripts\pip install -e .          # editable 安装（界面目录按仓库根定位）
.venv\Scripts\pythonw.exe -m runtrainer # 启动（python -m runtrainer 亦可，勿用 pythonw 跑命令行）
```

> 注意：**必须用 editable 安装并在仓库根运行**——界面文件 `web/` 按仓库根定位，普通
> `pip install .` 会把包复制走导致打不开界面。用 uv 则 `uv sync && uv run python -m runtrainer`。

### macOS 说明（决赛补充）

核心功能跨平台（Python 3.12+、pywebview/Cocoa、SQLite、keyring/Keychain、佳明官方 Personal API / 高驰 MCP 均走 HTTP）：
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
python -m runtrainer
```
数据目录在 macOS 上为 `~/Library/Application Support/RunTrainer`；Linux 为 `~/.local/share/RunTrainer`。
已知差异：**截图 OCR 依赖 Windows 自带 OCR，仅 Windows 可用**（macOS 上会提示改用手动填写/导入 FIT/CSV）；自动同步、评估、课表、AI 教练、伴侣屏均不受影响；PyInstaller 打包需在对应系统上构建。

首次启动后：

1. **设置页 → 运动数据源**选择手表来源并完成配置，再点「立即同步」：
   - **佳明官方 Personal API（推荐）**：登录 Garmin Connect 网页 → 设置 → Personal API → 创建 Key（30/90/180/365 天有效，只显示一次）→ 粘贴进应用 → 保存并测试连接；中国区账号勾选「中国区」；
   - **佳明账号密码**：填写账号密码（兼容旧方式）；
   - **高驰 COROS**：点击「连接高驰账号」，浏览器登录并同意授权后自动返回。
2. **设置页 → AI 教练**选择服务商并填入自己的 API Key（DeepSeek / 智谱 GLM 免费 / 本地 Ollama / 自定义 OpenAI 兼容接口均可）→ AI 教练才可用；不填则一切核心功能（导入/课表/日历/图表）照常工作
3. **目标页**创建训练目标（距离 + 比赛日 + 目标成绩）→ 自动生成课表；可选「职业双练模式」等高级选项

凭据只存 Windows 凭据管理器（高驰/佳明令牌缓存于本机数据目录 `garmin_tokens/`），数据在 `%APPDATA%\RunTrainer`（删除即完全卸载）。

无 Garmin 设备也可用：**活动页**可导入 Garmin Connect 网页导出的 .fit 文件或按模板填写的 CSV；健康数据会缺项但课表/教练仍可用。

## 开发测试

```powershell
.venv\Scripts\python -m pytest -q      # 687 项测试（数据目录自动隔离，不碰真实数据）
python -m PyInstaller runtrainer.spec --noconfirm   # 打包 onedir
dist\RunTrainer\RunTrainer.exe --selfcheck           # 打包自检
```

## 安全

- Garmin 密码、Garmin Personal API Key、各 AI 服务商 API key **只存 Windows 凭据管理器（keyring）**，绝不落库/落日志/入仓库
- 佳明官方 Personal API 为只读 Key，可随时在 Garmin Connect 撤销；高驰采用 OAuth 2.0 授权，断开连接即删除本机令牌
- 真实数据位于 `%APPDATA%\RunTrainer`（仓库不包含任何个人数据）
- AI 输出经护栏（容量上限/相邻强度/周量 ±10%/赛前规则）校验后方可生效

# 仓位管理器（Portfolio Manager）

移动优先的短线 / 中线 / 长线仓位管理工具：按评级与档位计算仓位、校验各类上限、自动折算金额，并通过本地存储 + 云端共享实现多设备同步（Supabase PostgREST 或 GitHub 私有仓库后端），支持 PWA 安装。同时内置 **S8 Python 回测子系统**：云端自动运行回测并输出次日目标仓位，支持单文件策略热替换、4 个行情源交叉校验与异常显式报错。

- 生产站：<https://193shengchan.traesite.cn/>
- 开发站（S8 自动回测部署目标）：<https://193kaif.traesite.cn/>
- 运行形态：单页应用（`index.html` 单文件）+ Node.js FunctionWeb（`server.js` 提供静态托管、云端 API 与 S8 自动刷新编排）+ Python 3 回测运行时（容器内按需 pip 安装依赖）
- 技术栈：原生 HTML / CSS / JavaScript（无前端构建）、Express 5、Supabase PostgREST / GitHub Contents API、Service Worker、Python 3.9 + pandas 2.2 / numpy 1.26 / akshare 1.18

> `AGENTS.md` 是早期说明，其中“按 device_id 分设备存储”的模型已被当前的**共享单行数据**模式取代；其「回测（S8）单源原则」仍然有效。以本 README 和代码为准。

## 项目结构

```
index.html        # 完整前端应用：结构 + 内联样式 + 业务逻辑 + 云端同步 + 登录门禁 + S8 卡片
server.js         # Express 服务：静态托管 + 云端 API + S8 新鲜度/自动刷新/探测编排
s8-sources.js     # S8 行情源实时探测（腾讯 / 万得 / 东方财富 / 新浪，只读）
s8.json           # S8 烘焙种子（打包进镜像；运行时优先读可写 tmp 的实时版）
requirements.txt  # 容器 Python 依赖（numpy 1.26.4 / pandas 2.2.3 / akshare 1.18.76）
sw.js             # Service Worker：network-first + 离线缓存
manifest.webmanifest  # PWA 清单（图标、主题色、standalone）
icons/            # PWA 图标（icon-192.png / icon-512.png）
package.json      # 依赖与启动脚本（express）
package-lock.json # 依赖锁定
AGENTS.md         # 早期项目说明（部分已过时；含「回测（S8）单源原则」）
server/、src/     # 早期 TypeScript / Drizzle 辅助代码，当前运行时不依赖
s8-deploy.ps1     # 开发站部署脚本（固定 Site ID，禁止生产站；打包 v1 策略为 dist/s8py）
s8-update.ps1     # 本地更新入口：跑 Python 回测 → 更新根 s8.json → 调 s8-deploy.ps1
s8-save-env.ps1   # 把当前会话 TRAE_*/COZE_* 环境变量快照到本机（计划任务用）
s8-run-scheduled.ps1  # 计划任务入口：注入环境快照后调用 s8-update.ps1
v1/ETF_Portfolio_Backtest/  # 回测根目录：s8_daily.py、依赖模块、data/raw/*.csv；on_run_py/ 为策略插槽
v1/ETF_Portfolio_Backtest/on_run_py/  # 运行策略目录：必须且只能有 1 个文件，且必须是 .py（当前 s8_engine.py = S8风）
.coze、test.txt    # 平台/调试遗留文件
```

### `index.html`（单文件前端）

约 7000 行，按以下顺序组织，修改时保持单文件结构：

1. `<head>`：meta / viewport / PWA 引用 / 2 个 `<style>` 块（主样式与登录门禁样式）。
2. `<body>`：登录门禁、顶部汇总面板、三个分类卡片（短线 / 中线 / 长线）、附加记录、计算器、导入导出等。
3. 4 段内联 `<script>`（无构建、共享同一全局作用域），大致职责：
   - 登录门禁：口令校验、admin / guest 角色、失败锁定；
   - 状态模型：`defaultState()`、`parseStateV5()`、`loadState()`、`saveState()`；
   - `CloudSync` 模块：云端拉取、2 秒防抖上传、离开页面 flush；
   - 业务计算与渲染：短线档位、中线三票制、金额/汇总/饼图、事件委托、PWA 安装引导。
4. 页面末尾保留版本注释：`<!-- YYYY年M月D日 N -->`（当前为 `<!-- 2026年12月1日 1 -->`）。

页面还引用了少量外链脚本（Coze 控制台桥接、`marked`），不影响核心功能。

### `server.js`（Node FunctionWeb）

- `express.static(__dirname)` 托管 `index.html`、`sw.js`、`manifest.webmanifest`、`icons/`。
- 使用 Supabase PostgREST（原生 `fetch`，无 `supabase-js` 依赖）读写 `portfolio_snapshots` 表。
- 未配置 Supabase 时自动切换备用后端：GitHub 私有仓库中的单个 `portfolio.json`（Contents API 读写），响应结构完全一致。
- 共享模式：固定 `data_key='shared'`，所有设备读写同一份数据。
- 主要路由：
  - `GET /api/version`：版本、`cloud_sync`、`sync_mode: "shared"`；
  - `GET/POST /api/portfolio`：读取 / upsert 共享数据；
  - `GET/POST /sb-api/functions/v1/portfolio-api`：同一处理逻辑的兼容路径（前端 `API_BASE` 使用）；
  - `GET /api/portfolio/meta`：仅返回 `updated_at`；
  - `DELETE /api/portfolio`：清空共享行；
  - 仓位历史（仅 GitHub 后端可用）：`GET /api/history?from=&to=[&full=1]`、`GET /api/history/:date`、`POST /api/history/capture`、`GET/POST/DELETE /api/history/undo`；快照按月分片存于 `history/YYYY-MM.json`，撤销点存在 `history/meta.json`；
  - `GET /api/portfolio/:device_id`、`POST /api/portfolio/:device_id`：兼容旧路径，实际仍读写共享行；
  - S8 回测：`GET /s8.json`、`GET /api/s8/status`、`GET /api/s8/sources`、`GET /api/s8/probe`、`GET /api/s8/autorun`、`POST /api/s8/refresh`（详见「回测（S8）子系统」）；
  - 其余 GET 回退到 `index.html`（SPA 路由）。
- 监听 `DEPLOY_RUN_PORT`（本地默认 5000，线上配置为 8000），绑定 `0.0.0.0`。

### `sw.js` / `manifest.webmanifest`

- Service Worker 已实现：HTML 与 API 走 network-first（保证版本与数据最新），其他静态资源 stale-while-revalidate；`/api/`、`/sb-api/` 不缓存。
- **注意**：`index.html` 中的 `serviceWorker.register` 目前被注释禁用（避免 MIME 报错），因此离线缓存实际未启用；`sw.js` 仍随站点发布。
- 缓存名 `pos-mgr-vNN`，**每次发布需递增**，activate 时清理旧缓存。
- `manifest.webmanifest` 提供 standalone 安装、竖屏、深色主题与 192/512 图标。

## 回测（S8）子系统（Python，云端自动运行）

### 定位与不变量

- S8（当前为 S8风 月线风控版）是 Python 回测策略，负责计算「次日目标仓位」。**仓位计算唯一真源在 Python**；`server.js` 只做只读探测、新鲜度校验、定时触发与错误上报，不参与仓位计算。
- **策略插槽 `on_run_py/`（硬约束）**：以后要运行的回测策略**都只放在 `v1/ETF_Portfolio_Backtest/on_run_py/`**，`s8_daily.py` 固定扫描该目录并加载其中唯一的文件。该目录**必须且只能有 1 个文件，且必须是 `.py` 文件**；文件数为 0、大于 1 或存在非 `.py` 文件时，`s8_daily.py` 直接报错退出，不生成仓位。换策略 = 替换该目录里唯一的 `.py` 文件（当前为 `s8_engine.py`）。
- `s8_daily.py` 已设置 `sys.dont_write_bytecode = True`，防止加载策略时在 `on_run_py/` 生成 `__pycache__` 破坏「只有一个文件」约束。
- **外层兼容副本**：`v1/ETF_Portfolio_Backtest/s8_engine.py` 保留，仅供本地脚本（`s8_export.py` / `s8_server.py`）`import s8_engine` 使用，**不是运行时策略来源**；修改策略以 `on_run_py/` 为准（可同步外层副本，但运行时只认 `on_run_py/`）。**不得在仓库根目录再放 `s8py/`**。
- 打包时由 `s8-deploy.ps1` 从 `v1/ETF_Portfolio_Backtest` 生成 `staging/s8py`：运行模块（`s8_daily.py`、`config.py`、`strategy4.py`、`metrics.py`、`signals.py`）放 `s8py/` 根目录，策略目录整体打包为 `s8py/on_run_py/`，并校验其中只能有 1 个 `.py` 文件；容器内 `server.js` 只读 `__dirname/s8py`，运行时复制到 `/tmp/s8run`（复制前先清空该目录）。
- **失败必须显式报错，绝不静默成功**：策略目录不合规、行情缺失、多源冲突、输出校验失败都返回非 0 退出码，且不覆盖上一份可用 `s8.json`。

### 文件职责

| 文件 | 职责 |
| --- | --- |
| `v1/ETF_Portfolio_Backtest/s8_daily.py` | 日报入口：确定期末日 → 补齐行情 → 多源交叉校验 → 从 `on_run_py/` 加载唯一策略并 `run()` → 校验输出契约 → 写 `web/s8.json` 并 `--also-copy` |
| `v1/ETF_Portfolio_Backtest/on_run_py/` | **运行策略目录**：必须且只能有 1 个 `.py` 文件；当前为 `s8_engine.py`（S8风 月线风控） |
| `v1/ETF_Portfolio_Backtest/s8_engine.py` | 外层兼容副本（与 `on_run_py/s8_engine.py` 同步），仅供 `s8_export.py` / `s8_server.py` 等本地脚本 import；运行时不用它 |
| `v1/ETF_Portfolio_Backtest/config.py` / `strategy4.py` / `metrics.py` / `signals.py` | S8 策略依赖模块（池子、权重、指标等），留在回测根目录供策略 import |
| `v1/ETF_Portfolio_Backtest/data/raw/{code}.csv` | 14 只 ETF 历史行情（只追加；文件缺失时 `bootstrap_full_history` 自动全量补建） |
| `v1/ETF_Portfolio_Backtest/data/manual_quotes.json` | 所有在线源失败时的人工补数兜底（`{code: {date, open, close}}`，支持同标的数组多行） |
| `s8-sources.js` | 4 个行情源实时探测（只读、30 秒缓存、独立超时/报错），供页面「行情源」状态显示 |
| `requirements.txt` | 容器 Python 依赖：`numpy==1.26.4`、`pandas==2.2.3`、`akshare==1.18.76`（固定为兼容 Python 3.9 的版本） |
| `s8.json` | 烘焙种子（打包进镜像）；运行时优先读可写 tmp 的实时版，缺失/损坏回退种子 |
| `s8-update.ps1` | 本地 Windows 手动/计划任务入口：跑 `.venv` 的 Python → 更新根 `s8.json` → 调 `s8-deploy.ps1` 部署 |
| `s8-deploy.ps1` | 开发站部署脚本（固定 Site ID，禁止生产站），负责打包、生成 build/run 脚本、调用 CLI 并等待成功 |
| `s8-save-env.ps1` / `s8-run-scheduled.ps1` | 计划任务环境变量快照与注入（解决非交互进程 `MISSING_RUNTIME_CONTEXT`） |

### 策略文件契约（单文件热替换）

`on_run_py/` 下唯一的 `.py` 文件（当前 `s8_engine.py`）必须提供：

```python
CODES = ["513100", "501225", ...]   # 6 位标的代码列表，日报据此补齐行情

def run() -> dict:
    # 期末日从环境变量 S8_END_DATE 读取，格式 YYYYMMDD
    return {
        "strategy": "策略标识",
        "meta": {"name": "显示名", "end": "YYYY-MM-DD", ...},
        "next": {
            "date": "YYYY-MM-DD",           # 必须是期末日的下一个交易日
            "targets": {"513100": 0.20},     # {标的: 仓位}，取值 0~1
            "total_position": 0.20,          # 必须等于 targets 之和
            "cash": 0.80,                    # 必须等于 1 - total_position
            # 可选：layers / layer_totals 等 S8 四层明细；新策略可省略
        },
    }
```

- **目录约束**：`on_run_py/` 里只能放这一个 `.py` 文件；不得放第二个文件、说明文档、数据文件或子目录（否则 `load_strategy()` 报错）。策略如需读取 `data/raw/{code}.csv`，应兼容策略位于子目录的布局（`s8_engine.py` 的 `_data_raw_dir()` 会向上查找回测根目录）。
- 可选接口：`next_trading_day(pd.Timestamp) -> pd.Timestamp`（缺省时回退为「下一个工作日」）。
- `s8_daily.py` 的 `validate_payload()` 在写文件前校验：`meta.end` 等于目标交易日、`next.date` 等于下一交易日、`targets` 非空且每项在 `[0,1]`、`total_position == sum(targets)`、`cash == 1 - total_position`。任一失败 → 退出且不覆盖旧 `s8.json`。
- 新策略若使用新标的，必须已有 `data/raw/{code}.csv` 历史（可先用下载脚本生成）；日报只做追加与缺失时全量补建。

### 日报流程（`s8_daily.py`）

1. 确定期末日：北京时间 15:05 后取当天，否则取上一个工作日；可用 `--date YYYYMMDD` 指定。随后从 `on_run_py/` 加载唯一的 `.py` 策略（目录内文件数 ≠ 1 或不是 `.py` 文件时直接报错退出）。
2. 按 `CODES` 检查 `data/raw/{code}.csv` 是否已有期末日行情；缺失则走在线源补齐。
3. 在线源（4 个，顺序：腾讯 → 万得 Wind → 新浪 → 东方财富）：万得需 `WIND_API_KEY`，未配置/失败时自动跳过，其余源照常工作；`data/raw/{code}.csv` 完全缺失时先 `bootstrap_full_history()` 全量重下（只在文件缺失时触发）。
4. 多源交叉校验（同标的同交易日收盘价相对偏差上限 `0.003`）：

| 可用在线源数 | 行为 | 退出码 |
| --- | --- | --- |
| ≥3 | 正常执行 | 0 |
| 2 | 执行，输出 `[WARN]` 提示缺少第三源交叉校验 | 0 |
| 1 | **暂停**，不生成仓位；需人工放行 `--allow-single-source` 或页面「允许单源回测」 | 3 |
| 0 / 任一标的抓取失败 | 报错终止，提示 `manual_quotes.json` 补数 | 2 |

5. 抓取日志输出一行 `[SOURCES] {json}`（`sources`、`source_names`、`online_min`、`fetched_codes`、`single_source_codes`、`manual_codes`、`conflicts`、`allow_single_source` 等），供 `server.js` 解析并展示。
6. 调用策略 `run()` → `validate_payload()` → 写 `web/s8.json`，`--also-copy <path>` 再复制一份（本地为仓库根 `s8.json`，容器为 `/tmp/s8live.json`）。

命令行参数：`--date YYYYMMDD`、`--also-copy PATH`、`--allow-single-source`；环境变量：`S8_END_DATE`（由日报设置后传给策略）。策略文件固定来自 `on_run_py/`（无其他路径覆盖开关）。

### 容器内自动刷新（`server.js`）

- 可写目录：Python 源码复制到 `/tmp/s8run`，实时 JSON `/tmp/s8live.json`，pip 依赖 `/tmp/s8pylibs`，运行状态 `/tmp/s8state.json`（容器重启后仍能记住「是否需人工放行」）。打包目录只读；`/s8.json` 路由优先读 tmp 实时版，缺失/损坏回退打包种子。
- 依赖安装：运行时用 `python3 -m pip install --target /tmp/s8pylibs -r requirements.txt`，依次尝试阿里云、腾讯云、PyPI 镜像；按 `requirements.txt` 的 md5 标记缓存；失败记录 `deps_ok=false` 并在下次检查时重试。
- 启动：`app.listen` 先监听，3 秒后异步触发开机刷新（**绝不阻塞启动**），之后每 10 分钟检查一次；仅当 `s8IsStale()`（`meta.end < 期望期末日`）时自动刷新，且**定时刷新不自动放行单源**（`allowSingle: false`）。
- 单源暂停：Python 退出码 3 → `need_single_approval=true`，前端显示「允许单源回测」按钮；用户点击后调 `POST /api/s8/refresh?force=1&allow_single=1`。
- 前端（`index.html`）：标题按 `strategy` / `meta.name` 动态显示；有 S8 `layers` 时渲染四层明细，否则降级为通用 `targets` 表；「重新生成」= `POST /api/s8/refresh?force=1`；支持复制 Markdown 摘要。
- 行情源探测（`s8-sources.js`）使用实时/近期 K 线接口，只用于页面状态提示；与日报取「日 K 历史」不是同一口径，可能出现「探测显示最新 12-14、日报仍报未发布」——以 `/api/s8/status` 的 `stale` 与 `autorun.last_ok` 为准。

### S8 相关 API

| 路由 | 说明 |
| --- | --- |
| `GET /s8.json` | 实时次日目标（优先 `/tmp/s8live.json`，回退打包 `s8.json`；`Cache-Control: no-store`） |
| `GET /api/s8/status` | 新鲜度（`stale`、`data_end`、`next_date`、`expected_end`、`expected_next`）、各源状态、`errors`、`autorun` 状态 |
| `GET /api/s8/sources?code=513100&force=1` | 4 个行情源实时探测结果（30 秒缓存） |
| `GET /api/s8/probe` | 容器运行时探测：`python3`、pip、pandas/numpy/akshare、`py_dir_exists`、目录列表 |
| `GET /api/s8/autorun` | 自动刷新状态（`state`：`running`、`last_ok`、`last_error`、`deps_ok`、`need_single_approval`、`next_check` 等） |
| `POST /api/s8/refresh?force=1&allow_single=1` | 手动触发刷新；`force=1` 忽略「已最新」跳过；`allow_single=1` 人工放行单源 |

## 使用方法

### 本地启动

```powershell
npm install
node server.js
# 打开 http://localhost:5000
```

仅预览界面也可直接打开 `index.html`，但云端同步、`/api/*` 接口需要 `server.js`。

### 环境变量

| 变量 | 说明 |
| --- | --- |
| `COZE_SUPABASE_URL` | Supabase 项目 URL |
| `COZE_SUPABASE_ANON_KEY` | Supabase 匿名密钥 |
| `COZE_SUPABASE_SERVICE_ROLE_KEY` | 服务端密钥，存在时优先使用 |
| `PORTFOLIO_GH_AUTH` | 私有数据仓库的访问凭证（备用后端使用；变量名不能用 `TOKEN`，否则平台部署配置校验会拒绝） |
| `PORTFOLIO_GH_REPO` | 数据仓库 `owner/name`，默认 `meimisaki0/jy_tr_shengchan_193_data` |
| `PORTFOLIO_GH_PATH` | 数据文件路径，默认 `portfolio.json` |
| `PORTFOLIO_SYNC_UPSTREAM` | 上游同步服务地址（第三后端）；未配置 Supabase / GitHub 凭证时，仓位与历史读写转发到该同款服务的 `/api/portfolio`、`/api/history` |
| `DEPLOY_RUN_PORT` | 服务监听端口；本地默认 5000，线上为 8000 |
| `WIND_API_KEY` | 万得 Wind 行情源凭证（`s8-sources.js` 探测与 `s8_daily.py` 抓取使用；未配置则万得源显示「未配置」，其余源照常） |

`server.js` 启动时会依次尝试：已有环境变量 → `dotenv` → `coze_workload_identity` 读取项目环境变量。存储后端优先级为 Supabase → GitHub 私有仓库 → 上游同步服务 → 无；都不可用时应用仍可运行，但云端同步关闭（`/api/version` 中 `cloud_sync=false`）。当前新线上站点使用上游同步服务后端（`sync_backend: "upstream"`，上游为旧站点）。

### 登录与权限

- 首次访问需通过登录门禁；口令以哈希方式校验，不存明文。
- `admin`：可编辑并同步；`guest`：只读模式，所有输入与点击被拦截（`window.__APP_READONLY`）。
- 连续失败 5 次锁定 15 分钟（状态存 `localStorage`）。

### 数据存储与云同步

- 本地：`localStorage` 键 `trading_tracker_v5`（兼容读取 v4 / v3 / v1），保存完整 state JSON。
- 写入：任何前端改动 → `saveState()` 立即写本地，并调用 `CloudSync.debouncedUpload()`；上传防抖 **2 秒**。
- 离开页面：`pagehide` / `visibilitychange(hidden)` 时 `CloudSync.flush()`，优先 `sendBeacon`、回退 `keepalive fetch`，避免最后一次编辑丢失。
- 初始化：先加载本地 → `CloudSync.init()` 拉取云端；云端有数据时覆盖本地并重新渲染。
- 页面恢复可见：若距上次本地改动超过 3 秒，自动拉取云端最新数据；3 秒内先不拉取，避免旧数据覆盖尚未上传的编辑。
- 云端不可用：保留本地保存，状态栏显示离线提示；仍保留“手动同步”按钮用于强制上传/拉取。
- 共享模式：所有设备读写同一行数据，不是按设备分别存储。

### 仓位历史

- 存储：GitHub 私有仓库后端的 `history/YYYY-MM.json`（按月分片，与 `portfolio.json` 旁路分离）；`history/meta.json` 保存撤销点与清理记录。Supabase 或无云端后端时历史接口返回 503，前端显示“历史功能未启用”。
- 快照内容：仓位树（标的、仓位、上限、档位、中线投票）、三大类上限、总可用金额、步长、短线档位、子类占比、附加记录（名称 + 金额）；**不存**备注、时段文本、备忘录。
- 记录时机：打开页面（GET `/api/portfolio`）与每次保存（POST `/api/portfolio`）都会覆盖当天快照（60 秒节流，最后一次为准）；也可点卡片上的“记录今日”强制写入。
- 补齐：连续缺失的日期用最近一条快照补齐并标记 `recovered`，保证每天一个点；最多补 730 天。
- 保留：730 天；更早的月份只保留每月最后一天，每月清理一次。
- 恢复 / 撤销：恢复只写回仓位与上限档位，附加记录、备注、备忘录保持不变；恢复前自动把当前仓位存为撤销点（24 小时有效，覆盖旧撤销点），顶部提示条可一键撤销。
- 前端：零依赖 SVG 折线图，默认 90 天、分类视图（短线 / 中线 / 长线 / 合计，可逐条开关），可切换标的视图（Top5 + 其他）；按天列表默认显示最近 30 天，支持展开与导出 JSON。

### 部署

- **开发站（S8 自动回测部署目标）**：<https://193kaif.traesite.cn/>（Site ID `37n4fvekm46pv168fgq`，公开）。由 `s8-deploy.ps1` 部署：脚本固定站点 ID、**禁止指向生产站**；打包 `index.html server.js s8-sources.js s8.json sw.js package.json package-lock.json manifest.webmanifest icons/` + 从 `v1/ETF_Portfolio_Backtest` 生成的 `s8py/`（5 个运行模块 `s8_daily.py/config.py/strategy4.py/metrics.py/signals.py` + `on_run_py/` 策略目录 + `data/raw/*.csv`）+ `requirements.txt`；脚本会校验 `on_run_py/` 只能有 1 个 `.py` 文件；`build.sh` 执行 `npm ci` 并拷入 `dist/`；`run.sh` 设置 `PYTHONPATH=$(pwd)/pylibs` 后 `exec node server.js`；`execution-config.json` 从仓库 `.deploy/execution-config.json` 读取（缺失才回退本机临时缓存）。脚本顶部强制 UTF-8，避免非交互计划任务 GBK 乱码导致 JSON 解析失败。部署后校验 `/api/s8/probe`、`/api/s8/autorun`、`/s8.json`、`/api/s8/status`，失败如实上报。
- **生产站**：<https://193shengchan.traesite.cn/>（Site ID `37n4iijoavs5skook81`，名称 `仓位管理器`，所有人可见；云端同步与历史仓位后端均为 `github`，私有数据仓库 `meimisaki0/jy_tr_shengchan_193_data`，`/api/version` 返回 `sync_backend: github`、`history_backend: github`、`sync_mode: shared`）。下方「修改功能后的标准工作流程」针对生产站；S8 相关改动走 `s8-deploy.ps1`（开发站），两者站点与脚本不同，**禁止混用**。
- 类型：FunctionWeb（Node 20）；构建安装生产依赖，将 `server.js`、`index.html`、`manifest.webmanifest`、`sw.js`、`icons/` 与 `node_modules` 放入 `dist/`；`run.sh` 执行 `node server.js`，`execution-config.json` 中 `runtime.port = 5000`（`server.js` 监听 `DEPLOY_RUN_PORT || 5000`，绑定 `0.0.0.0`）。
- 运行时云端存储：优先 Supabase 的 `COZE_SUPABASE_URL` + `COZE_SUPABASE_ANON_KEY`/`COZE_SUPABASE_SERVICE_ROLE_KEY`，其次是 GitHub 私有仓库后端的 `PORTFOLIO_GH_AUTH`（+ 可选 `PORTFOLIO_GH_REPO`、`PORTFOLIO_GH_PATH`），再次是上游同步服务 `PORTFOLIO_SYNC_UPSTREAM`。都未配置时 `/api/version` 返回 `cloud_sync: false`，应用降级为纯本地存储。**当前线上通过 `execution-config.json` 的 `runtime.environment` 注入 GitHub 三件套（`PORTFOLIO_GH_AUTH` 从本机 `git credential fill` 读取，绝不写入仓库或打印明文）。**
- 代码发布后需单独部署；部署完成应校验首页 200、`/api/version`（`cloud_sync=true`、`sync_backend=github`）、`/api/portfolio`，并提醒用户 Ctrl+F5 强刷。

## 数据与业务规则

### 通用

- state 版本 `5`；默认分类上限：短线 10%、中线 40%、长线 100%。
- 默认总可用金额 100000，默认仓位步长 1。
- 金额 = 总可用金额 × 仓位% / 100（`calcAmtTree`），保留 2 位小数。
- 仓位校验：单行仓位不超过该行 `posLimit`（若填写）；分类仓位合计不超过分类上限；中线子类受父类仓位约束。

### 短线

- 固定 4 行，每行标的自固定分组中下拉选择：
  - `sox / 225 / kos / nbi`
  - `人 / 机 / 半`
  - `wti / xop / zzo`
  - `ag / au / ssh`
- 卡片顶部统一切换 **1中 / 2中** 档位（`state.cat1Mode`），影响每行“上限”下拉的档位：
  - 1中：`0 / 0.625 / 1.25 / 1.875 / 2.5`
  - 2中：`0 / 1.25 / 2.5 / 3.75 / 5`
- 每行“上限”（第一列）是“仓位”（第二列）的取值来源：第二列下拉只提供 **上限本身** 与 **上限的一半** 两个值；第一列改动后第二列自动吸附到这两个值内（第二列为空时取上限值）。上限为空时第二列回退到档位下拉。
- 短线不参与自动评级；切换档位时旧值若不在新档位内，会吸附到最接近档位（等距取较小值），随后按新上限重算仓位。
- 短线不支持添加子类。

### 中线（三票制评级）

固定 4 行，每行有评级阶梯（强空 → 强多）：

| 行 | 评级阶梯（qk / k / n / d / qd） |
| --- | --- |
| n | 8 / 14 / 20 / 26 / 32 |
| k | 4 / 7 / 10 / 13 / 16 |
| o | 2 / 3.5 / 5 / 6.5 / 8 |
| a | 2 / 3.5 / 5 / 6.5 / 8 |

**投票规则（共 3 票）**

- 第 1 票由前两个按钮合并：多+多=多、多+空=中、空+空=空。
- 第 2、3 票各按单个按钮计（多 / 空 / 中）。
- 多票与空票互相抵消，中票不参与抵消；按净票定级：
  - 净 +3 → `qd` 强多
  - 净 +2 → `d` 多
  - 净 +1、0、−1 → `n` 中
  - 净 −2 → `k` 空
  - 净 −3 → `qk` 强空
- 兼容旧 3 槽投票数据（第 1 槽视为合并票展开）。

**仓位计算**

- 大类仓位（评级阶梯值）= 上表按当前评级取值，显示在 `span.cat2-ladder`。
- 挡位系数：上上满 = 1、下上半 = 0.5、上下半 = 0.5、下下空 = 0。
- 大类持仓 = 大类仓位 × 挡位系数，显示在 `span.cat2-hold`。
- 子类“大类占比”为 0%–100%、10% 一档。
- 子类持仓 = 大类持仓 × 占比；同一大类下子类仓位合计回写为大类仓位。
- **子类上限 = 大类仓位（评级阶梯值）× 大类占比**，自动计算、只读显示，且与校验、存储使用同一个 `child.posLimit` 值。

**中线投票区 DOM 约定**

- `.cat2-vote-box`：唯一带外边框的投票容器，包含全部 4 个按钮。
- `.cat2-vote-grp`：只包第 1、2 个按钮（合并票），自身无边框。
- `.cat2-result`：评级结果，位于 `.cat2-vote-box` 之外，与容器同级。
- 投票按钮自身使用透明边框（保留尺寸），状态仅用背景色 / 文字色区分。

### 长线

- 自由行结构，每行 3 个仓位槽位，可添加/删除行与子类。
- 仓位由上/下限输入框或加减小按钮维护，按分类上限与行上限校验。
- 无自动评级与阶梯，默认分类上限 100%。

## AI 修改代码注意事项

1. **单文件约束**：前端逻辑、样式、模板都在 `index.html`；优先在原处修改，不要拆分构建。
2. **内联脚本分段**：4 段内联脚本共享全局作用域；改动后必须做语法自检（如抽取脚本用 `node --check` 或 `new Function` 编译），并检查 `<style>` 花括号配平。
3. **样式约定**：
   - 统一边框变量 `--ctrl-border: 1.5px solid #9ac0ff`，必要时配合 `!important` 覆盖旧规则。
   - 只有“可操作控件”（可编辑 input、select、button、带边框的按钮组 `.cat2-vote-box`）显示外边框；纯展示的 span（如 `.cat2-hold`、`.cat2-result`、`.cat2-child-pos`）及只读显示框不加统一边框。
   - 选中 / hover / 错误等状态用背景色、文字色、外发光表现，不要改边框颜色本身；保持移动端紧凑尺寸与换行。
4. **状态序列化必须成对**：`saveState()` 直接 `JSON.stringify(state)`；但加载、云端拉取、导入都经过 `parseStateV5()`。新增 state 字段必须同时在 `defaultState()` 和 `parseStateV5()` 中处理，否则刷新后会回弹（`cat1Mode` 曾因漏回填导致 2中 刷新变回 1中）。
5. **界面值与业务值同源**：自动计算的展示值（如子类上限）要写回实际参与校验/存储的字段，并在重绘前先重算（`recalcCat2()`），避免显示与计算分叉。
6. **DOM 契约**：中线投票区保持“唯一外框 + 内层无边框 + 结果外置”，按钮的 `data-act / data-cat / data-id / data-vidx / data-val` 不可改，否则点击委托与统计会失效。
7. **版本注释**：每次改 `index.html` 更新末尾 `<!-- YYYY年M月D日 N -->`；同日递增（1、2、3…），跨天重新从 1 开始。
8. **缓存版本**：`sw.js` 的 `CACHE_NAME` 同步递增（当前 `pos-mgr-v22`），否则用户可能继续用旧缓存。
9. **提交与部署**：改动完成提交并推送 `origin/main`；随后部署到目标站点，校验线上 `index.html` SHA256 与部署源一致、`/api/version` 正常，再向用户报告实际结果，不伪造部署状态。
10. **只读契约**：不要绕过 `window.__APP_READONLY` 的 guest 只读限制，也不要在日志或文档中输出登录口令/密钥。
11. **S8 单源与策略目录**：运行时策略只来自 `v1/ETF_Portfolio_Backtest/on_run_py/`，该目录**必须且只能有 1 个文件，且必须是 `.py` 文件**；换策略只替换该文件（当前 `s8_engine.py` = S8风）。外层 `v1/ETF_Portfolio_Backtest/s8_engine.py` 仅作本地脚本 import 兼容保留，不是运行来源，也不要删除。**禁止在仓库根补回 `s8py/`**；`s8-deploy.ps1` 负责从 `v1/` 生成 `dist/s8py`（含 `on_run_py/`）。
12. **S8 失败语义**：Python 退出码 0=成功、2=行情缺失/抓取失败、3=单源暂停需人工放行；任何失败都不得覆盖旧 `s8.json`，`server.js` 不得把失败报告为成功。
13. **S8 兼容性**：容器 Python 为 3.9 + pandas 2.2.3（`requirements.txt` 固定版本）。不要使用仅 pandas 3.x 支持的 API（例如 `DataFrame.join(suffixes=...)`，应改用 `merge(left_index=True, right_index=True)`）。
14. **S8 与前端口径**：`s8-sources.js` 的实时探测与日报日 K 历史不是同一口径，判断数据是否可用以 `/api/s8/status` 的 `stale` 和 `/api/s8/autorun` 的 `last_ok` 为准。

## 修改功能后的标准工作流程（每次必执行）

用户每次说“改功能”或“改完重新部署”，都按下面两步走；改完**必须部署**，不允许只改本地不发布。

### 一、改代码

1. 先读 `index.html` / `server.js` 相关代码，定位改动点，不要凭记忆改。
2. 遵守单文件约束：前端逻辑、样式、模板都在 `index.html`，在原处改，不拆分、不引入构建。
3. 新增 state 字段必须**成对**处理：`defaultState()` 与 `parseStateV5()` 都要加，否则刷新回弹。
4. 改完做语法自检：抽取脚本 `node --check` 或 `new Function` 编译通过；检查 `<style>` 花括号配平。
5. 更新 `index.html` **最后一行**版本注释 `<!-- YYYY年M月D日 N -->`：同日递增（1、2、3…），跨天从 1 开始。这一行是每次修改的唯一版本标记，必须在提交前写好。
6. 若改动了会被缓存的静态资源，同步递增 `sw.js` 的 `CACHE_NAME`（当前 `pos-mgr-v22`）。
7. 本地验证：`node server.js` 启动，确认改动生效、无报错。

### 二、部署（固定目标，不变）

- 目标站点：`https://193shengchan.traesite.cn`（Site ID `37n4iijoavs5skook81`，公开）。
- 区域设置：`$env:TRAE_REGION="cn"`（不设会导致部署 API 返回 HTML、解析失败）。
- CLI：`C:\Users\Hirdj\.trae-cn\plugins\trae-remote-official\deployment\0.0.43\skills\deployment\bin\win32-x64\trae-deploy.exe`。

步骤（代码改完、写好版本注释后，按顺序执行；缺一不可）：

1. **自动测试 · 本地阶段**：
   - 抽取改动脚本 `node --check` 或 `new Function` 编译通过；检查 `<style>` 花括号配平。
   - `node server.js` 本地启动，`GET /` 返回 200；`GET /api/version` 返回 `cloud_sync=true`。
   - 改动涉及的接口/交互在浏览器中点验一遍，确认无报错、行为符合预期。
2. **提交代码**（每次修改必提交，不允许只改不提交）：
   - `git status` + `git diff --stat` 确认变更范围。
   - **先确认 `origin` 指向源码仓库，而不是数据仓库 `jy_tr_shengchan_193_data`**：`git remote -v`；若指向错误，先 `git remote set-url origin <源码仓库地址>` 再推，避免把源码推进仓位数据存储。
   - 显式 `git add` 本次改动的文件（不夹带无关产物 / 临时目录）→ `git commit`（提交信息写清改了什么）→ `git push origin main`。
3. 校验站点：`sites get` 确认 `serving_status=1`、当前部署 `status=9`；`deployments list` 过滤 `building/deploying/pending-build`，**无进行中部署**才继续（有则先等它完成，不并发）。
4. 建临时源目录 `%TEMP%\trae-deploy-<guid>`，拷入：`index.html`、`server.js`、`package.json`、`package-lock.json`、`manifest.webmanifest`、`sw.js`、`icons/`。
5. 写入三个文件（均为 UTF-8 **无 BOM、LF 换行**，POSIX 环境会拒绝带 BOM/CRLF 的脚本）：
   - `build.sh`：`npm ci` → `npm prune --omit=dev` → 把 `run.sh`、`package.json`、`package-lock.json`、`server.js`、`index.html`、`manifest.webmanifest`、`sw.js`、`icons/`、`node_modules` 拷进 `dist/`，`chmod 755 dist/run.sh`。
   - `run.sh`：`exec node server.js`。
   - `execution-config.json`：`runtime.port = 5000`；`runtime.environment` 注入三件套——`PORTFOLIO_GH_AUTH`（从 `git credential fill` 读取，**绝不打印明文**）、`PORTFOLIO_GH_REPO = meimisaki0/jy_tr_shengchan_193_data`、`PORTFOLIO_GH_PATH = portfolio.json`。
6. 创建部署：`deployments create --site-id 37n4iijoavs5skook81 --type function-web --source-dir <tmp> --execution-config <tmp>\execution-config.json --app-tags 123,234`。**stdout 重定向到临时文件**，只解析 `deployment_id`，避免令牌随输出泄漏；解析完立即删除该文件。
7. 等待：`deployments wait --deployment-id <id> --timeout-seconds 300`，再 `deployments get` 确认 `status=9`、`deploy_target_release.release_status=1`、`failure` 为空。
8. 失败处理：状态不对 / 执行器报“暂时不可达”→ 轻量重试**一次**；仍失败就报告具体阻塞点，不重复循环、不伪造成功。
9. **自动测试 · 线上阶段**：首页 `GET /` 返回 200；`GET /api/version` 确认 `cloud_sync=true`、`sync_backend=github`、`history_enabled=true`；`GET /api/portfolio` 正常；改动涉及的页面交互在浏览器中点验通过。
10. 清理临时目录。
11. 对话总结见下「四、对话总结」。

### 三、不变项（每次都保持）

- 站点 ID / 域名 / 公开可见性不变。
- 云同步后端始终是 GitHub 私有仓库 `meimisaki0/jy_tr_shengchan_193_data`（`portfolio.json` + `history/`），凭证只通过运行时环境变量注入，**不写入仓库、不打印**。
- 不改 `server.js` 的监听逻辑，端口在 `execution-config.json` 固定 5000。
- 不绕过 guest 只读，不在日志/文档中输出登录口令或密钥。

### 四、对话总结（每次改完必须输出）

每次修改 + 部署完成后，在对话里向用户汇报，**必须包含**以下四块，缺一不可：

1. **修改内容**：本次改了哪些文件、改了什么功能 / 行为（逐条列清）。
2. **测试结果**：本地阶段测试 + 线上阶段测试的结论（通过 / 失败；若失败写明失败点与原因）。
3. **部署信息**：可分享链接 `https://193shengchan.traesite.cn` + 部署 ID + 部署状态。
4. 若改动了前端，提醒用户 **Ctrl+F5 强刷**。

不伪造部署状态、不伪造测试通过；测试或部署失败就如实报告，并给出明确的下一步动作。

> 本工作流程即「改代码 → 写版本注释 → 自动测试（本地）→ 自动提交 → 自动部署 → 自动测试（线上）→ 对话总结」的完整闭环，每次修改功能都走全流程，不跳步。

# 仓位管理器

## 项目概览
移动优先的仓位管理工具，支持短线/中线/长线三类持仓管理，含仓位公式明细、自动金额计算、占比饼图、时段标记。单HTML文件 + 云端同步（Supabase）+ PWA离线支持，多设备数据实时同步。

## 技术栈
- **前端**: 原生 HTML + CSS + JavaScript（ES5风格，零依赖）
- **存储**: localStorage 本地缓存 + Supabase 云端数据库（双写）
- **后端**: Node.js + Express（静态资源托管 + API 路由）
- **数据库**: Supabase PostgreSQL（portfolio_snapshots 表）
- **PWA**: manifest.webmanifest + Service Worker

## 文件结构
```
index.html       # 完整应用（结构+样式+逻辑+CloudSync模块，单文件）
server.js        # Express 后端（静态托管 + Supabase API）
package.json     # Node.js 依赖（express, @supabase/supabase-js）
manifest.webmanifest  # PWA 清单（安装到桌面/APK）
sw.js            # Service Worker（离线缓存）
AGENTS.md        # 项目说明
server/          # 后端 Supabase 客户端（TypeScript，构建后使用）
  src/storage/database/
    supabase-client.ts   # Supabase 初始化与客户端
src/storage/database/shared/
    schema.ts            # Drizzle ORM Schema（含 portfolio_snapshots）
```

## 回测（S8）单源原则
- 运行策略只放在 `v1/ETF_Portfolio_Backtest/on_run_py/`，该目录**必须且只能有 1 个文件，且必须是 `.py` 文件**（当前为 `s8_engine.py` = S8风 月线风控版）；`s8_daily.py` 固定扫描该目录加载，换策略只替换这个文件。
- 外层 `v1/ETF_Portfolio_Backtest/s8_engine.py` 保留作本地脚本 import 兼容，不是运行策略来源，不要删除。
- 仓库根**不得**出现 `s8py/`。部署时由 `s8-deploy.ps1`（或 Linux 等价脚本）从 `v1/ETF_Portfolio_Backtest` 生成 `staging/s8py`（含 `on_run_py/`）并拷入 `dist/s8py`；`server.js` 只读产物内的 `s8py`，不读仓库根。
- 部署前先 `git fetch` 并确认本地 `main` 与 `origin/main` 一致；部署后核对 `/api/s8/probe`（`py_dir_exists` 与 Python 依赖）、`/api/s8/autorun`（`last_ok`）、`/s8.json`（期末日与仓位），失败要如实上报，不得伪造成功。

## 核心功能
1. **仓位合计面板**: 短线/中线/长线仓位公式明细（如 5+1.25+1.25=7.5 / 10%），含进度条
2. **三大类持仓管理**: 名称、仓位%、金额、时段（星期+起止时间）
3. **子标的**: 每条标的可添加子类，仓位独立计算
4. **仓位上限校验**: 每类有独立上限，加减/输入时自动检查
5. **附加记录**: 不计入三大类，仅名称+金额+时段
6. **持仓汇总**: 仓位总计、金额总计、剩余可用
7. **占比饼图**: SVG 饼图展示短/中/长/空闲比例
8. **导入导出**: JSON 文件下载/上传，文本框导入
9. **云端同步**: Supabase 实时同步，多设备数据共享
10. **PWA 安装**: 支持 Add to Home Screen，可封装 APK

## 云端同步架构
- **数据流**: 前端 saveState() → localStorage（即时）+ CloudSync.debouncedUpload()（2秒防抖）→ POST /api/portfolio → Supabase upsert
- **初始化**: 页面加载 → loadState(localStorage) → CloudSync.init() → GET /api/portfolio/:device_id → 云端数据覆盖本地
- **设备标识**: 每设备自动生成唯一 device_id（存 localStorage），作为 Supabase 主键
- **降级策略**: 云端不可用时自动降级为本地存储，状态栏显示连接失败
- **手动同步**: 状态栏提供"手动同步"按钮，可随时强制上传

## API 路由
- `GET  /api/version` — 版本信息（含 cloud_sync 状态）
- `POST /api/portfolio` — 上传/更新仓位数据（upsert by device_id）
- `GET  /api/portfolio/:device_id` — 获取指定设备数据
- `GET  /api/devices` — 列出所有已同步设备
- `DELETE /api/portfolio/:device_id` — 删除指定设备数据

## 数据库表 (portfolio_snapshots)
| 字段 | 类型 | 说明 |
|------|------|------|
| id | serial | 主键 |
| device_id | text | 设备唯一标识（唯一约束） |
| data | jsonb | 完整仓位状态 JSON |
| created_at | timestamptz | 创建时间 |
| updated_at | timestamptz | 最后更新时间 |

RLS 已启用，策略：允许所有访问（Allow all access）。

## 环境变量
- `COZE_SUPABASE_URL` — Supabase 项目 URL
- `COZE_SUPABASE_ANON_KEY` — Supabase 匿名密钥
- `COZE_SUPABASE_SERVICE_ROLE_KEY` — Supabase 服务端密钥（优先使用）
- `DEPLOY_RUN_PORT` — 服务端口（默认 5000）

## 移动端适配
- `viewport` meta 禁止缩放，适配触控
- `safe-area-inset-bottom` 适配刘海/底部安全区
- `@media (max-width: 420px)` 小屏紧凑布局
- 所有输入框 `height: 36px` 触控友好
- 按钮按压缩放反馈 (`transform: scale(.96)`)

## 关键常量
- 默认短线上限: 10%
- 默认中线上限: 40%
- 默认长线上限: 50%
- 默认总可用金额: 100,000
- 默认仓位步长: 1

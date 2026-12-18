# ETF_Portfolio_Backtest

> **给下一个 AI 的项目手册**。这是一个量化回测项目：在 4 个资产类别（纳指/科技/原油/黄金）的 ETF 上，回测 16+ 套主动/被动组合策略，生成统一口径的业绩对比大表。

---

## 一、项目做什么

**核心目标**：在同一时间段、同一费率、同一交易规则下，横向对比多套 ETF 组合策略的历史业绩，选出最优。

### 回测统一口径（审计整改后）

| 项目 | 值 | 说明 |
|------|-----|------|
| 区间 | **2024-05-20 ~ 2026-12-07** | 666 交易日 |
| 初始资金 | ¥100,000 | |
| 单边费率 | **万 1.2**（0.00012） | 免最低 5 元 |
| 交易单位 | **100 股整数倍** | 不足 100 股跳过 |
| 开盘执行 | 调仓信号 T 日收盘产生 → T+1 开盘成交 | |

### 为什么起点是 2024-05-20？

原油池原用指数 `931248`，不可交易。替换为中油 ETF `561760`（2024-04-29 才上市）。所以统一起点必须 ≥ 2024-05-20，否则早于该日期的原油数据全 NaN。

### 17 个策略一览

| 标签 | 描述 |
|------|------|
| 策略1_70被动 | 70%纳指 + 15%科50 + 5%wti + 10%xau，**长持不调仓** |
| 策略2_70技术 | 底仓 70%纳指，**月线 EMA8/13 门控** + 技术仓周线 EMA |
| 策略2+_70技术 | 同上 + **月线 MACD 过滤** |
| 策略3_50半技术 | 底仓 **50% 纳指永久底仓** + 技术仓周线 EMA |
| 策略3+_50半技术 | 同上 + MACD 过滤 |
| 策略4_50选技术补 | 底仓 50%纳指 + **40%中线选技术**（周选股周 EMA）+ 10% 短线 + 空闲用纳指补 |
| 策略4+_50选技术补 | 同上 + MACD |
| 策略5_50选技术不补 | 同上但**空闲不补** |
| 策略5+_50选技术不补 | 同上 + MACD |
| 策略6_50选增强技术补 | 底仓 **25%纳指 + 25%费半** + 中线 + 短线 + 空闲用费半补 |
| 策略6+_50选增强技术补 | 同上 + MACD |
| 策略7_50选增强技术不补 | 同上但空闲不补 |
| 策略7+_50选增强技术不补 | 同上 + MACD |
| **策略S8_费半过滤补仓** | 底仓 20%纳指 + 30%费半（**费半用 MA32 过滤缩放**）+ 中线 MACD + 短线 MACD + **纳指 日线 EMA8/13 门控补仓** |
| 100%纳指中等周期 | 首日满仓 513100 持有不动 |
| 100%纳指全周期 | 同上，从 2013-05-15 起（3539 交易日） |
| **策略S8-4/6/8_月X熔断** | S8 基础上加**月内回撤熔断**（自然月 MDD ≥ 4%/6%/8% 则全清仓至下月恢复） |

---

## 二、目录结构

```
ETF_Portfolio_Backtest/
├── config.py                   # ⭐ 全局配置（资产池、策略权重、EMA/MACD参数、起点终点、费率）
├── download_data.py            # 从 akshare 下载行情到 data/raw/
├── clean_data.py               # 清洗、复权
├── signals.py                  # EMA8/13、MACD 信号计算
├── strategy4.py                # 4 池选股（N/K/O/A 各选近5日涨幅第一）
├── portfolio.py                # 回测引擎：hold / EMA-state / MACD-state
├── rebalance.py                # 调仓执行（含手续费、100股取整）
├── metrics.py                  # 绩效统计（年化、Sharpe、Calmar、MDD、换手率等）
├── strategies.py                # 入口：main.py 调 run_all()
├── main.py                     # python main.py 跑策略1~4
│
├── s8_engine.py                # S8风 回测引擎（外层兼容副本，供 s8_export.py / s8_server.py import；运行时不用它）
├── on_run_py/                  # ⭐ 运行时策略插槽：必须且只能有 1 个 .py 文件（当前 s8_engine.py = S8风 月线风控）
│   └── s8_engine.py            # ⭐ 网站日报实际加载的策略文件（换策略只替换此文件）
├── s8_export.py                # ⭐ 导出回测 JSON（静态托管用）
├── s8_server.py                # ⭐ S8 HTTP 接口（零依赖，标准库）
├── web/s8.json                 # 导出产物：s8_export.py 生成
│
├── data/
│   ├── raw/{code}.csv          # 23 只 ETF 原始行情（从东方财富/腾讯下载）
│   └── processed/              # 复权价格、收益率等中间文件
│
├── results/reports/
│   ├── 大表_合并_20261207.md   # ⭐ 最终产物：19 列完整策略对比大表（严格单表格式）
│   ├── strategy_metrics.csv    # 各策略关键指标
│   ├── strategy_nav.csv        # 每日净值
│   ├── strategy_trades.csv     # 交易明细
│   └── ...
│
├── .venv/                      # Python 3.11 虚拟环境
│
└── _tmp_*.py / _diag_*.py      # ⚠️ 大量一次性调试/实验脚本，可忽略
```

### 哪些脚本是"正经代码"？（除了 .venv 和 `_tmp_` / `_diag_`）

- `config.py`、`signals.py`、`strategy4.py`、`portfolio.py`、`rebalance.py`、`metrics.py`、`strategies.py`、`main.py`、`download_data.py`、`clean_data.py`

### 哪些是当前主线脚本？

- `_tmp_regen_all.py` — 跑全部 16 个策略，返回 `results` dict 和输入数组
- `_tmp_search.py` — 包含通用回测函数 `simulate_general`（策略4+系列用的引擎）
- `_tmp_s8_4.py` — 在 `simulate_general` 基础上加月内熔断 → `simulate_general_with_freeze`
- `_tmp_s8_4_bigtable.py` — ⭐ **当前大表生成器**（已内含所有 19 列：原 16 + S8 + 两基准 + S8-4/6/8）
- `s8_engine.py` / `s8_export.py` / `s8_server.py` — ⭐ **网站集成用**，只依赖 config/strategy4/metrics/signals，可脱离 `_tmp_*` 独立运行

---

## 三、依赖 & 运行

```powershell
# 环境：Python 3.11 + 本目录 .venv
.\.venv\Scripts\python.exe main.py                   # 跑策略1~4 基准

# 下载行情（已有文件自动跳过）
.\.venv\Scripts\python.exe download_data.py           # 原 4 只 ETF
.\.venv\Scripts\python.exe download_data.py strategy  # 策略 4 选股池

# 回测全部策略 + 生成大表
.\.venv\Scripts\python.exe _tmp_s8_4_bigtable.py      # 大表 19 列，严格单表
```

关键依赖：`pandas`, `numpy`, `akshare`, `matplotlib`

---

## 四、策略核心逻辑速查

### 策略 1~3：手动 EMA 状态机（signals.py + portfolio.py）

- 每个资产算 `EMA_fast=8` 和 `EMA_slow=13`，EMA8 > EMA13 → state=1，否则 state=0
- MACD 版再加一个 `MACD(6,13,5)` > 0 → state=1
- 调仓：T 日收盘算 state，T+1 开盘按 `权重 × state × nav_open` 下单

### 策略 4+ 系列：通用引擎 simulate_general（_tmp_search.py）

三层叠加：
1. **底仓 base_weights × base_scales**（底仓 + 可选缩放因子，如 S8 费半底仓用 MA32 缩放）
2. **中线层**：4 池各选近 5 日涨幅第一（周频），按周线 EMA/MACD state 缩放
3. **短线层**：同 4 池，日频选股 + 日线 EMA/MACD state
4. **补仓层 sweep_code + sweep_gate**：当底/中/短没配满时，用某只标的补满；也可 gate 关闭时自动清掉补仓层

### 策略 S8：费半过滤 + 纳指门控补仓

```python
BASE = "513100"       # 纳指 ETF
FEE  = "501225"       # 费半 ETF

# 底仓：20% 纳指 + 30% 费半（费半底仓用 MA32 缩放）
fee_scale = rule_signal(frames[FEE]["close"], calendar, dates, ("ma", 32))  # 1 if close > MA32, else 0
base_weights = {BASE: 0.20, FEE: 0.30}
base_scales  = {FEE: fee_scale}

# 补仓层：纳指 日线 EMA8/13 门控（注意是日K，不是月线/周线）
sweep_code = BASE
sweep_gate = rule_signal(frames[BASE]["close"], calendar, dates, ("ema", 8, 13))
# 条件是 513100 日收盘价 > EMA8 且 > EMA13（两条同时站上）
# 信号 T 日收盘算，T+1 开盘执行；门控关闭时补仓层全部卖出，现金留着
```

### 策略 S8-4/6/8：月内回撤熔断

在 `simulate_general_with_freeze` 里加一个每月重置的 `month_peak`：
- 每日收盘后：算 NAV / month_peak - 1，若 ≤ 阈值（-4%/-6%/-8%）→ 设 `frozen=True`
- frozen 期间：所有调仓跳过，全部持仓按市价卖出 → 全现金 CASH=1.0
- 下一个自然月第一天：自动解冻 → 恢复正常交易

---

## 五、资产池 & ETF 代码表

| 类别 | 代码 | 名称 | 用在哪个策略 |
|------|------|------|-------------|
| **纳指** | 513100 | 纳指ETF | 全策略底/补/100%基准 |
| **费半** | 501225 | 费半ETF | S8 底 + 中线 N 池 + S6/7 底 |
| **韩半** | 513310 | 韩国半导体ETF | 中线 N 池、短线 |
| **日2** | 513880 | 日经ETF | 中线 N 池、短线 |
| **纳生** | 513290 | 纳斯达克生物科技ETF | 中线 N 池、短线 |
| **科50** | 515980 | 科创50ETF | 中线 K 池、短线 |
| **机** | 159770 | 机器人ETF | 中线 K 池、短线 |
| **半** | 512480 | 半导体ETF | 中线 K 池、短线 |
| **wti** | 160723 | 华宝油气LOF | 原油 O 池 |
| **xop** | 513350 | 标普油气上游ETF | 原油 O 池 |
| **中油** | 561760 | 中油ETF **（替代原 931248 指数）** | 原油 O 池 |
| **xau** | 518880 | 黄金ETF | 黄金 A 池 |
| **金股** | 517520 | 黄金股ETF | 黄金 A 池 |
| **xag** | 161226 | 白银LOF | 黄金 A 池 |

### 资产类别汇总（用于期末权重分类）

- **纳指** = {513100}
- **科技** = {501225, 513880, 513310, 513290, 159770, 512480, 515980}
- **原油** = {160723, 513350, 561760}
- **黄金** = {518880, 517520, 161226}
- **现金** = CASH

---

## 六、大表格式规范

大表在 `results/reports/大表_合并_20261207.md`，**严格单表格式**：
- 表头 1 行、分隔线 1 行、数据 74 行；**不能有空行、不能拆成两个表、不能有第二个表头**
- 第一行（表头）和第一列（行标签）**绝对不能改顺序或改名**
- 新增策略只能**在最后一列追加**，不能插在中间或改已有列的顺序
- 行顺序（从上到下）：平均年化 → 最大回撤 → 操作方法 a/b/c/备注 → 区间起点/终点/周期 → 净值收益 → 回撤起止/恢复 → Calmar/Sharpe/Sortino → 最长水下/期末仍水下 → 平均仓位/现金/持仓数 → 买卖次数/换手率 → 单日最佳/最差/胜率 → 年度最佳/最差/胜率 → 期末权重-纳指/科技/原油/黄金/现金 → a/b/c 子仓年化 → 期末仓位（按费半→日2→韩半→...→纳指 顺序）→ 次日仓位（同上）

---

## 七、历史踩坑速记

| 坑 | 解决 |
|----|------|
| `931248` 是中证原油指数，**不可交易** | 换用 `561760` 中油 ETF（2024-04-29 上市） |
| 早于 561760 上市日的原油数据 NaN | **统一起点 = 2024-05-20** |
| PowerShell 里 `.venv\Scripts\python` 不生效 | 必须用 `.venv\Scripts\python.exe`（加 `.exe`） |
| `pip install` 在 PowerShell 下报 PSExecutionPolicy | 用 `.\.venv\Scripts\python.exe -m pip install xxx` 代替 `pip install xxx` |
| 大表拆成两个 md 表（空行 / 两个表头） | **所有行拼一个 `|` 分隔的 markdown 表，不能有空行** |
| `stats` key 不一致：`final_capital` vs `final_nav` | 当前统一用 `final_nav`（但脚本里有些地方还在用 `final_capital`，注意兼容） |
| S2/S3 在 2026-12-07 全空仓 | 是真实信号——月线/周线 EMA state 全 0（2026-11-30 起纳指 EMA8 < EMA13），不是 bug |
| 熔断解冻后首日不能再触发熔断 | 解冻日是新月份第一天，month_peak 重置为当日 NAV，需要在 simulate_general_with_freeze 里正确处理跨月重置 |

---

## 八、如果你要加新策略变体

最短路径：

```python
# 1. 在 _tmp_s8_4_bigtable.py 里，先跑原有全部策略
#    results, dates = RA.run_all()

# 2. 用 simulate_general_with_freeze（或 simulate_general）加一个变体
results["新策略名_标签"] = simulate_general_with_freeze(
    open_df, close_df, dates, mid_sel, short_sel,
    daily_macd, weekly_macd,
    "short_tag", {BASE: 0.20, FEE: 0.30},
    base_scales={FEE: fee_scale.to_numpy()},
    sweep_code=BASE, sweep_gate=base_gate,
    monthly_mdd_threshold=-0.06,  # 想加月4就 -0.04，月8就 -0.08
)

# 3. 在 NAMES / SLEEVE / PROJ_CFG / OP 四个字典里各追加一行
#    （格式见现有条目，直接抄）

# 4. 运行：生成完整大表
python _tmp_s8_4_bigtable.py
```

---

## 九、当前最佳策略 S8 复盘

截至 2026-12-07，S8 原版：

| 指标 | 值 |
|------|-----|
| 平均年化 | 36.63% |
| CAGR | 42.37% |
| 最大回撤 | **-13.08%**（所有主动策略里最小） |
| Sharpe | **1.622**（最高） |
| Calmar | **3.239**（最高） |
| 最长水下 | 131 天 |
| 期末净值 | ¥246,084（666 交易日） |

S8-4/6/8 熔断全部比原版差——因为月内 -13% 已经够低了，额外的 -4/-6/-8% 触发频率太高（666 天里月 4% 触发 14 次），频繁清仓重建反而伤害收益。

**结论**：如果接受 -13% 的 MDD，S8 原版就是最优解。如果一定要加熔断，-8% 阈值比 -4% 好一半。

---

## 十、网站集成（S8）

已把 S8 从 `_tmp_*` 临时脚本里抽成三个独立文件，只依赖 `config / strategy4 / metrics / signals`，不依赖任何临时脚本。

### 1. 三个文件的分工

| 文件 | 作用 |
|------|------|
| `s8_engine.py` | 回测引擎。`run()` 返回可直接 `json.dumps` 的字典；`run_variant("s8-4")` 切变体；`latest_only()` 轻量版 |
| `s8_export.py` | 跑一次回测并把 JSON 写到 `web/s8.json`，用于**静态托管**（无需后端） |
| `s8_server.py` | 标准库 HTTP 服务（零依赖），提供 REST 接口，用于**动态后端** |

### 2. 两种接法

**A. 静态托管（推荐，适合 traesite 这类静态站点）**

```powershell
.\.venv\Scripts\python.exe s8_export.py --pretty          # -> web/s8.json (约 206 KB)
```

把 `web/s8.json` 上传到站点，前端直接 `fetch('/data/s8.json')`。

**B. 动态接口（需要 Python 常驻）**

```powershell
.\.venv\Scripts\python.exe s8_server.py --port 8099
```

| 接口 | 返回 |
|------|------|
| `GET /api/health` | 服务状态 |
| `GET /api/s8/metrics` | 绩效指标 + meta |
| `GET /api/s8/nav` | 666 个净值点 |
| `GET /api/s8/positions` | 每日持仓权重 |
| `GET /api/s8/latest` | 最新持仓 + 次日目标（含长/中/短/补仓分层） |
| `GET /api/s8/trades` | 逐笔交割单 |
| `GET /api/s8/all` | 完整载荷 |

所有接口带 `Access-Control-Allow-Origin: *`，支持 `?variant=s8-4|s8-6|s8-8`。

### 3. JSON 结构（前端契约）

```jsonc
{
  "strategy": "S8",
  "meta": { "start": "2024-05-20", "end": "2026-12-07", "next_date": "2026-12-08",
            "trading_days": 666, "initial_capital": 100000, "final_nav": 246083.56,
            "fee_rate": 0.00012, "lot_size": 100, "rules": {...} },
  "metrics": { "avg_annual_return": 0.3663, "cagr": 0.4237, "max_drawdown": -0.1308,
               "sharpe": 1.622, "calmar": 3.239, ... },        // 31 个字段，小数形式
  "yearly": [ { "year": 2024, "return": 0.0548 }, ... ],
  "nav": [ { "date": "2024-05-20", "nav": 99997.61 }, ... ],   // 666 点
  "positions_daily": [ { "date": "...", "513100": 0.2, "CASH": 0.55 }, ... ],

  "latest": {                     // 2026-12-07 收盘实际持仓
    "date": "2026-12-07", "nav": 246083.56,
    "positions": { "513100": {"alias":"ndx","name":"纳指ETF","weight":0.127}, ... },
    "by_category": { "NASDAQ": 0.127, "TECH": 0.1977, "OIL": 0.0246,
                     "GOLD": 0.0247, "CASH": 0.6259 },
    "layers": { "base": {...}, "mid": {...}, "short": {...}, "sweep": {...}, "cash": 0.6259 }
  },

  "next": {                       // 2026-12-08 开盘目标
    "date": "2026-12-08", "gate_on": false,
    "layers": {
      "base":  [ {"code":"513100","alias":"ndx","weight":0.20,"enabled":true}, ... ],
      "mid":   [ {"pool":"N","code":"513310","state":0.5,"quota":0.20,"weight":0.10}, ... ],
      "short": [ {"pool":"N","code":"513310","state":1.0,"quota":0.025,"weight":0.025}, ... ],
      "sweep": [ {"code":"513100","weight":0.0,"enabled":false}, ... ]
    },
    "layer_totals": { "base": 0.20, "mid": 0.15, "short": 0.10, "sweep": 0.0 },
    "targets": { "513100": 0.20, "513310": 0.125, "512480": 0.075, ... },
    "by_category": { "NASDAQ": 0.20, "TECH": 0.20, "OIL": 0.025, "GOLD": 0.025, "CASH": 0.55 },
    "total_position": 0.45, "cash": 0.55
  },
  "freeze": { "enabled": false, "events": [], "frozen_days": 0 }
}
```

> 所有比例都是 **0~1 小数**，前端展示时自己乘 100；`metrics` 里 NaN 已转成 `null`。

### 4. 前端最小示例

```javascript
const data = await (await fetch('/data/s8.json')).json();
console.log(data.metrics.avg_annual_return);   // 0.3663
// 画净值曲线
new Chart(ctx, { type: 'line', data: {
  labels: data.nav.map(p => p.date),
  datasets: [{ data: data.nav.map(p => p.nav) }]
}});
// 次日目标分层
data.next.layers.base.forEach(x => console.log(x.name, x.weight));
```

### 5. 修改参数

- 区间 / 费率 / 初始资金：改 `config.py`（`START_DATE`、`END_DATE`、`FEE_RATE`、`INITIAL_CAPITAL`）
- 底仓权重、MA 窗口、EMA 参数：改 `s8_engine.py` 顶部常量（`BASE_WEIGHTS`、`FEE_MA_WINDOW`、`GATE_EMA_FAST/SLOW`）
- 加新变体：`s8_engine.run(monthly_mdd_threshold=...)`，或 `s8_export.py --variant` / `s8_server.py?variant=`

---

*最后更新：2026-12-08*

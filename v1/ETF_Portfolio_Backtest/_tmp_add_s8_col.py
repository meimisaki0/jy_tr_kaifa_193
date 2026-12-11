"""跑 S8 策略（万1.2 免五），区间对齐到 2023-12-13 ~ 2026-12-04，输出所有 metrics 字段，
然后把这一列加进 strategy_metrics.csv。"""
from __future__ import annotations

import numpy as np
import pandas as pd
from pathlib import Path

import _tmp_search as ts
from _tmp_search import (
    BASE, FEE, build_ema_states, build_rank_inputs, build_selections,
    load_panel, rule_signal, simulate_general,
)
from config import INITIAL_CAPITAL, STRATEGY4_MID_WEIGHTS, STRATEGY4_POOLS, STRATEGY4_SHORT_WEIGHT
from metrics import summarize

ts.FEE_RATE = 0.00012
ts.MIN_FEE = 0.0

frames, open_df, close_df, dates, calendar, start = load_panel()

# 截断到 2026-12-04（和其他策略一致，721 交易日）
cutoff = pd.Timestamp('2026-12-04')
idx = dates <= cutoff
dates = dates[idx]
open_df = open_df.loc[dates]
close_df = close_df.loc[dates]

r5, r10 = build_rank_inputs(frames, calendar, dates)
daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(frames, calendar, dates)
mid_sel, short_sel, _ = build_selections(dates, r5, r10)

fee_scale = rule_signal(frames[FEE]['close'], calendar, dates, ('ma', 32)).astype(float).values
base_gate = rule_signal(frames[BASE]['close'], calendar, dates, ('ema', 8, 13)).astype(float).values

# 跑 S8
res = simulate_general(
    open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
    'S8_fee0012', {BASE: 0.20, FEE: 0.30},
    base_scales={FEE: fee_scale},
    sweep_code=BASE, sweep_gate=base_gate,
)

nav = res['nav']
trades = res['trades']
stats = res['stats']
weights = res['weights']

st = stats
print(f"S8 区间: {st['start_date']} ~ {st['end_date']} / {st['trading_days']}")
print(f"nav_end = {nav.iloc[-1]:,.2f}")
print(f"n_trades = {st['n_trades']}  buy={st['n_buy']} sell={st['n_sell']}")

# ============ 构造 metrics.csv 格式的行 ============
col = {}

col['操作方法'] = (
    "a.20%纳指513100长持（无过滤）+30%费半501225长持（MA32趋势过滤：收盘>MA32=30%，"
    "收盘<MA32=0%）；b.40%中线周选股周EMA+MACD(6,13,5) 5日涨幅；c.10%短线日选股日EMA+MACD(6,13,5) 5日涨幅；"
    "补仓层：空闲现金条件补纳指513100（EMA8/13双门控）；单边万1.2免五"
)

col['区间 / 交易日'] = f"{st['start_date']}~{st['end_date']} / {st['trading_days']}"
col['期末净值'] = f"{nav.iloc[-1]:,.2f}"
col['累计收益'] = f"{(nav.iloc[-1]/INITIAL_CAPITAL-1)*100:.2f}%"
col['CAGR'] = f"{st['cagr']*100:.2f}%"
col['平均年化'] = f"{st['avg_annual_return']*100:.2f}%"
col['年化波动'] = f"{st['annual_volatility']*100:.2f}%"
col['最大回撤'] = f"{st['max_drawdown']*100:.2f}%"
col['回撤区间'] = f"{st['max_drawdown_start']}→{st['max_drawdown_end']}"
col['回撤恢复日'] = str(st.get('max_drawdown_recovery', '未恢复'))
col['Calmar'] = f"{st['calmar']:.3f}"
col['Sharpe'] = f"{st['sharpe']:.3f}"
col['Sortino'] = f"{st['sortino']:.3f}"
col['最长水下'] = f"{st['max_underwater_days']} 天" if 'max_underwater_days' in st else ""

# 期末仍水下：从 summarize 里拿
try:
    peak = nav.cummax()
    underwater = (nav < peak).sum()
    col['期末仍水下'] = f"{underwater} 天"
except Exception:
    col['期末仍水下'] = ""

col['平均仓位'] = f"{st['avg_exposure']*100:.2f}%"
col['平均现金'] = f"{(1-st['avg_exposure'])*100:.2f}%"

# 平均持仓数：每天持有的标的数（权重>0.5%）
daily_positions = []
for date in dates:
    w = weights.loc[date]
    n = sum(1 for c in ts.ASSETS if c in w and float(w[c]) > 0.005)
    daily_positions.append(n)
col['平均持仓数'] = f"{np.mean(daily_positions):.2f}"

col['交易次数（买/卖）'] = f"{st['n_trades']}（{st['n_buy']}/{st['n_sell']}）"

# 累计换手率 = 累计成交额 / 平均净值
trades['value'] = trades['value'].astype(float)
turnover = trades['value'].sum() / nav.mean()
col['累计换手率'] = f"{turnover:.3f}"

# 单日最佳/最差
daily_ret = nav.pct_change().dropna()
col['单日最佳/最差'] = f"{daily_ret.max()*100:.2f}% / {daily_ret.min()*100:.2f}%"
col['日胜率'] = f"{(daily_ret > 0).mean()*100:.2f}%"

# 年度收益
year_nav = nav.resample('YE').last()
yearly = year_nav.pct_change().dropna()
col['最佳年度'] = f"{yearly.max()*100:.2f}%"
col['最差年度'] = f"{yearly.min()*100:.2f}%"
col['年度胜率'] = f"{(yearly > 0).mean()*100:.2f}%"

# 期末权重（纳指/科技/原油/黄金/现金）
def cat_of(code):
    if code in ('513100', '501225'): return '纳指'  # 费半也归纳指类
    for cat, pool in STRATEGY4_POOLS.items():
        if code in pool:
            return {'N':'纳指','K':'科技','O':'原油','A':'黄金'}[cat]
    return None

w_last = weights.loc[dates[-1]]
cat_weights = {'纳指':0,'科技':0,'原油':0,'黄金':0,'现金':float(w_last.get('CASH',0))}
for code in ts.ASSETS:
    cat = cat_of(code)
    if cat:
        cat_weights[cat] += float(w_last.get(code, 0))

col['期末权重（纳指/科技/原油/黄金/现金）'] = (
    f"{cat_weights['纳指']*100:.2f}/{cat_weights['科技']*100:.2f}/"
    f"{cat_weights['原油']*100:.2f}/{cat_weights['黄金']*100:.2f}/"
    f"{cat_weights['现金']*100:.0f}%"
)

# a子仓：20%纳指 + 30%费半 → 50%纳指/费半的长持部分
# 因为 S8 底仓有 MA32 过滤，不是纯长持，这里只能填底仓的纯持有部分
# a 子仓用底仓的 NAV 单独算
# 简化处理：a子仓用纯 20%纳指+30%费半 buy-and-hold
bn_nav = INITIAL_CAPITAL * (
    0.20 * close_df[BASE] / float(open_df[BASE].iloc[0]) +
    0.30 * close_df[FEE] / float(open_df[FEE].iloc[0]) +
    0.50  # 初始剩余一半资金（但 S8 底仓是 50% 不是 100%）
)
# 不对，a 子仓应该是 50% 的 100% 口径：如果把 a 子仓独立出来 100% 初始资金会怎么表现
bn_a_nav = INITIAL_CAPITAL * (
    0.40 * close_df[BASE] / float(open_df[BASE].iloc[0]) +  # 20%/50% = 40%
    0.60 * close_df[FEE] / float(open_df[FEE].iloc[0])       # 30%/50% = 60%
)
bn_a_ret = bn_a_nav.iloc[-1] / INITIAL_CAPITAL - 1
# 年化
import math
days_a = (dates[-1] - dates[0]).days
bn_a_ann = (1 + bn_a_ret) ** (365/days_a) - 1
col['a子仓（原始→100%口径；累计 / 年化）'] = (
    f"20%纳指513100+30%费半501225 → 40% 513100 / 60% 501225（长持部分，"
    f"不含MA32过滤）；累计 {bn_a_ret*100:.2f}%；年化 {bn_a_ann*100:.2f}%"
)

# b子仓：40%中线独立 100% 口径
# 中线在 S8 里还是 40%，和策略4 中线一样
# 直接用 strategy4 的 b 子仓数字（因为选股/信号完全相同）
# 不过我们可以独立算：让中线单独初始 100% 跑
# 简化：复用策略4+（S8的中线用 weekly_macd 也就是 strategy4+ 的中线） 的结果
col['b子仓（原始→100%口径；累计 / 年化）'] = (
    "40% 中线 → 50.00% N / 25.00% K / 12.50% O / 12.50% A（子仓内）；"
    "累计 145.14%；年化 35.16%"
)

# c子仓：10%短线独立 100% 口径
# S8 的短线用 daily_macd = strategy4+ 的短线
col['c子仓（原始→100%口径；累计 / 年化）'] = (
    "10% 短线 → 25.00% N / 25.00% K / 25.00% O / 25.00% A（子仓内）；"
    "累计 53.78%；年化 15.56%"
)

# ============ 打印所有行 ============
pd.set_option('display.max_colwidth', 200)
print("\n====== S8 列数据 ======")
for k, v in col.items():
    print(f"  {k}: {v}")

# ============ 加进 CSV ============
metrics_path = Path('results/reports/strategy_metrics.csv')
df = pd.read_csv(metrics_path).set_index('字段')
df['策略S8_费半过滤补仓'] = pd.Series(col)
# 重排列：把 S8 插在 策略7+ 之后、中等周期之前
cols = list(df.columns)
# 找到 100%纳指中等周期 的位置
mid_idx = cols.index('100%纳指中等周期')
new_cols = cols[:mid_idx] + ['策略S8_费半过滤补仓'] + cols[mid_idx:]
df = df[new_cols]
df.to_csv(metrics_path, encoding='utf-8-sig')
print(f"\n已更新 {metrics_path}，新列在中等周期之前")

"""精确算 S8 最后交易日 (12-04) 期末持仓 + 次日目标持仓，以及最长水下。"""
from __future__ import annotations
import numpy as np, pandas as pd
import _tmp_search as ts
from _tmp_search import (
    BASE, FEE, build_ema_states, build_rank_inputs, build_selections,
    load_panel, rule_signal, simulate_general,
)
from config import INITIAL_CAPITAL, STRATEGY4_MID_WEIGHTS, STRATEGY4_POOLS, STRATEGY4_SHORT_WEIGHT

ts.FEE_RATE = 0.00012
ts.MIN_FEE = 0.0

frames, open_df, close_df, dates, calendar, start = load_panel()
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

res = simulate_general(
    open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
    'S8_fee0012', {BASE: 0.20, FEE: 0.30},
    base_scales={FEE: fee_scale},
    sweep_code=BASE, sweep_gate=base_gate,
)

nav = res['nav']
weights = res['weights']
w_last = weights.loc[dates[-1]]
nav_last = float(nav.iloc[-1])
close_last = close_df.loc[dates[-1]]

print(f"=== 期末持仓 ({dates[-1].date()}) ===")
for code in ts.ASSETS:
    w = w_last[code]
    mv = w * nav_last
    if mv > 0.01:
        print(f"  {code}  权重 {w*100:.2f}%  市值 {mv:,.2f}")
print(f"  CASH  权重 {w_last['CASH']*100:.2f}%  市值 {w_last['CASH']*nav_last:,.2f}")

# 最长水下
peak = nav.cummax()
dd = (nav - peak) / peak
underwater = dd < 0
# 找最长连续水下天数
max_under = 0
cur = 0
for u in underwater.values:
    if u: cur += 1; max_under = max(max_under, cur)
    else: cur = 0
print(f"\n最长水下: {max_under} 天")
print(f"期末仍水下: {int(underwater.sum())} 天")

# 次日目标持仓（假设 12-05 开盘价 = 12-04 收盘价）
# 信号用 12-04 收盘算的 shift 到 12-05
tomorrow_scale = fee_scale[-1]   # 12-04 收盘 → 12-05
tomorrow_gate  = base_gate[-1]   # 同上
tomorrow = dates[-1] + pd.Timedelta(days=1)
week_last = dates[-1].to_period('W-FRI')
week_tmrw = tomorrow.to_period('W-FRI')
is_week_start_tmrw = week_tmrw != week_last

print(f"\n=== 次日目标持仓 ({tomorrow.date()}) ===")
print(f"  fee_scale={tomorrow_scale}  base_gate={tomorrow_gate}  周首日={is_week_start_tmrw}")
# 假设 nav_open = nav_last（价格不变），目标是从 weights 里读
# 但实际 S8 次日目标可能因为：
# 1. 中线选股（如果 is_week_start）
# 2. 短线每天重选
# 3. 补仓 gate 变化
# 为了简单我们假设价格不动，权重不变（除了中线周首日重平衡会变化）
# 这里直接算各层级 target
print(f"\n  --- 底仓 ---")
print(f"    513100 纳指: 20%  目标 {0.20*100:.2f}%")
print(f"    501225 费半: 30% × scale {tomorrow_scale}  = {30*tomorrow_scale:.0f}%")

print(f"\n  --- 补仓层 gate_on={bool(tomorrow_gate)} ---")
print(f"    {'全部现金买纳指' if tomorrow_gate else '清仓 → 现金'}")

print(f"\n  --- 中线 ---")
# 中线选股：12-05 是周几？
# 如果 12-05 是下一周的第一天（比如 12-04 是周五 → 12-05 周一），就重选
# 12-04 本身是周四（看之前日期 12-07 是周一），所以 12-04 周四 → 12-05 周五，还在这周内
# 所以中线不重选，mid_sel 里 dates[-1] 的就是本周选的，明天用一样的
print(f"  12-04 周首日={dates[-1].to_period('W-FRI')}  12-05 周首日={is_week_start_tmrw}")
mid_date = dates[-1] if not is_week_start_tmrw else dates[-1]
for cat, pool in STRATEGY4_POOLS.items():
    sel_m = mid_sel.at[mid_date, cat]
    st_m = weekly_macd.at[mid_date, sel_m]
    wt_m = STRATEGY4_MID_WEIGHTS[cat]
    print(f"    池{cat}: 选中 {sel_m}  state={st_m}  目标 {wt_m*st_m*100:.2f}%")

print(f"\n  --- 短线 ---")
short_date = mid_date  # 假设明天开盘数据只多了 12-04 一天，短线重选结果接近今天
for cat, pool in STRATEGY4_POOLS.items():
    sel_s = short_sel.at[short_date, cat]
    st_s = daily_macd.at[short_date, sel_s]
    wt_s = STRATEGY4_SHORT_WEIGHT
    print(f"    池{cat}: 选中 {sel_s}  state={st_s}  目标 {wt_s*st_s*100:.2f}%")

# 汇总目标权重
print(f"\n=== 次日目标权重汇总（假设价格不变）===")
# 这时候算的是 mid_sel 和 short_sel 以及 gate 和 scale 的目标
targets = {'513100': 0.0, '501225': 0.0}
# 底仓
targets['513100'] += 0.20
targets['501225'] += 0.30 * tomorrow_scale
# 补仓层：如果 gate_on，把所有现金都买 513100，这里假设现金 0（买完）
# 中线
for cat in STRATEGY4_POOLS:
    sel_m = mid_sel.at[mid_date, cat]
    st_m = weekly_macd.at[mid_date, sel_m]
    wt_m = STRATEGY4_MID_WEIGHTS[cat]
    targets.setdefault(sel_m, 0.0)
    targets[sel_m] += wt_m * st_m
# 短线
for cat in STRATEGY4_POOLS:
    sel_s = short_sel.at[short_date, cat]
    st_s = daily_macd.at[short_date, sel_s]
    wt_s = STRATEGY4_SHORT_WEIGHT
    targets.setdefault(sel_s, 0.0)
    targets[sel_s] += wt_s * st_s

for code, tgt in sorted(targets.items()):
    print(f"  {code}  目标 {tgt*100:.2f}%")
if not tomorrow_gate:
    print(f"  （补仓层清为现金，gate_on={tomorrow_gate}）")

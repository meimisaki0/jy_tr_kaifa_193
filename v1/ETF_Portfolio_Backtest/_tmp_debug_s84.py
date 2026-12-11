"""诊断 S8-4 的 NAV 走势和熔断状态"""
import numpy as np
import pandas as pd
from _tmp_s8_4 import simulate_general_with_freeze
from _tmp_regen_all import build_inputs
from _tmp_search import rule_signal, BASE, FEE
from strategy4 import STRATEGY4_MID_WEIGHTS, STRATEGY4_SHORT_WEIGHT
from config import STRATEGY4_POOLS

(frames, open_df, close_df, dates, calendar, start,
 daily_state, weekly_state, daily_macd, weekly_macd,
 mid_sel, short_sel) = build_inputs()

fee_scale = rule_signal(frames[FEE]["close"], calendar, dates, ("ma", 32)).astype(float)
base_gate = rule_signal(frames[BASE]["close"], calendar, dates, ("ema", 8, 13)).to_numpy()

r = simulate_general_with_freeze(
    open_df, close_df, dates, mid_sel, short_sel,
    daily_macd, weekly_macd,
    "S8-4", {BASE: 0.20, FEE: 0.30},
    base_scales={FEE: fee_scale.to_numpy()}, sweep_code=BASE, sweep_gate=base_gate,
    monthly_mdd_threshold=-0.04,
)

nav = r["nav"]
weights = r["weights"]

# 找最大回撤区间
peak = nav.cummax()
dd = nav / peak - 1.0
print(f"\n最大回撤: {dd.min()*100:.2f}%")
mdd_end = dd.idxmin()
mdd_start = nav[:mdd_end].idxmax()
print(f"回撤区间: {mdd_start.date()} ~ {mdd_end.date()}")
print(f"回撤起始 NAV: {nav[mdd_start]:,.0f} → 终止 NAV: {nav[mdd_end]:,.0f}")

# 打印每个月的 NAV 走势（缩成每月一行）
print("\n=== 每月 NAV 概览 ===")
for ym, grp in nav.groupby([nav.index.year, nav.index.month]):
    peak_m = grp.cummax()
    dd_m = grp / peak_m - 1.0
    frozen = "❄️FROZEN" if (dd_m <= -0.04).any() else ""
    print(f"{ym[0]}-{ym[1]:02d}: start={grp.iloc[0]:>10,.0f}  end={grp.iloc[-1]:>10,.0f}  "
          f"peak={peak_m.max():>10,.0f}  MDD={dd_m.min()*100:>7.2f}%  {frozen}")

# 打印解冻后的前几天
print("\n=== 解冻后前 5 天的 NAV 和月内回撤 ===")
# 找所有触发熔断的日子
for ym, grp in nav.groupby([nav.index.year, nav.index.month]):
    peak_m = grp.cummax()
    dd_m = grp / peak_m - 1.0
    if (dd_m <= -0.04).any():
        trigger_day = dd_m[dd_m <= -0.04].index[0]
        # 找下个月第一天
        next_month_start = pd.Timestamp(trigger_day.year, trigger_day.month, 1) + pd.DateOffset(months=1)
        next_month_start = next_month_start.normalize()
        # 找第一个 >= next_month_start 的交易日
        next_trade_days = dates[dates >= next_month_start]
        if len(next_trade_days) > 0:
            unfreeze_day = next_trade_days[0]
            # 打印解冻后 5 天
            post = nav[(nav.index >= unfreeze_day) & (nav.index <= unfreeze_day + pd.Timedelta(days=10))]
            print(f"\n{ym[0]}-{ym[1]:02d} 触发于 {trigger_day.date()}, 解冻于 {unfreeze_day.date()}")
            for d, v in post.items():
                print(f"  {d.date()}: nav={v:,.0f}")

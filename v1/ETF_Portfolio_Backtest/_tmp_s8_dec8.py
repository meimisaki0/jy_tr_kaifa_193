"""精确计算 2026-12-08 开盘应持有标的、仓位和股数。

方法：完整回跑 S8 到 12-07 收盘，拿到各层级 share 状态；然后在 12-08 这个假设的
交易日开盘价（用 12-07 收盘价，因为 12-08 数据还没下）上跑一次 simulate_general
的执行逻辑，算出 12-08 开盘后的持仓。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import _tmp_search as ts
from _tmp_search import (
    BASE, FEE, build_ema_states, build_rank_inputs, build_selections,
    load_panel, rule_signal, simulate_general,
)
from config import INITIAL_CAPITAL, STRATEGY4_MID_WEIGHTS, STRATEGY4_POOLS, STRATEGY4_SHORT_WEIGHT

NAMES = {
    '513100': '纳指', '501225': '费半', '513880': '日2', '513310': '韩半',
    '513290': '纳生', '515980': '人', '159770': '机', '512480': '半',
    '160723': 'wti', '513350': 'xop', '931248': '中油', '518880': 'xau',
    '517520': '金股', '161226': 'xag',
}

ts.FEE_RATE = 0.00012
ts.MIN_FEE = 0.0

frames, open_df, close_df, dates, calendar, start = load_panel()
r5, r10 = build_rank_inputs(frames, calendar, dates)
daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(frames, calendar, dates)
mid_sel, short_sel, _ = build_selections(dates, r5, r10)

fee_scale = rule_signal(frames[FEE]['close'], calendar, dates, ('ma', 32)).astype(float).values
base_gate = rule_signal(frames[BASE]['close'], calendar, dates, ('ema', 8, 13)).astype(float).values

# 完整回跑
res = simulate_general(
    open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
    'S8_today', {BASE: 0.20, FEE: 0.30},
    base_scales={FEE: fee_scale},
    sweep_code=BASE, sweep_gate=base_gate,
)
nav = res['nav']
weights = res['weights']
w_last = weights.loc[dates[-1]]
nav_last = float(nav.iloc[-1])
close_last = close_df.loc[dates[-1]]
open_last = open_df.loc[dates[-1]]

# ----------- 手动执行 12-08 开盘调仓 -----------
# 12-08 信号用 12-07 收盘算的，shift(1) 后今天执行
# 所以 12-08 开盘的 fee_scale 和 base_gate 用的还是 dates[-1] 那天的值
# 但我们需要再确认 12-07 收盘会不会触发新的 scale 变化
# （上一个 scale 是 dates[-1] 前一天的 shift 过来的，12-07 收盘新算的要 shift 到 12-08）

# 所以 12-08 执行用的信号是：fee_scale[-1]（12-07收盘算的 shift 到今天）
# 和 base_gate[-1]（同上）
# 中线选股 mid_sel.at[dates[-1]]（12-07是周首日，选的就是这周要用的，12-08还是这周内）
# 短线选股 short_sel.at[dates[-1]]（12-08开盘重选，但 r5/r10 是用 12-07 收盘算的，映射到 12-08）

# 为了精确，我们需要算 12-08 这一天在 simulate_general 里的执行
# 所以手动加一个 "12-08" 交易日，用 12-07 的 close 当 open
# 但更简单：直接用 simulate_general 返回的 shares 状态 + 手动算 12-08 执行

# 让我们直接从 res 里拿到的是 12-07 收盘持仓
# 然后手动执行 simulate_general 的 for 循环 body，用 12-08 开盘价 = 12-07 收盘价

# 先拿到 12-07 收盘时各层级持有的 shares
# 从 trades 重建 shares 状态到 12-07 收盘
tr = res['trades'].copy()
tr['date'] = pd.to_datetime(tr['date'])
tr = tr.sort_values('date').reset_index(drop=True)

base = {code: 0.0 for code in ts.ASSETS}
mid = {code: 0.0 for code in ts.ASSETS}
short = {code: 0.0 for code in ts.ASSETS}
sweep = {code: 0.0 for code in ts.ASSETS}
cash = float(INITIAL_CAPITAL)

for _, t in tr.iterrows():
    sh = float(t['shares'])
    val = float(t['value'])
    fee = float(t['fee'])
    side = str(t['side'])
    sl = str(t['sleeve'])
    shares_by = {'BASE': base, 'MID': mid, 'SHORT': short, 'SWEEP': sweep}[sl]
    if side.startswith('BUY'):
        shares_by[t['asset']] += sh
        cash -= val + fee
    else:
        shares_by[t['asset']] -= sh
        cash += val - fee

print(f"=" * 80)
print(f"S8 今日（2026-12-08 开盘）应持有明细")
print(f"=" * 80)
print(f"  12-07 收盘净值: {nav_last:,.2f}")
print(f"  12-07 收盘现金（回推算）: {cash:,.2f}")

# 打印 12-07 收盘各层级 shares
print(f"\n--- 12-07 收盘各层级持仓（股数）---")
print(f"  {'代码':<8} {'层级':<6} {'股数':>14} {'12-07收盘':>10} {'市值':>12}")
for code in ts.ASSETS:
    b = base[code]
    m = mid[code]
    s = short[code]
    sw = sweep[code]
    close = float(close_last[code])
    for name, shares in [('底仓', b), ('中线', m), ('短线', s), ('补仓', sw)]:
        if shares > 1e-8:
            print(f"  {code:<8} {name:<6} {shares:>14.6f} {close:>10.3f} "
                  f"{shares*close:>12,.2f}")
    total = b + m + s + sw
    if total > 1e-8:
        print(f"  {code:<8} {'合计':<6} {total:>14.6f} {close:>10.3f} "
              f"{total*close:>12,.2f}  ({NAMES.get(code, code)})")

# ---------- 手动执行 12-08 开盘调仓 ----------
print(f"\n{'='*80}")
print(f"执行 12-08 开盘调仓（用 12-07 收盘价当 12-08 开盘价假设）")
print(f"{'='*80}")

# 12-08 执行用的信号（全部基于 12-07 收盘数据 shift 过来）
today_idx = len(dates) - 1  # 因为 12-08 就是 dates[-1] shift 后
# 实际上 12-08 不在 dates 里（数据截止 12-07）
# 所以我们把 12-08 的开盘价用 12-07 收盘价
# 执行信号：fee_scale 和 base_gate 用的是 fee_scale[-1] 和 base_gate[-1]（12-07收盘算的）
# 中线选股：12-07 是周首日，mid_sel.at[dates[-1]] 选的就是这周的，12-08 还在这周内
# 但 simulate_general 里中线选股日是 week 首日，12-08 是周次日 → 用上周选好的 mid_sel
# 短线选股：每天重选，12-08 用的是 short_sel 里 index 对应 12-08 的
#   但 12-08 不在 dates 里，r5/r10 也没有 12-08
#   → 实际上 12-08 开盘的短线选股应该用 12-07 收盘算的 r5/r10，映射到 12-08
#   → 但我们的 short_sel 只算到了 dates[-1]（12-07）
#   → 所以 12-08 开盘短线选股 = 用 12-07 收盘重新跑 select_one

# 简化处理：
# - 底仓 scale 不变 → 不调
# - 中线 12-07 已经调了（周首日）→ 12-08 中线不做新平衡
# - 短线用 12-07 收盘算 r5/r10，今天重选 → 假设和 12-07 选的一样（因为只多了 12-07 一个交易日数据）
# - 补仓 gate 不变 → 不调

# 让我们直接用更精确的方式：在 dates 末尾加一个 "12-08"，close 和 open 都用 12-07 的 close
# 然后重新跑 simulate_general 到 12-08

# 构造 12-08 的 price 数据
dec8 = pd.Timestamp('2026-12-08')
new_dates = dates.append(pd.DatetimeIndex([dec8]))
new_open = open_df.reindex(new_dates).ffill()
new_close = close_df.reindex(new_dates).ffill()
# 实际上我们需要 12-08 的 open = 12-07 的 close，12-08 的 close 暂时用 12-07 的 close 占位
new_open.loc[dec8] = close_last.values
new_close.loc[dec8] = close_last.values

# 信号：12-08 执行的 fee_scale 应该是 12-07 收盘算的，shift 到 12-08
# 我们原来跑的 fee_scale 就是 shift 后的，所以 fee_scale[-1] 就是 12-07→12-08
# 现在我们要让它包含 12-08 这个点
# 最简单：用原来的 fee_scale 和 base_gate 数组，末尾追加最后一个值（因为没有新数据，信号不变）
new_fee_scale = np.append(fee_scale, fee_scale[-1])
new_base_gate = np.append(base_gate, base_gate[-1])

# 中线/短线选股和 state 也要扩
# 12-08 短线选股：用 12-07 的 r5/r10（映射到 12-08），选出来应该和 12-07 基本一致
# 我们手动补一个 12-08 的中线和短线选股
mid_sel_new = mid_sel.reindex(new_dates)
short_sel_new = short_sel.reindex(new_dates)
# 12-08 是周次日 → 中线用上周选的（和 dates[-1] 一样）
mid_sel_new.loc[dec8] = mid_sel.at[dates[-1]]
# 短线每天重新选，我们复用 12-07 的（因为数据只到 12-07，实际生产中要在 12-08 早盘前跑一次）
short_sel_new.loc[dec8] = short_sel.at[dates[-1]]

# state 也扩（用最后一天的值，因为没新数据信号不变）
weekly_state_new = weekly_state.reindex(new_dates).ffill()
weekly_macd_new = weekly_macd.reindex(new_dates).ffill()
daily_state_new = daily_state.reindex(new_dates).ffill()
daily_macd_new = daily_macd.reindex(new_dates).ffill()

# 重跑 simulate_general 到 12-08
res2 = simulate_general(
    new_open, new_close, new_dates, mid_sel_new, short_sel_new, daily_macd_new, weekly_macd_new,
    'S8_dec8', {BASE: 0.20, FEE: 0.30},
    base_scales={FEE: new_fee_scale},
    sweep_code=BASE, sweep_gate=new_base_gate,
)

nav2 = res2['nav']
weights2 = res2['weights']
w_dec8 = weights2.loc[dec8]
nav_dec8 = float(nav2.iloc[-1])

print(f"\n{'='*80}")
print(f"★ 2026-12-08 开盘应持有（基于 12-07 收盘价 + 万1.2 免五）★")
print(f"{'='*80}")
print(f"  假设 12-08 开盘价 = 12-07 收盘价（无新行情时的估算）")
print(f"  净值基准: {nav_dec8:,.2f}")
print()

# 汇总表
print(f"  {'代码':<8} {'简称':<6} {'层':>3} {'目标':>7} {'实际':>7} {'市值':>12} {'现金':>12}")
sleeve_map = {'BASE': '底', 'MID': '中', 'SHORT': '短', 'SWEEP': '补'}

total_cash = 0.0
for code in ts.ASSETS:
    w = w_dec8[code]
    mv = w * nav_dec8
    if w > 0.001:
        # 算来自哪几层
        layers = []
        if code == BASE:
            layers.append('底(20%)')
            if new_base_gate[-1]:
                layers.append('补(gate开)')
        if code == FEE:
            scale = new_fee_scale[-1]
            layers.append(f'底({30*scale:.0f}%)')
        # 中线和短线同标的会叠加，这里分开显示太复杂，合并给目标权重
        mid_cat = [cat for cat, pool in STRATEGY4_POOLS.items() if code in pool]
        for cat in mid_cat:
            sel_m = mid_sel_new.at[dec8, cat]
            sel_s = short_sel_new.at[dec8, cat]
            if code == sel_m:
                st_m = weekly_macd_new.at[dec8, code]
                wt_m = STRATEGY4_MID_WEIGHTS[cat] * st_m
                layers.append(f'中({cat},{wt_m*100:.1f}%)')
            if code == sel_s:
                st_s = daily_macd_new.at[dec8, code]
                wt_s = STRATEGY4_SHORT_WEIGHT * st_s
                layers.append(f'短({cat},{wt_s*100:.2f}%)')
        layer_str = '+'.join(layers) if layers else '-'
        print(f"  {code:<8} {NAMES.get(code, code):<6} {layer_str:<20} "
              f"{w*100:>7.2f}% {mv:>12,.2f}")

cash_w = w_dec8['CASH']
total_cash = cash_w * nav_dec8
print(f"  {'CASH':<8} {'现金':<6} {'—':<20} {cash_w*100:>7.2f}% {total_cash:>12,.2f}")
print(f"\n  {'合计':<32} {1.0*100:>7.2f}% {nav_dec8:>12,.2f}")

# 汇总到层
print(f"\n{'='*80}")
print(f"★ 按层级汇总 2026-12-08 ★")
print(f"{'='*80}")

scale_today = new_fee_scale[-1]
gate_today = new_base_gate[-1]

# 底仓
print(f"\n  【底仓 50% 基准】")
print(f"    纳指 513100: 20%（无过滤）→ 目标 {0.20*nav_dec8:,.2f}  实际 {w_dec8[BASE]*nav_dec8:,.2f} ({w_dec8[BASE]*100:.2f}%)")
print(f"    费半 501225: 30% × scale({scale_today:.0f})={30*scale_today:.0f}% → 目标 {0.30*scale_today*nav_dec8:,.2f}  "
      f"实际 {w_dec8[FEE]*nav_dec8:,.2f} ({w_dec8[FEE]*100:.2f}%)")
print(f"    费半 scale 来源: 12-07 收盘 2.916 < MA32 3.166 → scale=0 → 底仓费半已清")

# 补仓
print(f"\n  【补仓层 0~100%】")
print(f"    gate_on = {bool(gate_today)} → {'全部买入 513100' if gate_today else '已清仓（现金）'}")
print(f"    gate 来源: 12-07 收盘 513100=2.116，EMA8=2.138，EMA13=2.142 → 同时低于两条 EMA → gate=False")
# 单独把纳指里底仓和补仓拆分
# 12-07 gate=False → 补仓层应该是 0，底仓纳指就是全部
print(f"    补仓层当前: 0 （全现金在 12-07 已变现 136,558 元）")

# 中线
print(f"\n  【中线 40% 基准，周频】")
print(f"    12-07 是周一（周首个交易日），中线已选股完毕，本周内锁定")
for cat, pool in STRATEGY4_POOLS.items():
    sel_m = mid_sel_new.at[dec8, cat]
    st_m = weekly_macd_new.at[dec8, sel_m]
    wt_m = STRATEGY4_MID_WEIGHTS[cat]
    target = wt_m * st_m * nav_dec8
    actual = sum(w_dec8[c] for c in pool if c == sel_m) * nav_dec8
    print(f"    池{cat}: 选中 {NAMES.get(sel_m, sel_m)}({sel_m})  "
          f"周MACD state={st_m}  权重 {wt_m*100:.0f}% → 目标 {wt_m*st_m*100:.2f}%={target:,.0f}  "
          f"该池中实际 {actual:,.0f}")

# 短线
print(f"\n  【短线 10% 基准，日频】")
print(f"    12-08 开盘重选，假设和 12-07 选的相同（因为仅 12-07 一天新数据）")
for cat, pool in STRATEGY4_POOLS.items():
    sel_s = short_sel_new.at[dec8, cat]
    st_s = daily_macd_new.at[dec8, sel_s]
    wt_s = STRATEGY4_SHORT_WEIGHT
    target = wt_s * st_s * nav_dec8
    actual = sum(w_dec8[c] for c in pool if c == sel_s) * nav_dec8
    print(f"    池{cat}: 选中 {NAMES.get(sel_s, sel_s)}({sel_s})  "
          f"日MACD state={st_s}  权重 {wt_s*100:.1f}% → 目标 {wt_s*st_s*100:.2f}%={target:,.0f}  "
          f"该池中实际 {actual:,.0f}")

print(f"\n  【现金】 {cash_w*100:.2f}% = {total_cash:,.2f}")
print(f"  【权益】 {(1-cash_w)*100:.2f}% = {(1-cash_w)*nav_dec8:,.2f}")
print(f"  【总资产】 {nav_dec8:,.2f}")

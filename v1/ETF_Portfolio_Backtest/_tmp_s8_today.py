"""打印 S8 最后一个交易日每一层级、每一标的的完整调仓链路。"""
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
    '517520': '金股', '161226': 'xag', 'CASH': '现金',
}

ts.FEE_RATE = 0.00012
ts.MIN_FEE = 0.0

frames, open_df, close_df, dates, calendar, start = load_panel()
r5, r10 = build_rank_inputs(frames, calendar, dates)
daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(frames, calendar, dates)
mid_sel, short_sel, _ = build_selections(dates, r5, r10)

fee_scale = rule_signal(frames[FEE]['close'], calendar, dates, ('ma', 32)).astype(float).values
base_gate = rule_signal(frames[BASE]['close'], calendar, dates, ('ema', 8, 13)).astype(float).values

# 找最后一个交易日
last = dates[-1]
prev = dates[-2]

print(f"=" * 80)
print(f"S8 仓位诊断  |  数据截止最后交易日: {last.date()}  |  共 {len(dates)} 个交易日")
print(f"  今天 (2026-12-08) 是周一，策略在 {last.date()} 收盘后算信号，今天开盘执行")
print(f"=" * 80)

# ---------------- 1. 前一日收盘价 ----------------
print(f"\n【1】{prev.date()} vs {last.date()} 收盘价（所有标的）")
print(f"{'代码':<8} {'简称':<6} {prev.date()}收盘 {last.date()}收盘  涨跌幅")
close_prev = close_df.loc[prev]
close_last = close_df.loc[last]
open_last = open_df.loc[last]
for code in ts.ASSETS:
    cp = close_prev[code]
    cl = close_last[code]
    chg = (cl / cp - 1) * 100 if cp and cl else 0
    print(f"{code:<8} {NAMES.get(code, code):<6} {cp:>10.3f} {cl:>10.3f}  {chg:>+7.2f}%")

# ---------------- 2. 费半 MA32 ----------------
print(f"\n【2】费半 (501225) MA32 趋势过滤")
fee_close = frames[FEE]['close']
ma32 = fee_close.rolling(32).mean()
# 今天执行用的是 last-1 日收盘算的
fee_close_t2 = fee_close.loc[prev]
fee_ma32_t2 = ma32.loc[prev]
fee_close_t1 = fee_close.loc[last]
fee_ma32_t1 = ma32.loc[last]
print(f"  {prev.date()} 收盘 501225 = {fee_close_t2:.3f}  MA32 = {fee_ma32_t2:.3f}  "
      f"收盘 > MA32 = {fee_close_t2 > fee_ma32_t2} → scale = {fee_scale[-2]}")
print(f"  {last.date()} 收盘 501225 = {fee_close_t1:.3f}  MA32 = {fee_ma32_t1:.3f}  "
      f"收盘 > MA32 = {fee_close_t1 > fee_ma32_t1} → scale = {fee_scale[-1]}")
# 今天 (12-08) 执行用的是 last (12-07) 收盘算的 scale，shift 到 12-08
print(f"  → 今天 12-08 开盘使用的费半底仓 scale = {fee_scale[-1]}")

# ---------------- 3. 纳指 EMA8/13 补仓门 ----------------
print(f"\n【3】纳指 (513100) EMA8/13 补仓门控")
base_close = frames[BASE]['close']
ema8 = base_close.ewm(span=8, adjust=False).mean()
ema13 = base_close.ewm(span=13, adjust=False).mean()
# 补仓门信号本身就是 daily_macd 之外的另一个规则信号
print(f"  {prev.date()} 收盘 513100 = {base_close.loc[prev]:.3f}  "
      f"EMA8 = {ema8.loc[prev]:.3f}  EMA13 = {ema13.loc[prev]:.3f}")
print(f"         同时 > EMA8 & EMA13 = "
      f"{base_close.loc[prev] > ema8.loc[prev] and base_close.loc[prev] > ema13.loc[prev]}")
print(f"  {last.date()} 收盘 513100 = {base_close.loc[last]:.3f}  "
      f"EMA8 = {ema8.loc[last]:.3f}  EMA13 = {ema13.loc[last]:.3f}")
print(f"         同时 > EMA8 & EMA13 = "
      f"{base_close.loc[last] > ema8.loc[last] and base_close.loc[last] > ema13.loc[last]}")
print(f"  → 今天 12-08 开盘补仓门 gate_on = {base_gate[-1]}")

# ---------------- 4. 选股结果 ----------------
print(f"\n【4】选股结果（中线=上周选的，短线=今天开盘选）")
week_last = last.to_period('W-FRI')
week_prev = prev.to_period('W-FRI')
is_week_start_last = week_last != week_prev
print(f"  {last.date()} 是否中线选股日(周首个交易日)? {is_week_start_last}")

print(f"\n  === 中线（周频，每周首个交易日选，一周内不变）===")
for cat, pool in STRATEGY4_POOLS.items():
    sel = mid_sel.at[last, cat]
    state = weekly_macd.at[last, sel]
    w = STRATEGY4_MID_WEIGHTS[cat]
    print(f"  池 {cat}: {NAMES.get(sel, sel)}({sel})  "
          f"权重 {w*100:.0f}%  周MACD state = {state}  "
          f"→ 目标仓位 = {w*100:.0f}% × {state*100:.0f}% = {w*state*100:.1f}%")

print(f"\n  === 短线（日频，每天开盘重选）===")
for cat, pool in STRATEGY4_POOLS.items():
    sel = short_sel.at[last, cat]
    state = daily_macd.at[last, sel]
    w = STRATEGY4_SHORT_WEIGHT
    print(f"  池 {cat}: {NAMES.get(sel, sel)}({sel})  "
          f"权重 {w*100:.1f}%  日MACD state = {state}  "
          f"→ 目标仓位 = {w*100:.1f}% × {state*100:.0f}% = {w*state*100:.2f}%")

# ---------------- 5. 完整回跑 ----------------
print(f"\n【5】完整回跑 S8（万1.2 免五），提取最后一天全部中间状态")
res = simulate_general(
    open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
    'S8_diag', {BASE: 0.20, FEE: 0.30},
    base_scales={FEE: fee_scale},
    sweep_code=BASE, sweep_gate=base_gate,
)
nav = res['nav']
weights = res['weights']
trades = res['trades']

# 取最后一天的权重
w_last = weights.loc[last]
print(f"\n  {last.date()} 收盘后各标的权重（按收盘市值）")
print(f"  {'代码':<8} {'简称':<6} {'权重':>8} {'市值(元)':>12}")
for code in ts.ASSETS:
    w = w_last[code]
    if w > 0.001:
        print(f"  {code:<8} {NAMES.get(code, code):<6} {w*100:>7.2f}% {w*nav.iloc[-1]:>12,.2f}")
cash_w = w_last['CASH']
print(f"  {'CASH':<8} {'现金':<6} {cash_w*100:>7.2f}% {cash_w*nav.iloc[-1]:>12,.2f}")

# ---------------- 6. 最后一个交易日发生的交易 ----------------
tr_last = trades[pd.to_datetime(trades['date']) == last].copy()
tr_last['value'] = tr_last['value'].astype(float)
tr_last['fee'] = tr_last['fee'].astype(float)
tr_last['sleeve'] = tr_last['sleeve'].astype(str)
tr_last['side'] = tr_last['side'].astype(str)

print(f"\n【6】{last.date()} 当天发生的调仓交易（{len(tr_last)} 笔）")
if len(tr_last) == 0:
    print("  无交易")
else:
    print(f"  {'层级':<6} {'方向':<10} {'代码':<8} {'简称':<6} {'成交额':>10} {'费用':>8}")
    sleeve_map = {'BASE': '底仓', 'MID': '中线', 'SHORT': '短线', 'SWEEP': '补仓'}
    for _, t in tr_last.iterrows():
        sl = sleeve_map.get(t['sleeve'], t['sleeve'])
        print(f"  {sl:<6} {t['side']:<10} {t['asset']:<8} "
              f"{NAMES.get(t['asset'], t['asset']):<6} "
              f"{t['value']:>10,.2f} {t['fee']:>8,.2f}")

# ---------------- 7. 最近5个交易日交易 ----------------
print(f"\n【7】最近5个交易日全部调仓交易明细")
trades_dt = pd.to_datetime(trades['date'])
mask = trades_dt >= dates[-5]
tr_recent = trades[mask].copy()
tr_recent['date'] = trades_dt[mask]
tr_recent['value'] = tr_recent['value'].astype(float)
tr_recent['fee'] = tr_recent['fee'].astype(float)
print(f"  共 {len(tr_recent)} 笔")
print(f"  {'日期':<12} {'层级':<6} {'方向':<10} {'代码':<8} {'简称':<6} {'金额':>10} {'费用':>8}")
sleeve_map = {'BASE': '底仓', 'MID': '中线', 'SHORT': '短线', 'SWEEP': '补仓'}
for _, t in tr_recent.sort_values(['date', 'sleeve']).iterrows():
    sl = sleeve_map.get(str(t['sleeve']), str(t['sleeve']))
    print(f"  {str(t['date'].date()):<12} {sl:<6} {str(t['side']):<10} {t['asset']:<8} "
          f"{NAMES.get(t['asset'], t['asset']):<6} {float(t['value']):>10,.2f} {float(t['fee']):>8,.2f}")

# ---------------- 8. 各层级当前持仓拆解 ----------------
print(f"\n【8】各层级（底仓/中线/短线/补仓）在最后一天的目标 vs 实际")

# 重新跑一次 simulate_general 但加 print 太麻烦，直接用 target 函数复算
# 底仓
scale_last = float(fee_scale[-1])
base_targets = {BASE: 0.20, FEE: 0.30 * scale_last}
print(f"  --- 底仓 ---")
for code, wt in base_targets.items():
    act = w_last[code]
    print(f"    {NAMES.get(code, code)}({code})  基准权重 {wt*100:.1f}%  "
          f"实际权重 {act*100:.2f}%  差额 {(act-wt)*100:+.2f}pp  底仓不每日调，允许漂移")

print(f"\n  --- 补仓层 gate_on={base_gate[-1]} ---")
# 补仓层只有 BASE
# 如果 gate on，目标是把所有现金都买入 BASE
# 如果 gate off，目标是 0
gate = bool(base_gate[-1])
print(f"    gate_on={gate}  → 补仓层目标 {'全仓纳指' if gate else '清仓为现金'}")

print(f"\n  --- 中线（周频）---")
for cat, pool in STRATEGY4_POOLS.items():
    sel = mid_sel.at[last, cat]
    state = float(weekly_macd.at[last, sel])
    w = STRATEGY4_MID_WEIGHTS[cat]
    target = w * state
    # 该池所有标的实际权重之和
    act = sum(w_last[c] for c in pool)
    sel_act = w_last[sel]
    print(f"    池{cat}: 选中 {NAMES.get(sel, sel)}({sel})  周MACD state={state}  "
          f"目标 {target*100:.2f}%  选中实际 {sel_act*100:.2f}%  池内合计 {act*100:.2f}%")

print(f"\n  --- 短线（日频）---")
for cat, pool in STRATEGY4_POOLS.items():
    sel = short_sel.at[last, cat]
    state = float(daily_macd.at[last, sel])
    w = STRATEGY4_SHORT_WEIGHT
    target = w * state
    act = sum(w_last[c] for c in pool)
    sel_act = w_last[sel]
    print(f"    池{cat}: 选中 {NAMES.get(sel, sel)}({sel})  日MACD state={state}  "
          f"目标 {target*100:.2f}%  选中实际 {sel_act*100:.2f}%  池内合计 {act*100:.2f}%")

print(f"\n【9】最终汇总")
print(f"  期末净值: {nav.iloc[-1]:,.2f}")
print(f"  累计收益: {(nav.iloc[-1]/INITIAL_CAPITAL-1)*100:.2f}%")
print(f"  平均仓位: {(1 - cash_w)*100:.2f}%")
print(f"  现金占比: {cash_w*100:.2f}%")
print(f"  交易笔数: {len(trades)}")

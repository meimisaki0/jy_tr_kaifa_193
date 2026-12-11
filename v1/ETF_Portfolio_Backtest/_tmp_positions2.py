import pandas as pd
from _tmp_search import (
    ASSETS, BASE, FEE, build_ema_states, build_rank_inputs,
    build_selections, load_panel, rule_signal, simulate_general,
)

NAMES = {
    '513100':'纳指','501225':'费半','513880':'日2','513310':'韩半','513290':'纳生',
    '515980':'人','159770':'机','512480':'半','160723':'wti','513350':'xop',
    '931248':'中油','518880':'xau','517520':'金股','161226':'xag','CASH':'现金',
}

frames, open_df, close_df, dates, calendar, start = load_panel()

cut = pd.Timestamp('2026-12-07')
nxt = pd.Timestamp('2026-12-08')

# 期末截到 12-07 收盘；8 日没有行情时，用 12-07 收盘价近似 12-08 开盘价
proxy_open = close_df.loc[cut].copy()

for code in list(frames):
    frames[code] = frames[code][frames[code].index <= cut].copy()
    frames[code].loc[nxt] = {'open': proxy_open[code], 'close': proxy_open[code]}
    frames[code] = frames[code].sort_index()

calendar = calendar[calendar <= cut].union(pd.DatetimeIndex([nxt])).sort_values()
dates = dates[dates <= cut].union(pd.DatetimeIndex([nxt])).sort_values()
open_df = open_df.loc[dates[dates <= cut]].reindex(dates)
close_df = close_df.loc[dates[dates <= cut]].reindex(dates)
open_df.loc[nxt] = proxy_open
close_df.loc[nxt] = proxy_open

r5, r10 = build_rank_inputs(frames, calendar, dates)
daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(
    frames, calendar, dates)
mid_sel, short_sel, _ = build_selections(dates, r5, r10)

fee_scale = rule_signal(frames[FEE]['close'], calendar, dates, ('ma', 32)).astype(float)
base_gate = rule_signal(frames[BASE]['close'], calendar, dates, ('ema', 8, 13))

res = simulate_general(
    open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
    'S8', {BASE: 0.20, FEE: 0.30},
    base_scales={FEE: fee_scale.to_numpy()},
    sweep_code=BASE, sweep_gate=base_gate.to_numpy(),
)
w = res['weights']
last = w.loc[cut]
nxtw = w.loc[nxt]

print(f"period_end={cut.date()}  next_open={nxt.date()}  (12-08 行情未发布，开盘价按 12-07 收盘近似)")
print(f"fee_MA32_for_1208_open={bool(fee_scale.loc[nxt])}  base_EMA8_13_for_1208_open={bool(base_gate.loc[nxt])}")
print("\ncode,name,1207_close_after_rebalance,1208_open_after_operation,diff")
for code in ASSETS + ['CASH']:
    t = float(last[code]) * 100
    n = float(nxtw[code]) * 100
    print(f"{code},{NAMES.get(code, code)},{t:.2f}%,{n:.2f}%,{n-t:+.2f}pp")

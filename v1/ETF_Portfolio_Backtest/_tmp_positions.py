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
extra = pd.Timestamp('2026-12-07')
for code in list(frames):
    df = frames[code].copy()
    if extra not in df.index:
        row = df.iloc[-1]
        df = pd.concat([df, pd.DataFrame([{'open': row['close'], 'close': row['close']}],
                                         index=[extra])])
        frames[code] = df.sort_index()
calendar = calendar.union(pd.DatetimeIndex([extra])).sort_values()
dates = dates.union(pd.DatetimeIndex([extra])).sort_values()
open_df = open_df.reindex(dates)
close_df = close_df.reindex(dates)
open_df.loc[extra] = close_df.iloc[-2]
close_df.loc[extra] = close_df.iloc[-2]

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
today_col = w.columns[-2]  # not used
last = w.iloc[-2]            # 2026-12-04 收盘持仓
nxt = w.iloc[-1]             # 2026-12-07 开盘目标（价格按 12-04 收盘近似）

print(f"last_close_date={w.index[-2].date()}  next_open_date={w.index[-1].date()}")
print(f"fee_MA32_on_next={bool(fee_scale.iloc[-1])}  base_EMA8_13_on_next={bool(base_gate.iloc[-1])}")
print("\ncode,name,today_close,next_open_target")
rows = []
for code in ASSETS + ['CASH']:
    t = float(last[code]) * 100
    n = float(nxt[code]) * 100
    rows.append((code, NAMES.get(code, code), t, n, n - t))
for code, nm, t, n, d in rows:
    print(f"{code},{nm},{t:.2f}%,{n:.2f}%,{d:+.2f}pp")

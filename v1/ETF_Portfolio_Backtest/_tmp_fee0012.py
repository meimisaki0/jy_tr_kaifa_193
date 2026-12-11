import pandas as pd

import _tmp_search as ts
from _tmp_search import BASE, FEE, build_ema_states, build_rank_inputs, build_selections, load_panel, rule_signal, simulate_general

RATE = 0.00012  # 万1.2

frames, open_df, close_df, dates, calendar, start = load_panel()
r5, r10 = build_rank_inputs(frames, calendar, dates)
daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(frames, calendar, dates)
mid_sel, short_sel, _ = build_selections(dates, r5, r10)
fee_scale = rule_signal(frames[FEE]['close'], calendar, dates, ('ma', 32)).astype(float)
base_gate = rule_signal(frames[BASE]['close'], calendar, dates, ('ema', 8, 13))

old = ts.FEE_RATE
ts.FEE_RATE = RATE
res = simulate_general(
    open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
    'S8_fee0012', {BASE: 0.20, FEE: 0.30},
    base_scales={FEE: fee_scale.to_numpy()},
    sweep_code=BASE, sweep_gate=base_gate.to_numpy(),
)
ts.FEE_RATE = old
s = res['stats']
print(f"rate={RATE:.5%}  avgAnn={s['avg_annual_return']:.4%}  CAGR={s['cagr']:.4%}  "
      f"MDD={s['max_drawdown']:.4%}  Calmar={s['calmar']:.3f}  Sharpe={s['sharpe']:.3f}  "
      f"Sortino={s['sortino']:.3f}  trades={s['n_trades']}")

tr = res['trades']
total_fee = tr['fee'].sum()
print(f"total_fee_rate_only={total_fee:,.2f}")

ledger = pd.read_csv('_tmp_final_trades.csv')
value = ledger['value'].astype(float)
fee_rate = value * RATE
fee_min5 = value.map(lambda v: max(v * RATE, 5.0))
extra = (fee_min5 - fee_rate).sum()
print(f"ledger_trades={len(ledger)}")
print(f"fee_rate_only_ledger={fee_rate.sum():,.2f}")
print(f"fee_min5_ledger={fee_min5.sum():,.2f}")
print(f"min5_extra={extra:,.2f}")
print(f"min5_extra_pct_nav={extra / 269928.48:.4%}")

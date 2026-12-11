import _tmp_search as ts
from _tmp_search import BASE, FEE, build_ema_states, build_rank_inputs, build_selections, load_panel, rule_signal, simulate_general

RATE = 0.00012
frames, open_df, close_df, dates, calendar, start = load_panel()
r5, r10 = build_rank_inputs(frames, calendar, dates)
_, _, daily_macd, weekly_macd = build_ema_states(frames, calendar, dates)
mid_sel, short_sel, _ = build_selections(dates, r5, r10)
fee_scale = rule_signal(frames[FEE]['close'], calendar, dates, ('ma', 32)).astype(float)
base_gate = rule_signal(frames[BASE]['close'], calendar, dates, ('ema', 8, 13))


def run(rate, min_fee, name):
    old_rate, old_min = ts.FEE_RATE, ts.MIN_FEE
    ts.FEE_RATE, ts.MIN_FEE = rate, min_fee
    try:
        r = simulate_general(
            open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
            name, {BASE: 0.20, FEE: 0.30},
            base_scales={FEE: fee_scale.to_numpy()},
            sweep_code=BASE, sweep_gate=base_gate.to_numpy(),
        )
    finally:
        ts.FEE_RATE, ts.MIN_FEE = old_rate, old_min
    return r


for min_fee in [0.0, 5.0]:
    r = run(RATE, min_fee, f'S8_fee0012_min{min_fee}')
    s = r['stats']
    print(f"min_fee={min_fee:>4.1f}  avgAnn={s['avg_annual_return']:.4%}  CAGR={s['cagr']:.4%}  "
          f"MDD={s['max_drawdown']:.4%}  Calmar={s['calmar']:.3f}  Sharpe={s['sharpe']:.3f}  "
          f"Sortino={s['sortino']:.3f}  trades={s['n_trades']}  fee={r['trades']['fee'].sum():,.2f}")

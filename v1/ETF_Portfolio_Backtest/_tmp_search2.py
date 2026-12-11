"""第二阶段：在首轮最优附近做稳健性网格，并加入 513100 底仓过滤。"""

from __future__ import annotations

import itertools
import sys
import time

import numpy as np
import pandas as pd

from config import STRATEGY4_BASE_CODE, STRATEGY4_MID_WEIGHTS
from _tmp_search import (
    BASE,
    FEE,
    rule_signal,
    simulate_general,
    build_ema_states,
    build_rank_inputs,
    build_selections,
    load_panel,
)

RESULTS_CSV = "_tmp_search2_results.csv"


def main():
    t0 = time.time()
    frames, open_df, close_df, dates, calendar, start = load_panel()
    r5, r10 = build_rank_inputs(frames, calendar, dates)
    daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(
        frames, calendar, dates)
    mid_sel, short_sel, _ = build_selections(dates, r5, r10)
    print(f"区间 {dates[0].date()} ~ {dates[-1].date()}  {len(dates)} 交易日")

    close_map = {code: frames[code]["close"] for code in (BASE, FEE)}
    cache = {}

    def sig(code, rule):
        key = (code, tuple(rule))
        if key not in cache:
            cache[key] = rule_signal(close_map[code], calendar, dates, rule).to_numpy()
        return cache[key]

    base_splits = [
        ("20B30F", 0.20, 0.30),
        ("22.5B27.5F", 0.225, 0.275),
        ("25B25F", 0.25, 0.25),
        ("27.5B22.5F", 0.275, 0.225),
        ("30B20F", 0.30, 0.20),
    ]
    fee_filters = [
        ("MA25", ("ma", 25)),
        ("MA28", ("ma", 28)),
        ("MA30", ("ma", 30)),
        ("MA32", ("ma", 32)),
        ("MA35", ("ma", 35)),
        ("MA40", ("ma", 40)),
        ("EMA8/20", ("ema", 8, 20)),
        ("EMA10/30", ("ema", 10, 30)),
    ]
    sweeps = [
        ("nosweep", None, None, True),
        ("swB_D8/13", BASE, ("ema", 8, 13), True),
        ("swB_MA20", BASE, ("ma", 20), True),
        ("swB_W8/13", BASE, ("weekly_state", 8, 13), True),
        ("swB_D8/13_hold", BASE, ("ema", 8, 13), False),
        ("swB_always", BASE, ("none",), True),
    ]

    rows = []
    if "2b" in sys.argv:
        df = pd.read_csv(RESULTS_CSV)
    else:
        for (bv, bw_b, bw_f), (fn, frule), (sn, s_code, s_rule, s_exit) in itertools.product(
            base_splits, fee_filters, sweeps
        ):
            fee_sig = sig(FEE, frule).astype(float)
            scales = {FEE: fee_sig}
            sw_gate = sig(BASE, s_rule) if s_code else None
            name = f"{bv}|{fn}_s0|{sn}"
            r = simulate_general(
                open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
                name, {BASE: bw_b, FEE: bw_f}, base_scales=scales,
                sweep_code=s_code, sweep_gate=sw_gate, sweep_exit=s_exit,
            )
            st = r["stats"]
            rows.append({
                "name": name, "base": bv, "filter": fn, "sweep": sn,
                "avg_annual": st["avg_annual_return"], "cagr": st["cagr"],
                "mdd": st["max_drawdown"], "calmar": st["calmar"],
                "sharpe": st["sharpe"], "sortino": st["sortino"],
                "avg_exposure": st["avg_exposure"], "n_trades": st["n_trades"],
            })
        df = pd.DataFrame(rows)
        df.to_csv(RESULTS_CSV, index=False, encoding="utf-8-sig")
        print(f"stage2A 完成 {len(df)} 组合 ({time.time()-t0:.1f}s)")
        report(df)

    # stage 2B: 在 stage2A 前 8 名上叠加 513100 底仓过滤
    top = df[(df.avg_annual >= 0.30) & (df.mdd >= -0.16)]
    top = top.sort_values("calmar", ascending=False).head(8)
    base_filters = [
        ("none", None, 1.0),
        ("B_MA30_s.5", ("ma", 30), 0.5),
        ("B_MA30_s0", ("ma", 30), 0.0),
        ("B_MA60_s.5", ("ma", 60), 0.5),
        ("B_MA20_s.5", ("ma", 20), 0.5),
    ]
    rows_b = []
    for _, r0 in top.iterrows():
        bv = r0["base"]
        bw_b, bw_f = {
            "20B30F": (0.20, 0.30), "22.5B27.5F": (0.225, 0.275),
            "25B25F": (0.25, 0.25), "27.5B22.5F": (0.275, 0.225),
            "30B20F": (0.30, 0.20),
        }[bv]
        fn = r0["filter"]
        frule = {k: v for k, v in fee_filters}[fn]
        sn = r0["sweep"]
        s_code, s_rule, s_exit = next(
            (c, r_, e) for n, c, r_, e in sweeps if n == sn)
        fee_sig = sig(FEE, frule).astype(float)
        sw_gate = sig(BASE, s_rule) if s_code else None
        for bf_name, bf_rule, bf_scale in base_filters:
            scales = {FEE: fee_sig}
            if bf_rule is not None:
                bsig = sig(BASE, bf_rule).astype(float)
                scales[BASE] = bsig if bf_scale >= 1.0 else np.where(
                    bsig > 0.5, 1.0, bf_scale)
            name = f"{bv}|{fn}_s0|{sn}|{bf_name}"
            rb = simulate_general(
                open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
                name, {BASE: bw_b, FEE: bw_f}, base_scales=scales,
                sweep_code=s_code, sweep_gate=sw_gate, sweep_exit=s_exit,
            )
            st = rb["stats"]
            rows_b.append({
                "name": name, "base": bv, "filter": fn, "sweep": sn,
                "avg_annual": st["avg_annual_return"], "cagr": st["cagr"],
                "mdd": st["max_drawdown"], "calmar": st["calmar"],
                "sharpe": st["sharpe"], "sortino": st["sortino"],
                "avg_exposure": st["avg_exposure"], "n_trades": st["n_trades"],
            })
    df_b = pd.DataFrame(rows_b)
    df_b.to_csv("_tmp_search2b_results.csv", index=False, encoding="utf-8-sig")
    print(f"\nstage2B 完成 {len(df_b)} 组合 ({time.time()-t0:.1f}s)")
    report(df_b)


def report(df):
    ok = df[(df.avg_annual >= 0.30) & (df.mdd >= -0.16)]
    print(f"满足约束: {len(ok)}/{len(df)}")
    for _, r in ok.sort_values("calmar", ascending=False).head(20).iterrows():
        print(f"{r['name']:40s} ann={r['avg_annual']*100:6.2f} mdd={r['mdd']*100:7.2f} "
              f"Cal={r['calmar']:4.2f} Sh={r['sharpe']:4.2f} So={r['sortino']:4.2f} "
              f"exp={r['avg_exposure']*100:5.1f} n={r['n_trades']}")


if __name__ == "__main__":
    main()

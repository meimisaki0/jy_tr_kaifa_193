"""最终验证：确认选定策略在统一区间上的完整指标与稳健性。

选定策略（S6 家族改造）：
- 底仓 50%：20% 513100 + 30% 501225
- 501225 趋势过滤：收盘 < MA32 -> 费半底仓降为 0（现金）；>= MA32 -> 恢复 30%
- 条件补仓：仅当 513100 收盘 > EMA8 且 > EMA13，空闲现金补 513100；条件失效清空补仓
- 中线 40%：周频选股 + 周线 EMA8/13 + MACD(6,13,5)
- 短线 10%：日频选股 + 日线 EMA8/13 + MACD(6,13,5)
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from config import INITIAL_CAPITAL, STRATEGY4_BASE_CODE
from _tmp_search import (
    BASE, FEE, rule_signal, simulate_general,
    build_ema_states, build_rank_inputs, build_selections, load_panel,
)
from metrics import REPORT_FIELDS, SUMMARY_FIELDS, summarize


def build_inputs():
    frames, open_df, close_df, dates, calendar, start = load_panel()
    r5, r10 = build_rank_inputs(frames, calendar, dates)
    daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(
        frames, calendar, dates)
    mid_sel, short_sel, _ = build_selections(dates, r5, r10)
    return (frames, open_df, close_df, dates, calendar,
            daily_state, weekly_state, daily_macd, weekly_macd, mid_sel, short_sel)


def main():
    (frames, open_df, close_df, dates, calendar,
     daily_state, weekly_state, daily_macd, weekly_macd, mid_sel, short_sel) = build_inputs()

    fee_scale = rule_signal(frames[FEE]["close"], calendar, dates, ("ma", 32)).astype(float)
    base_gate = rule_signal(frames[BASE]["close"], calendar, dates, ("ema", 8, 13)).to_numpy()

    def run(scale_arr, gate_arr, name):
        return simulate_general(
            open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
            name, {BASE: 0.20, FEE: 0.30},
            base_scales={FEE: scale_arr}, sweep_code=BASE, sweep_gate=gate_arr,
        )

    result = run(fee_scale.to_numpy(), base_gate, "S8_20B30F_MA32_条件补仓")
    st = result["stats"]

    print("=" * 100)
    print(f"区间: {st['start_date']} ~ {st['end_date']}  交易日 {st['trading_days']}")
    print("=" * 100)
    for key in SUMMARY_FIELDS:
        val = st[key]
        if key in ("start_date", "end_date", "max_drawdown_start",
                   "max_drawdown_end", "max_drawdown_recovery"):
            print(f"{key:28s} {val}")
        elif key in ("trading_days", "n_trades", "n_buy", "n_sell"):
            print(f"{key:28s} {val}")
        else:
            print(f"{key:28s} {val:,.6f}")

    print("\n--- 关键约束 ---")
    print(f"平均年化 {st['avg_annual_return']*100:.2f}%  (要求 >= 30.00%)")
    print(f"最大回撤 {st['max_drawdown']*100:.2f}%  (要求 >= -16.00%)")

    print("\n--- 年度收益 ---")
    nav = result["nav"]
    year_end = nav.resample("YE").last()
    prev = year_end.shift(1)
    prev.iloc[0] = INITIAL_CAPITAL
    yearly = (year_end / prev - 1.0).dropna()
    for dt, v in yearly.items():
        print(f"{dt.year}  {v*100:7.2f}%")

    print("\n--- 对比基线（同一口径，本脚本复现）---")
    base_cfgs = [
        ("S4+ 50选技术补", {BASE: 0.50}, BASE),
        ("S5+ 50选技术不补", {BASE: 0.50}, None),
        ("S6+ 50选增强技术补", {BASE: 0.25, FEE: 0.25}, FEE),
        ("S7+ 50选增强技术不补", {BASE: 0.25, FEE: 0.25}, None),
    ]
    for nm, bw, sc in base_cfgs:
        r = simulate_general(open_df, close_df, dates, mid_sel, short_sel,
                             daily_macd, weekly_macd, nm, bw, sweep_code=sc)
        s = r["stats"]
        print(f"{nm:22s} ann={s['avg_annual_return']*100:6.2f}% CAGR={s['cagr']*100:6.2f}% "
              f"MDD={s['max_drawdown']*100:7.2f}% Cal={s['calmar']:4.2f} "
              f"Sh={s['sharpe']:4.2f} So={s['sortino']:4.2f} "
              f"exp={s['avg_exposure']*100:5.1f}% n={s['n_trades']}")

    print(f"{'S8 本策略':22s} ann={st['avg_annual_return']*100:6.2f}% CAGR={st['cagr']*100:6.2f}% "
          f"MDD={st['max_drawdown']*100:7.2f}% Cal={st['calmar']:4.2f} "
          f"Sh={st['sharpe']:4.2f} So={st['sortino']:4.2f} "
          f"exp={st['avg_exposure']*100:5.1f}% n={st['n_trades']}")

    # 稳健性：信号整体再延后 1 个交易日
    delayed_scale = np.roll(fee_scale.to_numpy(), 1)
    delayed_scale[0] = 0.0
    delayed_gate = np.roll(base_gate, 1)
    delayed_gate[0] = False
    r2 = run(delayed_scale, delayed_gate, "S8_延迟1日")
    s2 = r2["stats"]
    print("\n--- 稳健性：信号再延后 1 个交易日 ---")
    print(f"ann={s2['avg_annual_return']*100:6.2f}% CAGR={s2['cagr']*100:6.2f}% "
          f"MDD={s2['max_drawdown']*100:7.2f}% Cal={s2['calmar']:4.2f} "
          f"Sh={s2['sharpe']:4.2f} So={s2['sortino']:4.2f}")

    # 输出净值与交易供复核
    out = pd.DataFrame({
        "nav": result["nav"], "return": result["returns"],
        "exposure": 1.0 - result["weights"]["CASH"],
        "cash": result["weights"]["CASH"],
    })
    out.to_csv("_tmp_final_nav.csv", encoding="utf-8-sig", index_label="date")
    result["trades"].to_csv("_tmp_final_trades.csv", encoding="utf-8-sig", index=False)
    print("\n已输出 _tmp_final_nav.csv / _tmp_final_trades.csv")

    # 补仓/过滤动作统计
    tr = result["trades"]
    print("\n--- 交易分布 ---")
    print(tr.groupby(["sleeve", "side"]).size().to_string())


if __name__ == "__main__":
    main()

"""临时实验脚本：在统一区间上搜索满足 平均年化>=30% 且 MDD>=-16% 的策略变体。

复用 strategy4 的行情加载、排名、EMA 状态与选股结果，只替换执行层
（底仓动态缩放 + 条件补仓），不改动生产代码。
"""

from __future__ import annotations

import itertools
import sys
import time

import numpy as np
import pandas as pd

from config import (
    FEE_RATE,
    INITIAL_CAPITAL,
    STRATEGY4_BASE_CODE,
    STRATEGY4_MID_WEIGHTS,
    STRATEGY4_POOLS,
    STRATEGY4_SHORT_WEIGHT,
)
from metrics import summarize
from signals import period_action_state
from strategy4 import (
    ASSETS,
    build_ema_states,
    build_rank_inputs,
    build_selections,
    load_panel,
)

EPS = 1e-6
BASE = STRATEGY4_BASE_CODE  # 513100
FEE = "501225"  # 费半
MIN_FEE = 0.0  # 单笔最低佣金；0 表示不启用


def _fee(value: float) -> float:
    """按成交额计算单笔费用；启用最低佣金时取 max(成交额×费率, 最低佣金)。"""
    if value <= 0:
        return 0.0
    return max(value * FEE_RATE, MIN_FEE)


# ----------------------------------------------------------------------------
# 门控 / 缩放信号：只用截至 t 日收盘的信息，在 t+1 交易日开盘生效
# ----------------------------------------------------------------------------
def _to_exec(cond: pd.Series, calendar: pd.DatetimeIndex, dates: pd.DatetimeIndex,
             fill) -> pd.Series:
    """cond 为按自然交易日索引的布尔/数值信号；shift 一个交易日后再对齐到 dates。"""
    series = cond.reindex(calendar).ffill()
    usable = series.shift(1)
    out = usable.reindex(dates)
    return out.fillna(fill)


def rule_signal(close_full: pd.Series, calendar, dates, rule) -> pd.Series:
    """rule:
    ("ema", fast, slow)         收盘同时高于 EMA(fast)/EMA(slow)
    ("ema_slow", fast, slow)    收盘高于 EMA(slow)
    ("ma", n)                   收盘高于 n 日均线
    ("weekly_state", f, s)      周线 EMA8/13 状态（1/0，中间维持）
    ("monthly_state", f, s)     月线 EMA8/13 状态
    ("none",)                   恒为 True
    """
    kind = rule[0]
    if kind == "none":
        return pd.Series(True, index=dates)

    if kind == "ema":
        f, s = rule[1], rule[2]
        ef = close_full.ewm(span=f, adjust=False).mean()
        es = close_full.ewm(span=s, adjust=False).mean()
        raw = (close_full > ef) & (close_full > es)
    elif kind == "ema_slow":
        f, s = rule[1], rule[2]
        es = close_full.ewm(span=s, adjust=False).mean()
        raw = close_full > es
    elif kind == "ma":
        n = rule[1]
        raw = close_full > close_full.rolling(n).mean()
    elif kind in ("weekly_state", "monthly_state"):
        f, s = rule[1], rule[2]
        freq = "W-FRI" if kind == "weekly_state" else "ME"
        bars = close_full.resample(freq).last().dropna()
        _, state = period_action_state(bars)
        # 周期信号映射到下一交易日
        pos = calendar.searchsorted(state.index, side="right")
        valid = pos < len(calendar)
        mapped = pd.Series(state.to_numpy()[valid], index=calendar[pos[valid]])
        mapped = mapped[~mapped.index.duplicated(keep="last")].reindex(calendar).ffill()
        raw = mapped > 0.5
    else:
        raise ValueError(rule)

    return _to_exec(raw.astype(float), calendar, dates, 0.0).astype(bool)


def rule_binary(close_full, calendar, dates, rule) -> pd.Series:
    """0/1 状态序列（用于底仓缩放），无信号时按 0 处理。"""
    return rule_signal(close_full, calendar, dates, rule).astype(float)


# ----------------------------------------------------------------------------
# 通用执行层
# ----------------------------------------------------------------------------
def simulate_general(
    open_df, close_df, dates,
    mid_selection, short_selection, daily_state, weekly_state,
    name,
    base_weights,
    base_scales=None,          # dict code -> array/Series in [0,1]
    sweep_code=None,
    sweep_gate=None,           # bool array aligned to dates; None = always on
    sweep_exit=True,           # gate 关闭时是否清空补仓仓
):
    assets = ASSETS
    base = {code: 0.0 for code in assets}
    mid = {code: 0.0 for code in assets}
    short = {code: 0.0 for code in assets}
    sweep = {code: 0.0 for code in assets}
    cash = float(INITIAL_CAPITAL)
    trades = []
    nav_list, exposure_list, cash_list, weight_rows = [], [], [], []

    def held(code):
        return base[code] + mid[code] + short[code] + sweep[code]

    def record(date, sleeve, code, side, shares, price, category):
        trades.append({
            "strategy": name, "date": date, "sleeve": sleeve, "category": category,
            "asset": code, "side": side, "shares": shares, "price": price,
            "value": shares * price, "fee": _fee(shares * price),
        })

    def _lot_round(s):
        """向下取整到 100 股（1手）整数倍。"""
        return int(s // 100) * 100

    def sell(shares_by_asset, sleeve, code, desired_value, price, date, side="SELL"):
        nonlocal cash
        if pd.isna(price) or desired_value <= EPS:
            return 0.0
        target = min(desired_value / price, shares_by_asset[code])
        # 正常卖出取整到 100 股；但若剩余碎股 < 100 则一并清掉
        lot_target = _lot_round(target)
        remain = shares_by_asset[code] - target
        if lot_target >= 100:
            shares = lot_target
        else:
            shares = target  # 允许清掉最后不足100股
        if shares <= EPS:
            return 0.0
        value = shares * price
        fee = _fee(value)
        shares_by_asset[code] -= shares
        cash += value - fee
        record(date, sleeve, code, side, shares, price,
               "BASE" if sleeve == "BASE" else "SWEEP" if sleeve == "SWEEP"
               else "MID" if sleeve == "MID" else "SHORT")
        return value

    def buy(shares_by_asset, sleeve, code, desired_value, price, date):
        nonlocal cash
        if pd.isna(price) or desired_value <= EPS:
            return 0.0
        # 现金不足时先卖出补仓仓
        if sweep_code and cash + EPS < desired_value:
            if code == sweep_code:
                transfer_value = min(desired_value - cash, sweep[code] * price)
                if transfer_value > EPS:
                    transfer_shares = _lot_round(transfer_value / price)
                    if transfer_shares >= 100:
                        sweep[code] -= transfer_shares
                        shares_by_asset[code] += transfer_shares
                        desired_value -= transfer_shares * price
            else:
                base_price = float(open_df.at[date, sweep_code])
                if pd.notna(base_price):
                    sell(sweep, "SWEEP", sweep_code, desired_value - cash,
                         base_price, date, "SELL_SWEEP")
        if cash <= MIN_FEE + EPS:
            return 0.0
        spend = min(desired_value, cash / (1.0 + FEE_RATE))
        if spend * FEE_RATE < MIN_FEE:
            spend = min(desired_value, max(0.0, cash - MIN_FEE))
        if spend <= EPS:
            return 0.0
        # 100 股取整
        raw_shares = spend / price
        shares = _lot_round(raw_shares)
        if shares < 100:
            return 0.0  # 不够一手
        actual_spend = shares * price
        fee = _fee(actual_spend)
        shares_by_asset[code] += shares
        cash -= actual_spend + fee
        record(date, sleeve, code, "BUY", shares, price,
               "BASE" if sleeve == "BASE" else "SWEEP" if sleeve == "SWEEP"
               else "MID" if sleeve == "MID" else "SHORT")
        return actual_spend

    def rebalance_to(shares_by_asset, sleeve, targets, date, mark_open):
        for code in assets:
            price = open_df.at[date, code]
            if pd.isna(price):
                continue
            current = shares_by_asset[code] * price
            if current > targets.get(code, 0.0) + EPS:
                sell(shares_by_asset, sleeve, code,
                     current - targets.get(code, 0.0), float(price), date)

    def buy_underweight(shares_by_asset, sleeve, selection, states, weights,
                        date, nav_open, mark_open):
        # 与生产代码一致：按类别目标市值买入，旧标的残余仓位占用该类额度
        for category, pool in STRATEGY4_POOLS.items():
            selected = selection.at[date, category]
            weight = weights[category] if sleeve == "MID" else STRATEGY4_SHORT_WEIGHT
            target = weight * nav_open * float(states.at[date, selected])
            current = sum(shares_by_asset[code] * mark_open[code] for code in pool)
            desired = target - current
            if desired > EPS:
                buy(shares_by_asset, sleeve, selected, desired,
                    open_df.at[date, selected], date)

    def sleeve_targets(selection, states, weights, date, nav_open):
        targets = {}
        for category, pool in STRATEGY4_POOLS.items():
            selected = selection.at[date, category]
            weight = weights[category] if weights else STRATEGY4_SHORT_WEIGHT
            state = float(states.at[date, selected])
            for code in pool:
                targets[code] = weight * nav_open * state if code == selected else 0.0
        return targets

    prev_scale = {}

    for i, date in enumerate(dates):
        open_row = open_df.loc[date]
        mark_open = open_row.copy() if i == 0 else open_row.where(
            open_row.notna(), close_df.iloc[i - 1])
        nav_open = cash + sum(held(code) * mark_open[code] for code in assets)

        # 1) 底仓：仅在首日与缩放比例变化时调整，其余时间与基线一样自然漂移
        for code, w in base_weights.items():
            if w <= 0:
                continue
            scale = 1.0
            if base_scales and code in base_scales:
                scale = float(base_scales[code][i])
            changed = (i == 0) or (code not in prev_scale) or (scale != prev_scale[code])
            prev_scale[code] = scale
            if not changed:
                continue
            price = open_df.at[date, code]
            if pd.isna(price):
                continue
            target = w * scale * nav_open
            current = base[code] * price
            if current > target + EPS:
                sell(base, "BASE", code, current - target, float(price), date)
            elif target - current > EPS:
                buy(base, "BASE", code, target - current, float(price), date)

        # 2) 中线
        mid_targets = sleeve_targets(mid_selection, weekly_state,
                                     STRATEGY4_MID_WEIGHTS, date, nav_open)
        rebalance_to(mid, "MID", mid_targets, date, mark_open)
        buy_underweight(mid, "MID", mid_selection, weekly_state,
                        STRATEGY4_MID_WEIGHTS, date, nav_open, mark_open)

        # 3) 短线
        short_targets = sleeve_targets(short_selection, daily_state,
                                       None, date, nav_open)
        rebalance_to(short, "SHORT", short_targets, date, mark_open)
        buy_underweight(short, "SHORT", short_selection, daily_state,
                        None, date, nav_open, mark_open)

        # 4) 补仓
        if sweep_code:
            gate_on = True if sweep_gate is None else bool(sweep_gate[i])
            price = open_df.at[date, sweep_code]
            current = sweep[sweep_code] * price if pd.notna(price) else 0.0
            if gate_on:
                target = cash + current
                if target - current > EPS and pd.notna(price):
                    buy(sweep, "SWEEP", sweep_code, target - current, float(price), date)
            elif sweep_exit and pd.notna(price) and current > EPS:
                sell(sweep, "SWEEP", sweep_code, current, float(price), date, "SELL_SWEEP")

        close = close_df.loc[date]
        nav = cash + sum(held(code) * close[code] for code in assets)
        weights = {code: held(code) * close[code] / nav for code in assets}
        weights["CASH"] = cash / nav
        nav_list.append(nav)
        exposure_list.append((nav - cash) / nav)
        cash_list.append(cash / nav)
        weight_rows.append(weights)

    nav_series = pd.Series(nav_list, index=dates, name=name)
    returns = nav_series.pct_change()
    returns.iloc[0] = nav_series.iloc[0] / INITIAL_CAPITAL - 1.0
    weights_df = pd.DataFrame(weight_rows, index=dates)
    trades_df = pd.DataFrame(trades)
    stats = summarize(
        nav=nav_series, returns=returns,
        exposure=pd.Series(exposure_list, index=dates),
        cash_ratio=pd.Series(cash_list, index=dates),
        weights=weights_df, trades=trades_df, initial=INITIAL_CAPITAL,
    )
    return {"name": name, "nav": nav_series, "returns": returns,
            "weights": weights_df, "trades": trades_df, "stats": stats}


# ----------------------------------------------------------------------------
def fmt(stats):
    s = stats
    return (f"avgAnn={s['avg_annual_return']*100:6.2f}%  CAGR={s['cagr']*100:6.2f}%  "
            f"MDD={s['max_drawdown']*100:7.2f}%  Calmar={s['calmar']:5.2f}  "
            f"Sharpe={s['sharpe']:5.2f}  Sortino={s['sortino']:5.2f}  "
            f"exp={s['avg_exposure']*100:5.1f}%  n={s['n_trades']}")


def main():
    t0 = time.time()
    frames, open_df, close_df, dates, calendar, start = load_panel()
    r5, r10 = build_rank_inputs(frames, calendar, dates)
    daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(
        frames, calendar, dates)
    mid_sel, short_sel, _ = build_selections(dates, r5, r10)
    print(f"区间 {dates[0].date()} ~ {dates[-1].date()}  {len(dates)} 交易日  "
          f"({time.time()-t0:.1f}s)")

    base_close = frames[BASE]["close"]
    fee_close = frames[FEE]["close"]

    def gate(rule):
        return rule_signal(base_close, calendar, dates, rule).to_numpy()

    def scale_rule(rule):
        return rule_binary(fee_close, calendar, dates, rule).to_numpy()

    # ---------- 1. 基线复现 ----------
    print("\n=== 基线复现（无过滤 / 补仓常开）===")
    baselines = [
        ("S4+ 复现", {BASE: 0.50}, BASE, None),
        ("S5+ 复现", {BASE: 0.50}, None, None),
        ("S6+ 复现", {BASE: 0.25, FEE: 0.25}, FEE, None),
        ("S7+ 复现", {BASE: 0.25, FEE: 0.25}, None, None),
    ]
    for nm, bw, sc, _ in baselines:
        r = simulate_general(open_df, close_df, dates, mid_sel, short_sel,
                             daily_macd, weekly_macd, nm, bw, sweep_code=sc)
        print(f"{nm:10s} {fmt(r['stats'])}")

    if "baseline" in sys.argv:
        return

    # ---------- 2. 网格搜索 ----------
    print("\n=== 网格搜索 ===")
    base_variants = [
        ("50B", {BASE: 0.50}),
        ("25B25F", {BASE: 0.25, FEE: 0.25}),
        ("30B20F", {BASE: 0.30, FEE: 0.20}),
        ("35B15F", {BASE: 0.35, FEE: 0.15}),
        ("20B30F", {BASE: 0.20, FEE: 0.30}),
    ]
    filter_rules = [
        ("none", None, 1.0),
        ("D8/13_s0", ("ema", 8, 13), 0.0),
        ("D8/13_s.5", ("ema", 8, 13), 0.5),
        ("W8/13_s0", ("weekly_state", 8, 13), 0.0),
        ("W8/13_s.5", ("weekly_state", 8, 13), 0.5),
        ("MA20_s0", ("ma", 20), 0.0),
        ("MA20_s.5", ("ma", 20), 0.5),
        ("MA30_s0", ("ma", 30), 0.0),
        ("MA60_s0", ("ma", 60), 0.0),
        ("D8s_s0", ("ema_slow", 8, 13), 0.0),
    ]
    sweep_variants = [
        ("nosweep", None, None),
        ("swB_always", BASE, ("none",)),
        ("swB_gateD", BASE, ("ema", 8, 13)),
        ("swF_gateD", FEE, ("ema", 8, 13)),
        ("swF_gateD_both", FEE, ("ema", 8, 13)),
    ]

    rows = []
    gate_cache = {}

    def get_gate(rule):
        key = tuple(rule) if rule else None
        if key not in gate_cache:
            gate_cache[key] = None if rule is None else gate(rule)
        return gate_cache[key]

    scale_cache = {}

    def get_scale(rule):
        key = tuple(rule) if rule else None
        if key not in scale_cache:
            scale_cache[key] = None if rule is None else scale_rule(rule)
        return scale_cache[key]

    n_done = 0
    for (bv_name, bw), (f_name, f_rule, f_scale), (s_name, s_code, s_gate_rule) in itertools.product(
        base_variants, filter_rules, sweep_variants
    ):
        scales = None
        if f_rule is not None:
            raw = get_scale(f_rule)
            if f_scale <= 0.0:
                scales = {FEE: raw}
            else:
                scales = {FEE: np.where(raw > 0.5, 1.0, f_scale)}
        sw_gate = get_gate(s_gate_rule) if s_code else None
        name = f"{bv_name}|{f_name}|{s_name}"
        try:
            r = simulate_general(
                open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
                name, bw, base_scales=scales, sweep_code=s_code, sweep_gate=sw_gate,
            )
        except Exception as exc:  # noqa: BLE001
            print("FAIL", name, exc)
            continue
        st = r["stats"]
        rows.append({
            "name": name, "base": bv_name, "filter": f_name, "sweep": s_name,
            "avg_annual": st["avg_annual_return"], "cagr": st["cagr"],
            "mdd": st["max_drawdown"], "calmar": st["calmar"],
            "sharpe": st["sharpe"], "sortino": st["sortino"],
            "avg_exposure": st["avg_exposure"], "n_trades": st["n_trades"],
        })
        n_done += 1

    df = pd.DataFrame(rows)
    df.to_csv("_tmp_search_results.csv", index=False, encoding="utf-8-sig")
    print(f"\n完成 {n_done} 个组合 ({time.time()-t0:.1f}s)，已写 _tmp_search_results.csv")

    ok = df[(df.avg_annual >= 0.30) & (df.mdd >= -0.16)].copy()
    print(f"\n满足约束的组合数: {len(ok)}")
    if len(ok):
        ok = ok.sort_values("calmar", ascending=False)
        print("\n=== 满足约束 TOP20（按 Calmar）===")
        for _, row in ok.head(20).iterrows():
            print(f"{row['name']:32s} avgAnn={row['avg_annual']*100:6.2f}% "
                  f"CAGR={row['cagr']*100:6.2f}% MDD={row['mdd']*100:7.2f}% "
                  f"Calmar={row['calmar']:5.2f} Sharpe={row['sharpe']:5.2f} "
                  f"Sortino={row['sortino']:5.2f} exp={row['avg_exposure']*100:5.1f}% "
                  f"n={row['n_trades']}")
    else:
        # 打印最接近的 10 个：先看约束违反程度
        df["viol"] = np.maximum(0, 0.30 - df.avg_annual) + np.maximum(0, df.mdd + 0.16)
        near = df.sort_values("viol").head(10)
        print("\n=== 最接近约束的 10 个 ===")
        for _, row in near.iterrows():
            print(f"{row['name']:32s} avgAnn={row['avg_annual']*100:6.2f}% "
                  f"MDD={row['mdd']*100:7.2f}% Calmar={row['calmar']:5.2f} "
                  f"Sharpe={row['sharpe']:5.2f} Sortino={row['sortino']:5.2f} "
                  f"viol={row['viol']*100:.2f}pp")


if __name__ == "__main__":
    main()

"""S8-4：在 S8 基础上增加月4熔断（自然月内最大回撤≥-4% 清仓到全现金至下月）。

复用 simulate_general 的全部执行逻辑，仅在主循环中加入 frozen 状态机。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from config import (
    FEE_RATE, INITIAL_CAPITAL,
    STRATEGY4_BASE_CODE, STRATEGY4_MID_WEIGHTS, STRATEGY4_POOLS, STRATEGY4_SHORT_WEIGHT,
)
from metrics import summarize
from strategy4 import ASSETS
from _tmp_search import (
    BASE, FEE, rule_signal, load_panel,
    build_rank_inputs, build_ema_states, build_selections,
)

EPS = 1e-6
MIN_FEE = 0.0


def _fee(value: float) -> float:
    if value <= 0:
        return 0.0
    return max(value * FEE_RATE, MIN_FEE)


def simulate_general_with_freeze(
    open_df, close_df, dates,
    mid_selection, short_selection, daily_state, weekly_state,
    name,
    base_weights,
    base_scales=None,
    sweep_code=None,
    sweep_gate=None,
    sweep_exit=True,
    monthly_mdd_threshold=-0.04,  # 月内最大回撤阈值，负数
):
    """与 simulate_general 完全相同的执行逻辑，额外在主循环中加入月内熔断。

    熔断规则：
    - 自然月内，任何交易日收盘后 NAV 相对本月 NAV 峰值的回撤 ≤ 阈值 → frozen=True
    - 熔断次日开盘清仓全部标的，保持 100% 现金
    - 直到下一个自然月第一个交易日才解冻，恢复正常交易
    """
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
        return int(s // 100) * 100

    def sell(shares_by_asset, sleeve, code, desired_value, price, date, side="SELL"):
        nonlocal cash
        if pd.isna(price) or desired_value <= EPS:
            return 0.0
        target = min(desired_value / price, shares_by_asset[code])
        lot_target = _lot_round(target)
        remain = shares_by_asset[code] - target
        if lot_target >= 100:
            shares = lot_target
        else:
            shares = target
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
        raw_shares = spend / price
        shares = _lot_round(raw_shares)
        if shares < 100:
            return 0.0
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

    # --- 熔断状态 ---
    frozen = False
    frozen_ym = None   # (year, month) 被熔断的自然月
    month_peak = INITIAL_CAPITAL  # 月内 NAV 峰值
    current_ym = None
    prev_scale = {}
    # 记录每个月的首日 NAV（用于跨月时重置 month_peak）
    month_first_nav_open = {}

    def _clear_all_positions(date):
        """清仓所有持仓到 cash（用 sell 函数确保 cash 正确累加）"""
        for code in assets:
            price = open_df.at[date, code]
            if pd.isna(price):
                continue
            for sleeve_name, sleeve_dict in [
                ("BASE", base), ("MID", mid), ("SHORT", short), ("SWEEP", sweep)
            ]:
                if sleeve_dict[code] > EPS:
                    sell(sleeve_dict, sleeve_name, code,
                         sleeve_dict[code] * price, float(price), date,
                         "SELL_FREEZE")

    for i, date in enumerate(dates):
        ym = (date.year, date.month)

        open_row = open_df.loc[date]
        mark_open = open_row.copy() if i == 0 else open_row.where(
            open_row.notna(), close_df.iloc[i - 1])
        nav_open = cash + sum(held(code) * mark_open[code] for code in assets)

        # ===== 步骤 1：先检查跨月 → 解冻的话就不走 frozen 清仓 =====
        # 判断今天是否解冻日：之前 frozen，但今天跨月了（ym 变了）
        is_unfreeze_day = frozen and current_ym is not None and ym != current_ym and frozen_ym != ym

        # 更新 current_ym
        prev_ym = current_ym
        if ym != current_ym:
            current_ym = ym

            # 新月份 → month_peak 重置为今天开盘 NAV
            month_peak = nav_open

            # 如果解冻日 → 解冻
            if frozen and frozen_ym != ym:
                frozen = False
                frozen_ym = None
                prev_scale = {code: -999.0 for code in base_weights}
                # 注意：不手动改 shares/cash。如果昨天触发了熔断，
                # 那么昨天收盘时 shares 还是正常持仓（因为收盘后才设 frozen），
                # 但解冻今天直接进入正常交易，shares 会自然重建

        # ===== 步骤 2：处理 frozen（清仓 + 全现金记录） =====
        if frozen:
            # 今天在熔断期内 → 开盘清仓所有持仓
            _clear_all_positions(date)
            # 全天不做任何调仓，记录全现金
            nav = cash  # 全现金
            weights = {code: 0.0 for code in assets}
            weights["CASH"] = 1.0
            nav_list.append(nav)
            exposure_list.append(0.0)
            cash_list.append(1.0)
            weight_rows.append(weights)
            if month_peak is None or cash > month_peak:
                month_peak = cash
            continue

        # ===== 步骤 3：正常交易（或解冻后的首日）=====
        # 更新 nav_open（解冻日可能因为跨月重置了 month_peak，但 nav_open 没变）
        nav_open = cash + sum(held(code) * mark_open[code] for code in assets)
        # 1) 底仓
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

        # 更新月内峰值 & 检查熔断
        if month_peak is None:
            month_peak = nav
        elif nav > month_peak:
            month_peak = nav

        # 收盘后判断：月内回撤是否破阈值
        dd = nav / month_peak - 1.0
        if dd <= monthly_mdd_threshold:
            frozen = True
            frozen_ym = ym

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


def main():
    # 加载数据（同 _tmp_regen_all 的 build_inputs）
    frames, open_df, close_df, dates, calendar, start = load_panel()
    r5, r10 = build_rank_inputs(frames, calendar, dates)
    daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(
        frames, calendar, dates)
    mid_sel, short_sel, _ = build_selections(dates, r5, r10)

    print(f"区间 {dates[0].date()} ~ {dates[-1].date()}  {len(dates)} 交易日")

    # S8 参数（完全复制 _tmp_regen_all）
    fee_scale = rule_signal(frames[FEE]["close"], calendar, dates, ("ma", 32)).astype(float)
    base_gate = rule_signal(frames[BASE]["close"], calendar, dates, ("ema", 8, 13)).to_numpy()

    # ===== S8（原版，不带熔断）=====
    r_s8 = simulate_general_with_freeze(
        open_df, close_df, dates, mid_sel, short_sel,
        daily_macd, weekly_macd,
        "S8", {BASE: 0.20, FEE: 0.30},
        base_scales={FEE: fee_scale.to_numpy()}, sweep_code=BASE, sweep_gate=base_gate,
        monthly_mdd_threshold=-1.0,  # -100% = 永不触发
    )

    # ===== S8-4（月内回撤 ≤ -4% 熔断）=====
    r_s8_4 = simulate_general_with_freeze(
        open_df, close_df, dates, mid_sel, short_sel,
        daily_macd, weekly_macd,
        "S8-4", {BASE: 0.20, FEE: 0.30},
        base_scales={FEE: fee_scale.to_numpy()}, sweep_code=BASE, sweep_gate=base_gate,
        monthly_mdd_threshold=-0.04,
    )

    def fmt(st):
        return (f"年化={st['avg_annual_return']*100:.2f}%  "
                f"CAGR={st['cagr']*100:.2f}%  "
                f"MDD={st['max_drawdown']*100:.2f}%  "
                f"Sharpe={st['sharpe']:.3f}  "
                f"Calmar={st['calmar']:.3f}  "
                f"final_nav={st['final_nav']:,.0f}  "
                f"最长水下={st.get('longest_underwater_days',0):.0f}d  "
                f"期末仍水下={st.get('end_underwater_days',0):.0f}d")

    print("\n=== S8 vs S8-4 对比 ===")
    print(f"S8  (原版): {fmt(r_s8['stats'])}")
    print(f"S8-4(月4熔): {fmt(r_s8_4['stats'])}")

    s8s = r_s8['stats']
    s84s = r_s8_4['stats']
    print("\n=== 关键指标对比 ===")
    print(f"                  S8         S8-4      变化")
    print(f"平均年化       {s8s['avg_annual_return']*100:8.2f}%  "
          f"{s84s['avg_annual_return']*100:8.2f}%  "
          f"{(s84s['avg_annual_return']-s8s['avg_annual_return'])*100:+.2f}pp")
    print(f"CAGR           {s8s['cagr']*100:8.2f}%  "
          f"{s84s['cagr']*100:8.2f}%  "
          f"{(s84s['cagr']-s8s['cagr'])*100:+.2f}pp")
    print(f"最大回撤       {s8s['max_drawdown']*100:8.2f}%  "
          f"{s84s['max_drawdown']*100:8.2f}%  "
          f"{(s84s['max_drawdown']-s8s['max_drawdown'])*100:+.2f}pp")
    print(f"Sharpe         {s8s['sharpe']:8.3f}  "
          f"{s84s['sharpe']:8.3f}  "
          f"{s84s['sharpe']-s8s['sharpe']:+.3f}")
    print(f"Calmar         {s8s['calmar']:8.3f}  "
          f"{s84s['calmar']:8.3f}  "
          f"{s84s['calmar']-s8s['calmar']:+.3f}")

    # 检查 S8-4 触发熔断的月份
    nav_s8_4 = r_s8_4['nav']
    print("\n=== S8-4 熔断诊断 ===")
    # 按月分组算 peak 和 drawdown
    for ym, grp in nav_s8_4.groupby([nav_s8_4.index.year, nav_s8_4.index.month]):
        peak = grp.cummax()
        dd = grp / peak - 1.0
        if (dd <= -0.04).any():
            trigger_day = dd[dd <= -0.04].index[0]
            print(f"  {ym[0]}-{ym[1]:02d}: 触发! 月内最大回撤={dd.min()*100:.2f}% 触发日={trigger_day.date()}")

    # 保存结果供大表使用
    import pickle
    results = {"S8": r_s8, "S8-4": r_s8_4}
    with open("_s8_4_results.pkl", "wb") as f:
        pickle.dump(results, f)
    print("\n已保存 _s8_4_results.pkl")

    return r_s8, r_s8_4


if __name__ == "__main__":
    main()

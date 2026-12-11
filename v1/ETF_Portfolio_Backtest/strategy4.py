"""策略4：50% 纳指底仓 + 40% 中线选技术 + 10% 短线选技术。

- N/K/O/A 四类分别对应纳指、A股科技、WTI、XAUUSD 相关标的；
- 短线每日、中线每周首个交易日按近5日涨幅选股；与第一名相差不足
  1 个百分点的候选超过一只时，在这些候选中按近10日涨幅选股；
- 排名与信号只使用交易日前已完成的行情，当日开盘价成交；
- 短线日线、中线周线 EMA8/13 均沿用现有策略的全多、全空、中间维持规则；
- 中线和短线每天按当前净值强制再平衡；买入资金不足时按 N/K/O/A、
  先中线后短线的顺序使用可用资金，50% 底仓永不允许卖出；
- 空闲资金立即买入额外的 513100，后续需要资金时只卖出这部分额外持仓。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from config import (
    END_DATE,
    FEE_RATE,
    INITIAL_CAPITAL,
    START_DATE,
    STRATEGY4_BASE_CODE,
    STRATEGY4_BASE_WEIGHT,
    STRATEGY4_ENHANCED_BASE,
    STRATEGY4_ENHANCED_SWEEP,
    STRATEGY4_EXTRA_CODES,
    STRATEGY4_MID_WEIGHTS,
    STRATEGY4_POOLS,
    STRATEGY4_RANK_TOLERANCE,
    STRATEGY4_SHORT_WEIGHT,
    STRATEGY_START,
)
from metrics import summarize
from signals import _map_to_daily, period_action_state, period_action_state_macd

BASE_DIR = Path(__file__).resolve().parent
RAW = BASE_DIR / "data" / "raw"
PROCESSED = BASE_DIR / "data" / "processed"
RESULTS = BASE_DIR / "results" / "reports"

POOL_CODES = [code for pool in STRATEGY4_POOLS.values() for code in pool]
BASE_CODES = [STRATEGY4_BASE_CODE] + [
    code for code in STRATEGY4_EXTRA_CODES if code != STRATEGY4_BASE_CODE
]
ASSETS = list(dict.fromkeys(POOL_CODES + BASE_CODES))
ASSET_CATEGORY = {
    code: category
    for category, pool in STRATEGY4_POOLS.items()
    for code in pool
}
for code in BASE_CODES:
    ASSET_CATEGORY.setdefault(code, "BASE")
REPORT_CATEGORY = {"N": "NASDAQ", "K": "TECH", "O": "OIL", "A": "GOLD"}
EPS = 1e-6


def load_panel():
    """读取全部标的，起点取均有行情且能计算10日涨幅的首个共同交易日。"""
    frames = {}
    for code in ASSETS:
        df = pd.read_csv(RAW / f"{code}.csv", parse_dates=["date"])
        if df["date"].duplicated().any():
            raise ValueError(f"{code} 存在重复日期")
        df = df.set_index("date").sort_index()
        df = df[(df.index >= pd.Timestamp(START_DATE)) & (df.index <= pd.Timestamp(END_DATE))]
        # 允许 NaN（例如561760 2024-04-29才上市），选股/交易逻辑会自动跳过
        frames[code] = df[["open", "close"]].astype(float)

    full_calendar = pd.DatetimeIndex(
        sorted(set().union(*(set(df.index) for df in frames.values())))
    )
    # common 改为 union，但限制在 STRATEGY_START 之后
    full_calendar = full_calendar[full_calendar >= pd.Timestamp(STRATEGY_START)]
    common = full_calendar

    eligible = []
    for date in common:
        # 只要有标的有 >=11 天历史就算 eligible（上市晚的自动跳过）
        eligible.append(date)
    if not eligible:
        raise ValueError("策略4没有可用交易日")
    start = eligible[0]

    dates = full_calendar[(full_calendar >= start) & (full_calendar <= pd.Timestamp(END_DATE))]
    open_df = pd.DataFrame({code: frames[code]["open"].reindex(dates) for code in ASSETS})
    # close_df 用 ffill 填充中间停牌缺口；上市前 NaN 保留（交易时自动跳过）
    close_df = pd.DataFrame({code: frames[code]["close"].reindex(dates) for code in ASSETS})
    # 只对已上市后的 NaN 做 ffill（中间停牌），上市前的保持 NaN
    for code in ASSETS:
        s = close_df[code]
        valid_start = s.first_valid_index()
        if valid_start is not None:
            s.loc[valid_start:] = s.loc[valid_start:].ffill()
        close_df[code] = s
    return frames, open_df, close_df, dates, full_calendar, start


def _metric_on_execution_days(metric: pd.Series, calendar: pd.DatetimeIndex) -> pd.Series:
    """某交易日收盘后才能知道的指标，映射到下一交易日供开盘使用。"""
    pos = calendar.searchsorted(metric.index, side="right")
    valid = pos < len(calendar)
    mapped = pd.Series(metric.to_numpy()[valid], index=calendar[pos[valid]])
    mapped = mapped[~mapped.index.duplicated(keep="last")]
    return mapped.reindex(calendar).ffill()


def build_rank_inputs(frames, calendar, dates):
    r5 = {}
    r10 = {}
    for code, df in frames.items():
        close = df["close"]
        r5[code] = _metric_on_execution_days(close / close.shift(5) - 1.0, calendar).reindex(dates)
        r10[code] = _metric_on_execution_days(close / close.shift(10) - 1.0, calendar).reindex(dates)
    return pd.DataFrame(r5), pd.DataFrame(r10)


def build_ema_states(frames, calendar, dates):
    daily = {}
    weekly = {}
    daily_macd = {}
    weekly_macd = {}
    for code, df in frames.items():
        action, state = period_action_state(df["close"])
        _, daily_state = _map_to_daily(action, state, calendar)
        daily[code] = daily_state.reindex(dates).ffill().fillna(0.0).astype(float)

        action_m, state_m = period_action_state_macd(df["close"])
        _, daily_state_m = _map_to_daily(action_m, state_m, calendar)
        daily_macd[code] = daily_state_m.reindex(dates).ffill().fillna(0.0).astype(float)

        bars = df["close"].resample("W-FRI").last().dropna()
        action, state = period_action_state(bars)
        _, weekly_state = _map_to_daily(action, state, calendar)
        weekly[code] = weekly_state.reindex(dates).ffill().fillna(0.0).astype(float)

        action_m, state_m = period_action_state_macd(bars)
        _, weekly_state_m = _map_to_daily(action_m, state_m, calendar)
        weekly_macd[code] = weekly_state_m.reindex(dates).ffill().fillna(0.0).astype(float)
    return (
        pd.DataFrame(daily),
        pd.DataFrame(weekly),
        pd.DataFrame(daily_macd),
        pd.DataFrame(weekly_macd),
    )


def select_one(category, date, r5, r10):
    """5日涨幅第一入选；与第一名差不足1个百分点时比较10日涨幅。"""
    metrics = []
    for code in STRATEGY4_POOLS[category]:
        value5 = r5.at[date, code]
        value10 = r10.at[date, code]
        if pd.notna(value5):
            metrics.append((code, float(value5), float(value10) if pd.notna(value10) else np.nan))
    if not metrics:
        # fallback：选池子里第一个 open/close 有数据的标的
        for code in STRATEGY4_POOLS[category]:
            # 用 r10 或 close_df 检查（任何非 NaN 就行）
            if pd.notna(r10.at[date, code]) or pd.notna(r5.at[date, code]):
                return {"asset": code, "r5": np.nan, "r10": np.nan, "near_count": 0, "best5": np.nan, "fallback": True}
        # 实在全是 NaN，还是选第一个
        return {"asset": STRATEGY4_POOLS[category][0], "r5": np.nan, "r10": np.nan,
                "near_count": 0, "best5": np.nan, "fallback": True}

    best5 = max(item[1] for item in metrics)
    near = [item for item in metrics if best5 - item[1] < STRATEGY4_RANK_TOLERANCE]
    if len(near) >= 2:
        chosen = max(near, key=lambda item: (item[2] if np.isfinite(item[2]) else -np.inf, item[1], item[0]))
    else:
        chosen = max(metrics, key=lambda item: (item[1], item[0]))
    return {
        "asset": chosen[0],
        "r5": chosen[1],
        "r10": chosen[2],
        "near_count": len(near),
        "best5": best5,
    }


def build_selections(dates, r5, r10):
    mid = pd.DataFrame(index=dates, columns=STRATEGY4_POOLS, dtype=object)
    short = pd.DataFrame(index=dates, columns=STRATEGY4_POOLS, dtype=object)
    records = []
    current_mid = {}
    previous_week = None

    for date in dates:
        week = date.to_period("W-FRI")
        is_week_start = week != previous_week
        previous_week = week
        for category in STRATEGY4_POOLS:
            if is_week_start:
                chosen = select_one(category, date, r5, r10)
                current_mid[category] = chosen["asset"]
                records.append({"date": date, "sleeve": "MID", "category": category, **chosen})
            mid.at[date, category] = current_mid[category]

            chosen = select_one(category, date, r5, r10)
            short.at[date, category] = chosen["asset"]
            records.append({"date": date, "sleeve": "SHORT", "category": category, **chosen})

    return mid, short, pd.DataFrame(records)


def simulate(
    open_df,
    close_df,
    dates,
    mid_selection,
    short_selection,
    daily_state,
    weekly_state,
    name="策略4_50选技术补",
    base_weights=None,
    sweep_code=STRATEGY4_BASE_CODE,
):
    base_weights = base_weights or {STRATEGY4_BASE_CODE: STRATEGY4_BASE_WEIGHT}
    assets = ASSETS
    base = {code: 0.0 for code in assets}
    mid = {code: 0.0 for code in assets}
    short = {code: 0.0 for code in assets}
    sweep = {code: 0.0 for code in assets}
    cash = float(INITIAL_CAPITAL)
    trades = []
    nav_list = []
    exposure_list = []
    cash_list = []
    weight_rows = []

    def held(code):
        return base[code] + mid[code] + short[code] + sweep[code]

    def record(date, sleeve, code, side, shares, price):
        trades.append({
            "strategy": name,
            "date": date,
            "sleeve": sleeve,
            "category": ASSET_CATEGORY[code],
            "asset": code,
            "side": side,
            "shares": shares,
            "price": price,
            "value": shares * price,
            "fee": shares * price * FEE_RATE,
        })

    def sell(shares_by_asset, sleeve, code, desired_value, price, date, side="SELL"):
        nonlocal cash
        if pd.isna(price) or desired_value <= EPS:
            return 0.0
        shares = min(desired_value / price, shares_by_asset[code])
        if shares <= EPS:
            return 0.0
        value = shares * price
        fee = value * FEE_RATE
        shares_by_asset[code] -= shares
        cash += value - fee
        record(date, sleeve, code, side, shares, price)
        return value

    def sell_sweep(desired_value, price, date):
        if not sweep_code:
            return 0.0
        return sell(sweep, "SWEEP", sweep_code, desired_value, price, date, "SELL_SWEEP")

    def buy(shares_by_asset, sleeve, code, desired_value, price, date):
        nonlocal cash
        if pd.isna(price) or desired_value <= EPS:
            return 0.0
        if sweep_code and cash + EPS < desired_value and code == sweep_code:
            transfer_value = min(desired_value - cash, sweep[code] * price)
            if transfer_value > EPS:
                transfer_shares = transfer_value / price
                sweep[code] -= transfer_shares
                shares_by_asset[code] += transfer_shares
                desired_value -= transfer_value
        if sweep_code and cash + EPS < desired_value and code != sweep_code:
            base_price = float(open_df.at[date, sweep_code])
            sell_sweep(desired_value - cash, base_price, date)
        spend = min(desired_value, cash / (1.0 + FEE_RATE))
        if spend <= EPS:
            return 0.0
        shares = spend / price
        shares_by_asset[code] += shares
        cash -= spend * (1.0 + FEE_RATE)
        record(date, sleeve, code, "BUY", shares, price)
        return spend

    def targets_for(sleeve, selection, states, weights, date, nav_open):
        targets = {}
        for category, pool in STRATEGY4_POOLS.items():
            selected = selection.at[date, category]
            weight = weights[category] if sleeve == "MID" else STRATEGY4_SHORT_WEIGHT
            state = float(states.at[date, selected])
            for code in pool:
                targets[code] = weight * nav_open * state if code == selected else 0.0
        return targets

    def sell_overweight(shares_by_asset, sleeve, targets, date, mark_open):
        for code in assets:
            price = open_df.at[date, code]
            if pd.isna(price):
                continue
            current = shares_by_asset[code] * price
            sell(shares_by_asset, sleeve, code, current - targets.get(code, 0.0), float(price), date)

    def buy_underweight(shares_by_asset, sleeve, selection, states, weights, date, nav_open, mark_open):
        # 按类别目标市值买入，旧标的停牌留下的残余仓位会占用该类额度。
        for category, pool in STRATEGY4_POOLS.items():
            selected = selection.at[date, category]
            weight = weights[category] if sleeve == "MID" else STRATEGY4_SHORT_WEIGHT
            target = weight * nav_open * float(states.at[date, selected])
            current = sum(shares_by_asset[code] * mark_open[code] for code in pool)
            desired = target - current
            buy(shares_by_asset, sleeve, selected, desired, open_df.at[date, selected], date)

    for i, date in enumerate(dates):
        open_row = open_df.loc[date]
        if i == 0:
            mark_open = open_row.copy()
        else:
            mark_open = open_row.where(open_row.notna(), close_df.iloc[i - 1])

        if i == 0:
            for code, weight in base_weights.items():
                price = float(open_row[code])
                value = weight * INITIAL_CAPITAL
                shares = value / price
                base[code] = shares
                cash -= value * (1.0 + FEE_RATE)
                record(date, "BASE", code, "BUY_BASE", shares, price)

        nav_open = cash + sum(held(code) * mark_open[code] for code in assets)
        mid_targets = targets_for(
            "MID", mid_selection, weekly_state, STRATEGY4_MID_WEIGHTS, date, nav_open
        )
        short_targets = targets_for("SHORT", short_selection, daily_state, {}, date, nav_open)

        sell_overweight(mid, "MID", mid_targets, date, mark_open)
        sell_overweight(short, "SHORT", short_targets, date, mark_open)
        buy_underweight(
            mid, "MID", mid_selection, weekly_state, STRATEGY4_MID_WEIGHTS,
            date, nav_open, mark_open,
        )
        buy_underweight(short, "SHORT", short_selection, daily_state, {}, date, nav_open, mark_open)

        if sweep_code and cash > EPS:
            buy(sweep, "SWEEP", sweep_code, cash, open_row[sweep_code], date)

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
        nav=nav_series,
        returns=returns,
        exposure=pd.Series(exposure_list, index=dates),
        cash_ratio=pd.Series(cash_list, index=dates),
        weights=weights_df,
        trades=trades_df,
        initial=INITIAL_CAPITAL,
    )

    final = weights_df.iloc[-1]
    stats["final_weights"] = {
        report_key: sum(final[code] for code in STRATEGY4_POOLS[category])
        for category, report_key in REPORT_CATEGORY.items()
    }
    extra_base = [
        code for code in base_weights if code not in STRATEGY4_POOLS["N"]
    ]
    stats["final_weights"]["NASDAQ"] += sum(final[code] for code in extra_base)
    stats["final_weights"]["CASH"] = final["CASH"]

    return {
        "name": name,
        "nav": nav_series,
        "returns": returns,
        "exposure": pd.Series(exposure_list, index=dates),
        "cash": pd.Series(cash_list, index=dates),
        "weights": weights_df,
        "trades": trades_df,
        "contrib": None,
        "stats": stats,
    }


def _stats_from_nav(nav, exposure=None, cash=None, weights=None):
    returns = nav.pct_change()
    returns.iloc[0] = nav.iloc[0] / INITIAL_CAPITAL - 1.0
    index = nav.index
    return summarize(
        nav=nav,
        returns=returns,
        exposure=exposure if exposure is not None else pd.Series(1.0, index=index),
        cash_ratio=cash if cash is not None else pd.Series(0.0, index=index),
        weights=weights,
        trades=None,
        initial=INITIAL_CAPITAL,
    )


def simulate_sleeve(dates, open_df, close_df, selection, states, weights, name):
    """单个子仓独立回测：子仓内部权重归一到 100%，不参与跨仓闲钱补纳指。"""
    shares = {code: 0.0 for code in ASSETS}
    cash = float(INITIAL_CAPITAL)
    nav_list = []
    exposure_list = []
    cash_list = []
    weight_rows = []

    for i, date in enumerate(dates):
        open_row = open_df.loc[date]
        mark_open = open_row if i == 0 else open_row.where(open_row.notna(), close_df.iloc[i - 1])
        nav_open = cash + sum(shares[code] * mark_open[code] for code in ASSETS)

        targets = {}
        for category, pool in STRATEGY4_POOLS.items():
            selected = selection.at[date, category]
            state = float(states.at[date, selected])
            for code in pool:
                targets[code] = weights[category] * nav_open * state if code == selected else 0.0

        for code in ASSETS:
            price = open_row[code]
            if pd.isna(price):
                continue
            current = shares[code] * price
            if current > targets.get(code, 0.0) + EPS:
                shares_to_sell = (current - targets.get(code, 0.0)) / price
                shares[code] -= shares_to_sell
                cash += shares_to_sell * price * (1.0 - FEE_RATE)

        for category, pool in STRATEGY4_POOLS.items():
            selected = selection.at[date, category]
            price = open_row[selected]
            if pd.isna(price):
                continue
            need = targets[selected] - shares[selected] * price
            if need > EPS:
                spend = min(need, cash / (1.0 + FEE_RATE))
                if spend > EPS:
                    shares[selected] += spend / price
                    cash -= spend * (1.0 + FEE_RATE)

        close = close_df.loc[date]
        nav = cash + sum(shares[code] * close[code] for code in ASSETS)
        nav_list.append(nav)
        exposure_list.append((nav - cash) / nav)
        cash_list.append(cash / nav)
        weight_rows.append({code: shares[code] * close[code] / nav for code in ASSETS})

    nav_series = pd.Series(nav_list, index=dates, name=name)
    weights_df = pd.DataFrame(weight_rows, index=dates)
    return _stats_from_nav(
        nav_series,
        exposure=pd.Series(exposure_list, index=dates),
        cash=pd.Series(cash_list, index=dates),
        weights=weights_df,
    )


def _long_hold_stats(open_df, close_df, weights):
    nav = INITIAL_CAPITAL * sum(
        weight * close_df[code] / float(open_df[code].iloc[0])
        for code, weight in weights.items()
    )
    return _stats_from_nav(nav)


def build_strategy4_sleeve_breakdown(
    dates, open_df, close_df, mid_selection, short_selection, daily_state, weekly_state,
    plus=False,
):
    """策略4~7 的三个子仓按 100% 独立口径计算，与方法说明中的 a/b/c 对齐。"""
    mid_norm = {}
    total = sum(STRATEGY4_MID_WEIGHTS.values())
    for category, weight in STRATEGY4_MID_WEIGHTS.items():
        mid_norm[category] = weight / total

    short_norm = {category: 1.0 / len(STRATEGY4_POOLS) for category in STRATEGY4_POOLS}

    mid_stats = simulate_sleeve(
        dates, open_df, close_df, mid_selection, weekly_state, mid_norm, "中线子仓"
    )
    short_stats = simulate_sleeve(
        dates, open_df, close_df, short_selection, daily_state, short_norm, "短线子仓"
    )

    variants = [
        ("策略4_50选技术补", "50% 纳指", "100% 513100", {STRATEGY4_BASE_CODE: 1.0}),
        ("策略5_50选技术不补", "50% 纳指", "100% 513100", {STRATEGY4_BASE_CODE: 1.0}),
        (
            "策略6_50选增强技术补", "25%纳指+25%纳指科技",
            f"50% {STRATEGY4_BASE_CODE} / 50% {STRATEGY4_ENHANCED_SWEEP}",
            {code: 0.5 for code in STRATEGY4_ENHANCED_BASE},
        ),
        (
            "策略7_50选增强技术不补", "25%纳指+25%纳指科技",
            f"50% {STRATEGY4_BASE_CODE} / 50% {STRATEGY4_ENHANCED_SWEEP}",
            {code: 0.5 for code in STRATEGY4_ENHANCED_BASE},
        ),
    ]

    rows = []
    for strategy_name, original, allocation, base_weights in variants:
        report_name = strategy_name.replace("_50", "+_50", 1) if plus else strategy_name
        base_stats = _long_hold_stats(open_df, close_df, base_weights)
        rows.append({
            "strategy": report_name,
            "part": "a",
            "rule": "纳指/纳指科技长持",
            "original_weight": original,
            "allocation_100": allocation,
            "trading_days": base_stats["trading_days"],
            "final_nav": base_stats["final_nav"],
            "cumulative_return": base_stats["cumulative_return"],
            "cagr": base_stats["cagr"],
        })
        rows.append({
            "strategy": report_name,
            "part": "b",
            "rule": "中线周选股+周线EMA8/13",
            "original_weight": "40% 中线",
            "allocation_100": "50.00% N / 25.00% K / 12.50% O / 12.50% A（子仓内）",
            "trading_days": mid_stats["trading_days"],
            "final_nav": mid_stats["final_nav"],
            "cumulative_return": mid_stats["cumulative_return"],
            "cagr": mid_stats["cagr"],
        })
        rows.append({
            "strategy": report_name,
            "part": "c",
            "rule": "短线日选股+日线EMA8/13",
            "original_weight": "10% 短线",
            "allocation_100": "25.00% N / 25.00% K / 25.00% O / 25.00% A（子仓内）",
            "trading_days": short_stats["trading_days"],
            "final_nav": short_stats["final_nav"],
            "cumulative_return": short_stats["cumulative_return"],
            "cagr": short_stats["cagr"],
        })
    return rows


def run_strategy4():
    RESULTS.mkdir(parents=True, exist_ok=True)
    PROCESSED.mkdir(parents=True, exist_ok=True)
    frames, open_df, close_df, dates, calendar, start = load_panel()
    r5, r10 = build_rank_inputs(frames, calendar, dates)
    daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(
        frames, calendar, dates
    )
    mid_selection, short_selection, selections = build_selections(dates, r5, r10)
    base_variants = [
        ("策略4_50选技术补", "策略4+_50选技术补", {STRATEGY4_BASE_CODE: STRATEGY4_BASE_WEIGHT}, STRATEGY4_BASE_CODE),
        ("策略5_50选技术不补", "策略5+_50选技术不补", {STRATEGY4_BASE_CODE: STRATEGY4_BASE_WEIGHT}, None),
        ("策略6_50选增强技术补", "策略6+_50选增强技术补", STRATEGY4_ENHANCED_BASE, STRATEGY4_ENHANCED_SWEEP),
        ("策略7_50选增强技术不补", "策略7+_50选增强技术不补", STRATEGY4_ENHANCED_BASE, None),
    ]
    results = []
    for orig_name, _, base_weights, sweep_code in base_variants:
        results.append(
            simulate(
                open_df, close_df, dates, mid_selection, short_selection,
                daily_state, weekly_state,
                name=orig_name, base_weights=base_weights, sweep_code=sweep_code,
            )
        )
    for _, plus_name, base_weights, sweep_code in base_variants:
        results.append(
            simulate(
                open_df, close_df, dates, mid_selection, short_selection,
                daily_macd, weekly_macd,
                name=plus_name, base_weights=base_weights, sweep_code=sweep_code,
            )
        )
    result = results[0]

    panel = pd.concat(
        [open_df.add_suffix("_open"), close_df.add_suffix("_close"), open_df.notna().add_suffix("_tradable")],
        axis=1,
    )
    panel.to_csv(PROCESSED / "strategy4_prices.csv", encoding="utf-8-sig", index_label="date")

    nav_df = pd.DataFrame({
        "nav": result["nav"],
        "return": result["returns"],
        "exposure": result["exposure"],
        "cash": result["cash"],
    })
    nav_df = pd.concat([nav_df, result["weights"].add_prefix("w_")], axis=1)
    nav_df.to_csv(RESULTS / "strategy4_nav.csv", encoding="utf-8-sig", index_label="date")
    result["trades"].to_csv(RESULTS / "strategy4_trades.csv", encoding="utf-8-sig", index=False)

    family_nav = pd.DataFrame({r["name"]: r["nav"] for r in results})
    family_nav.to_csv(RESULTS / "strategy4_family_nav.csv", encoding="utf-8-sig", index_label="date")
    pd.concat([r["trades"] for r in results], ignore_index=True).to_csv(
        RESULTS / "strategy4_family_trades.csv", encoding="utf-8-sig", index=False
    )

    selections["r5"] = selections["r5"].astype(float)
    selections["r10"] = selections["r10"].astype(float)
    selections.to_csv(RESULTS / "strategy4_selections.csv", encoding="utf-8-sig", index=False)

    target_df = pd.DataFrame(index=dates)
    for category in STRATEGY4_POOLS:
        target_df[f"MID_{category}_asset"] = mid_selection[category]
        target_df[f"SHORT_{category}_asset"] = short_selection[category]
        target_df[f"MID_{category}_state"] = [
            float(weekly_state.at[date, mid_selection.at[date, category]]) for date in dates
        ]
        target_df[f"SHORT_{category}_state"] = [
            float(daily_state.at[date, short_selection.at[date, category]]) for date in dates
        ]
    target_df.to_csv(RESULTS / "strategy4_targets.csv", encoding="utf-8-sig", index_label="date")

    result["sleeve_breakdown"] = build_strategy4_sleeve_breakdown(
        dates, open_df, close_df, mid_selection, short_selection,
        daily_state, weekly_state, plus=False,
    ) + build_strategy4_sleeve_breakdown(
        dates, open_df, close_df, mid_selection, short_selection,
        daily_macd, weekly_macd, plus=True,
    )
    result["variants"] = {r["name"]: r for r in results}

    print(
        f"策略4~7回测区间: {dates[0].date()} ~ {dates[-1].date()} "
        f"({len(dates)} 个交易日; 全部标的满足行情与10日排名要求的首日 {start.date()})"
    )
    for r in results:
        print(f"{r['name']} 交易次数: {len(r['trades'])}")
    return result


if __name__ == "__main__":
    run_strategy4()

"""策略1~3回测，并汇总策略4与三个周期的纳指基准。

策略1 70%被动：70/15/5/10 一次买入，永不调仓。
策略2 70%技术：纳指月线 EMA8/13 择时 70%，其余三只周线 EMA8/13 择时。
策略3 50%半技术：50% 纳指永久底仓 + 20/15/5/10 技术仓（周线信号）。

执行口径：
- 周/月最后一个交易日收盘确认信号；
- 下一交易日开盘价成交（免费日线数据无 9:45 价格，用次日开盘近似“开盘后 15 分钟”）；
- 只在信号由 0 翻 1、或由 1 翻 0 时交易；信号持续期间持仓不动（不按周/月再平衡）；
- 再次翻多时恢复到目标权重；“两条 EMA 之间”不交易；
- 现金收益为 0；策略 3 的 50% 底仓不卖出，现金不足时技术仓按可用现金封顶。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from config import (
    END_DATE,
    FEE_RATE,
    INITIAL_CAPITAL,
    STRATEGY3_BASE_WEIGHTS,
    STRATEGY3_TECH_WEIGHTS,
    STRATEGY_ASSETS,
    STRATEGY_START,
    STRATEGY_WEIGHTS,
    UNIFIED_START,
)
from metrics import REPORT_FIELDS, SUMMARY_FIELDS, summarize
from signals import build_signals

BASE_DIR = Path(__file__).resolve().parent
RAW = BASE_DIR / "data" / "raw"
PROCESSED = BASE_DIR / "data" / "processed"
RESULTS = BASE_DIR / "results" / "reports"

RESULTS.mkdir(parents=True, exist_ok=True)
PROCESSED.mkdir(parents=True, exist_ok=True)


def load_panel():
    """读取四只基金全历史，构造并集交易日的 open/close 面板。

    - 组合日期取四只交易日并集，起点为四只均有行情的首个共同交易日；
    - 某只基金当日无行情时，收盘价用上一有效收盘价估值（ffill）；
    - open 保持缺失，作为当日不可成交的标记。
    """
    frames = {}
    for asset, code in STRATEGY_ASSETS.items():
        df = pd.read_csv(RAW / f"{code}.csv", parse_dates=["date"])
        df = df.set_index("date").sort_index()
        frames[asset] = df[["open", "close"]].astype(float)

    calendar = pd.DatetimeIndex(
        sorted(set().union(*(set(df.index) for df in frames.values())))
    )

    common = None
    for df in frames.values():
        common = df.index if common is None else common.intersection(df.index)
    common = pd.DatetimeIndex(sorted(common))
    common = common[
        (common >= pd.Timestamp(STRATEGY_START)) & (common <= pd.Timestamp(END_DATE))
    ]
    start = common.min()

    dates = calendar[(calendar >= start) & (calendar <= pd.Timestamp(END_DATE))]

    open_df = pd.DataFrame(
        {a: frames[a]["open"].reindex(dates) for a in STRATEGY_ASSETS}
    )
    close_df = pd.DataFrame(
        {a: frames[a]["close"].reindex(dates) for a in STRATEGY_ASSETS}
    )
    close_df = close_df.ffill()

    if close_df.isna().any().any():
        raise ValueError("收盘价前向填充后仍有缺失，请检查原始数据")
    if open_df.isna().all(axis=1).any():
        raise ValueError("存在四只均无行情的交易日")

    return frames, open_df, close_df, dates, calendar, start


def build_strategy_signals(frames, calendar, dates):
    raw = build_signals(
        {a: frames[a]["close"] for a in STRATEGY_ASSETS}, calendar
    )
    out = {}
    for key, (action, state) in raw.items():
        out[key] = (
            action.reindex(dates),
            state.reindex(dates).fillna(0.0).astype(float),
        )
    return out


def simulate(
    name,
    open_df,
    close_df,
    base_weights,
    tech_weights,
    asset_signals,
    sweep_asset=None,
):
    dates = open_df.index
    assets = list(open_df.columns)

    base_shares = {a: 0.0 for a in assets}
    tech_shares = {a: 0.0 for a in assets}
    sweep_shares = {a: 0.0 for a in assets}
    cash = float(INITIAL_CAPITAL)

    def held(asset):
        return base_shares[asset] + tech_shares[asset] + sweep_shares[asset]

    trades: list[dict] = []
    nav_list: list[float] = []
    exposure_list: list[float] = []
    cash_list: list[float] = []
    weight_list: list[dict] = []
    contrib_list: list[dict] = []
    day_fee = [0.0]

    def record(date, asset, side, shares, price, fee):
        trades.append(
            {
                "strategy": name,
                "date": date,
                "asset": asset,
                "side": side,
                "shares": shares,
                "price": price,
                "value": shares * price,
                "fee": fee,
            }
        )

    def sell_sweep(desired_value, price, date):
        nonlocal cash
        if not sweep_asset or desired_value <= 1e-9:
            return
        if pd.isna(price) or price <= 0:
            return
        shares = min(desired_value / price, sweep_shares[sweep_asset])
        if shares <= 1e-9:
            return
        proceeds = shares * price
        fee = proceeds * FEE_RATE
        sweep_shares[sweep_asset] -= shares
        cash += proceeds - fee
        day_fee[0] += fee
        record(date, sweep_asset, "SELL_SWEEP", shares, price, fee)

    def buy_sweep(desired_value, price, date):
        nonlocal cash
        if not sweep_asset or desired_value <= 1e-9:
            return
        if pd.isna(price) or price <= 0:
            return
        spend = min(desired_value, cash / (1.0 + FEE_RATE))
        if spend <= 1e-9:
            return
        shares = spend / price
        fee = spend * FEE_RATE
        sweep_shares[sweep_asset] += shares
        cash -= spend + fee
        day_fee[0] += fee
        record(date, sweep_asset, "BUY_SWEEP", shares, price, fee)

    def buy(asset, desired_value, price, date):
        nonlocal cash
        if desired_value <= 1e-9:
            return
        if sweep_asset and cash < desired_value:
            if asset == sweep_asset:
                shortfall = min(
                    desired_value - cash, sweep_shares[asset] * price
                )
                if shortfall > 1e-9:
                    shares = shortfall / price
                    sweep_shares[asset] -= shares
                    tech_shares[asset] += shares
                    desired_value -= shortfall
            else:
                sell_sweep(
                    desired_value - cash,
                    float(open_df.loc[date, sweep_asset]),
                    date,
                )
        spend = min(desired_value, cash / (1.0 + FEE_RATE))
        if spend <= 1e-9:
            return
        shares = spend / price
        fee = spend * FEE_RATE
        tech_shares[asset] += shares
        cash -= spend + fee
        day_fee[0] += fee
        record(date, asset, "BUY", shares, price, fee)

    def sell(asset, desired_value, price, date):
        nonlocal cash
        if desired_value <= 1e-9:
            return
        shares = min(desired_value / price, tech_shares[asset])
        if shares <= 1e-9:
            return
        proceeds = shares * price
        fee = proceeds * FEE_RATE
        tech_shares[asset] -= shares
        cash += proceeds - fee
        day_fee[0] += fee
        record(date, asset, "SELL", shares, price, fee)

    t0 = dates[0]
    o0 = open_df.loc[t0]

    # 初始建仓：底仓 + 技术仓（按起点前已确认的信号状态）
    for asset, weight in base_weights.items():
        value = weight * INITIAL_CAPITAL
        shares = value / o0[asset]
        base_shares[asset] = shares
        cash -= value
        record(t0, asset, "BUY_BASE", shares, o0[asset], 0.0)

    for asset, weight in tech_weights.items():
        state0 = float(asset_signals[asset][1].loc[t0])
        if state0 > 0:
            buy(asset, weight * state0 * INITIAL_CAPITAL, o0[asset], t0)

    if sweep_asset:
        state_s = float(asset_signals[sweep_asset][1].loc[t0])
        protected = (
            tech_weights.get(sweep_asset, 0.0)
            * (1 - state_s)
            * INITIAL_CAPITAL
        )
        excess = cash - protected
        if excess > 1e-9:
            buy_sweep(excess, o0[sweep_asset], t0)

    pending = {a: None for a in assets}

    for i, date in enumerate(dates):
        if i > 0:
            prev_date = dates[i - 1]
            o = open_df.loc[date]
            prev_close = close_df.loc[prev_date]
            mark_open = o.where(o.notna(), prev_close)
            nav_prev = nav_list[-1]
            before = {a: held(a) for a in assets}
            nav_open = cash + sum(held(a) * mark_open[a] for a in assets)
            day_fee[0] = 0.0
            traded_today = False

            sells = []
            buys = []
            for asset, weight in tech_weights.items():
                new_state = float(asset_signals[asset][1].loc[date])
                prev_state = float(asset_signals[asset][1].loc[prev_date])
                if new_state != prev_state:
                    pending[asset] = new_state
                if pending[asset] is None or pd.isna(o[asset]):
                    continue

                traded_today = True
                current = tech_shares[asset] * o[asset]
                if pending[asset] == 0:
                    if current > 1e-9:
                        sells.append((asset, current))
                else:
                    target = weight * nav_open * pending[asset]
                    delta = target - current
                    if delta > 1e-9:
                        buys.append((asset, delta))
                    elif delta < -1e-9:
                        sells.append((asset, -delta))
                pending[asset] = None

            for asset, value in sells:
                sell(asset, value, o[asset], date)
            for asset, value in buys:
                buy(asset, value, o[asset], date)

            if sweep_asset and traded_today:
                state_s = float(asset_signals[sweep_asset][1].loc[date])
                protected = (
                    tech_weights.get(sweep_asset, 0.0)
                    * (1 - state_s)
                    * nav_open
                )
                sweep_price = float(mark_open[sweep_asset])
                if cash > protected + 1e-9:
                    buy_sweep(cash - protected, sweep_price, date)
                elif cash < protected - 1e-9:
                    sell_sweep(protected - cash, sweep_price, date)

        close = close_df.loc[date]
        nav = cash + sum(held(a) * close[a] for a in assets)
        if i == 0:
            contrib_list.append(
                {
                    **{
                        a: held(a) * (close[a] - o0[a]) / INITIAL_CAPITAL
                        for a in assets
                    },
                    "FEE": -day_fee[0] / INITIAL_CAPITAL,
                }
            )
        else:
            contrib_list.append(
                {
                    **{
                        a: (
                            before[a] * (mark_open[a] - prev_close[a])
                            + held(a) * (close[a] - mark_open[a])
                        )
                        / nav_prev
                        for a in assets
                    },
                    "FEE": -day_fee[0] / nav_prev,
                }
            )
        nav_list.append(nav)
        exposure_list.append((nav - cash) / nav)
        cash_list.append(cash / nav)
        weight_list.append(
            {
                **{
                    a: held(a) * close[a] / nav
                    for a in assets
                },
                "CASH": cash / nav,
            }
        )

    nav_series = pd.Series(nav_list, index=dates, name=name)
    returns = nav_series.pct_change()
    returns.iloc[0] = nav_series.iloc[0] / INITIAL_CAPITAL - 1.0

    stats = summarize(
        nav=nav_series,
        returns=returns,
        exposure=pd.Series(exposure_list, index=dates),
        cash_ratio=pd.Series(cash_list, index=dates),
        weights=pd.DataFrame(weight_list, index=dates),
        trades=pd.DataFrame(trades),
        initial=INITIAL_CAPITAL,
    )
    stats["final_weights"] = weight_list[-1]

    return {
        "name": name,
        "nav": nav_series,
        "returns": returns,
        "exposure": pd.Series(exposure_list, index=dates),
        "cash": pd.Series(cash_list, index=dates),
        "weights": pd.DataFrame(weight_list, index=dates),
        "trades": pd.DataFrame(trades),
        "contrib": pd.DataFrame(contrib_list, index=dates),
        "stats": stats,
    }


def load_benchmark(dates=None, name="100%纳指全周期"):
    """100% 纳指买入持有；dates 为空用全历史，否则与指定交易日对齐。"""
    code = STRATEGY_ASSETS["NASDAQ"]
    df = (
        pd.read_csv(RAW / f"{code}.csv", parse_dates=["date"])
        .set_index("date")
        .sort_index()
    )
    df = df[df.index <= pd.Timestamp(END_DATE)]
    if dates is not None:
        df = df.reindex(dates)
        if pd.isna(df["open"].iloc[0]):
            raise ValueError(f"{name} 首个交易日无开盘价")
        close = df["close"].astype(float).ffill()
    else:
        close = df["close"].astype(float)
    open_ = df["open"].astype(float)
    if close.isna().any() or (dates is None and open_.isna().any()):
        raise ValueError(f"{name} 基准数据存在缺失")

    nav = INITIAL_CAPITAL * close / float(open_.iloc[0])
    returns = nav.pct_change()
    returns.iloc[0] = nav.iloc[0] / INITIAL_CAPITAL - 1.0
    exposure = pd.Series(1.0, index=nav.index)
    cash_ratio = pd.Series(0.0, index=nav.index)
    weights = pd.DataFrame(
        {"NASDAQ": 1.0, "TECH": 0.0, "OIL": 0.0, "GOLD": 0.0, "CASH": 0.0},
        index=nav.index,
    )
    trades = pd.DataFrame(
        [
            {
                "strategy": name,
                "date": nav.index[0],
                "asset": "NASDAQ",
                "side": "BUY_BASE",
                "shares": INITIAL_CAPITAL / float(open_.iloc[0]),
                "price": float(open_.iloc[0]),
                "value": INITIAL_CAPITAL,
                "fee": 0.0,
            }
        ]
    )
    stats = summarize(
        nav=nav,
        returns=returns,
        exposure=exposure,
        cash_ratio=cash_ratio,
        weights=weights,
        trades=trades,
        initial=INITIAL_CAPITAL,
    )
    stats["final_weights"] = weights.iloc[-1].to_dict()
    return {
        "name": name,
        "nav": nav,
        "returns": returns,
        "exposure": exposure,
        "cash": cash_ratio,
        "weights": weights,
        "trades": trades,
        "contrib": None,
        "stats": stats,
    }


def _weight_text(value):
    if abs(value) < 1e-9:
        return "0%"
    if abs(value - 1.0) < 1e-9:
        return "100%"
    return f"{value:.2%}"


OPERATION_DESCRIPTIONS = {
    "策略1_70被动": "a.70%纳指长持；b.15%k+5%o+10%a长持",
    "策略2_70技术": "a.70%纳指月线EMA8/13；b.15%k 5%o 10%a周线EMA8/13；空闲仓位不补",
    "策略2+_70技术": "a.70%纳指月线EMA8/13+MACD(6,13,5)；b.15%k 5%o 10%a周线EMA8/13+MACD(6,13,5)；空闲仓位不补",
    "策略3_50半技术": "a.50%纳指长持；b.20%n 15%k 5%o 10%a周线EMA8/13；空闲仓位不补",
    "策略3+_50半技术": "a.50%纳指长持；b.20%n 15%k 5%o 10%a周线EMA8/13+MACD(6,13,5)；空闲仓位不补",
    "策略4_50选技术补": "a.50%纳指513100长持；b.40%中线周选股周EMA 5日涨幅；c.10%短线日选股日EMA 5日涨幅；空闲仓位用513100补",
    "策略4+_50选技术补": "a.50%纳指513100长持；b.40%中线周选股周EMA+MACD(6,13,5) 5日涨幅；c.10%短线日选股日EMA+MACD(6,13,5) 5日涨幅；空闲仓位用513100补",
    "策略5_50选技术不补": "a.50%纳指513100长持；b.40%中线周选股周EMA 5日涨幅；c.10%短线日选股日EMA 5日涨幅；空闲仓位不补",
    "策略5+_50选技术不补": "a.50%纳指513100长持；b.40%中线周选股周EMA+MACD(6,13,5) 5日涨幅；c.10%短线日选股日EMA+MACD(6,13,5) 5日涨幅；空闲仓位不补",
    "策略6_50选增强技术补": "a.25%纳指513100长持；25%纳指科技159509长持；b.40%中线周选股周EMA 5日涨幅；c.10%短线日选股日EMA 5日涨幅；空闲仓位用159509补",
    "策略6+_50选增强技术补": "a.25%纳指513100长持；25%纳指科技159509长持；b.40%中线周选股周EMA+MACD(6,13,5) 5日涨幅；c.10%短线日选股日EMA+MACD(6,13,5) 5日涨幅；空闲仓位用159509补",
    "策略7_50选增强技术不补": "a.25%纳指513100长持；25%纳指科技159509长持；b.40%中线周选股周EMA 5日涨幅；c.10%短线日选股日EMA 5日涨幅；空闲仓位不补",
    "策略7+_50选增强技术不补": "a.25%纳指513100长持；25%纳指科技159509长持；b.40%中线周选股周EMA+MACD(6,13,5) 5日涨幅；c.10%短线日选股日EMA+MACD(6,13,5) 5日涨幅；空闲仓位不补",
    "100%纳指中等周期": "策略1~3同期，首日开盘100%买入513100并持有，不调仓",
    "100%纳指短周期": "策略4同期，首日开盘100%买入513100并持有，不调仓",
    "100%纳指全周期": "513100全部历史，首日开盘100%买入并持有，不调仓",
}


def _normalized(weights):
    total = sum(weights.values())
    return {key: value / total for key, value in weights.items()}


def build_sleeve_breakdown(dates, frames, open_df, close_df, signals, strategy4, simulate):
    """把各策略拆成 a/b/c 子仓，按子仓内部权重归一到 100% 独立计算年化。"""
    rows = []
    nasdaq_bh = load_benchmark(dates, "100%纳指")["stats"]

    def add(strategy, part, rule, original, allocation, stats):
        rows.append({
            "strategy": strategy,
            "part": part,
            "rule": rule,
            "original_weight": original,
            "allocation_100": allocation,
            "trading_days": stats["trading_days"],
            "final_nav": stats["final_nav"],
            "cumulative_return": stats["cumulative_return"],
            "cagr": stats["cagr"],
        })

    def base_stats(weights):
        return simulate("子仓", open_df, close_df, weights, {}, {}, None)["stats"]

    def tech_stats(weights, sig):
        return simulate("子仓", open_df, close_df, {}, weights, sig, None)["stats"]

    b_norm = _normalized({"TECH": 0.15, "OIL": 0.05, "GOLD": 0.10})
    add(
        "策略1_70被动", "a", "纳指长持", "70% 纳指", "100% 513100", nasdaq_bh
    )
    add(
        "策略1_70被动", "b", "k/o/a长持", "15%k + 5%o + 10%a",
        "50.00% k / 16.67% o / 33.33% a", base_stats(b_norm),
    )

    add(
        "策略2_70技术", "a", "纳指月线EMA8/13", "70% 纳指",
        "100% 513100月线", tech_stats({"NASDAQ": 1.0}, {"NASDAQ": signals[("NASDAQ", "M")]}),
    )
    add(
        "策略2_70技术", "b", "k/o/a周线EMA8/13", "15%k + 5%o + 10%a",
        "50.00% k / 16.67% o / 33.33% a",
        tech_stats(b_norm, {a: signals[(a, "W")] for a in b_norm}),
    )

    add(
        "策略2+_70技术", "a", "纳指月线EMA8/13+MACD", "70% 纳指",
        "100% 513100月线",
        tech_stats({"NASDAQ": 1.0}, {"NASDAQ": signals[("NASDAQ", "M_MACD")]}),
    )
    add(
        "策略2+_70技术", "b", "k/o/a周线EMA8/13+MACD", "15%k + 5%o + 10%a",
        "50.00% k / 16.67% o / 33.33% a",
        tech_stats(b_norm, {a: signals[(a, "W_MACD")] for a in b_norm}),
    )

    add(
        "策略3_50半技术", "a", "纳指长持", "50% 纳指", "100% 513100", nasdaq_bh
    )
    nkoa_norm = _normalized({"NASDAQ": 0.20, "TECH": 0.15, "OIL": 0.05, "GOLD": 0.10})
    add(
        "策略3_50半技术", "b", "n/k/o/a周线EMA8/13", "20%n + 15%k + 5%o + 10%a",
        "40.00% n / 30.00% k / 10.00% o / 20.00% a",
        tech_stats(nkoa_norm, {a: signals[(a, "W")] for a in nkoa_norm}),
    )

    add(
        "策略3+_50半技术", "a", "纳指长持", "50% 纳指", "100% 513100", nasdaq_bh
    )
    add(
        "策略3+_50半技术", "b", "n/k/o/a周线EMA8/13+MACD", "20%n + 15%k + 5%o + 10%a",
        "40.00% n / 30.00% k / 10.00% o / 20.00% a",
        tech_stats(nkoa_norm, {a: signals[(a, "W_MACD")] for a in nkoa_norm}),
    )

    rows.extend(strategy4["sleeve_breakdown"])
    return rows



def build_report(results):
    """按 REPORT_FIELDS 的固定字段和顺序生成展示表。"""
    labels = [label for _, label in REPORT_FIELDS]
    columns = {}
    for result in results:
        s = result["stats"]
        w = s["final_weights"]
        columns[result["name"]] = [
            OPERATION_DESCRIPTIONS[result["name"]],
            f"{s['start_date']}~{s['end_date']} / {s['trading_days']}",
            f"{s['final_nav']:,.2f}",
            f"{s['cumulative_return']:.2%}",
            f"{s['cagr']:.2%}",
            f"{s['avg_annual_return']:.2%}",
            f"{s['annual_volatility']:.2%}",
            f"{s['max_drawdown']:.2%}",
            f"{s['max_drawdown_start']}→{s['max_drawdown_end']}",
            str(s["max_drawdown_recovery"]),
            f"{s['calmar']:.3f}",
            f"{s['sharpe']:.3f}",
            f"{s['sortino']:.3f}",
            f"{s['longest_underwater_days']} 天",
            f"{s['end_underwater_days']} 天",
            f"{s['avg_exposure']:.2%}",
            f"{s['avg_cash']:.2%}",
            f"{s['avg_holdings']:.2f}",
            f"{s['n_trades']}（{s['n_buy']}/{s['n_sell']}）",
            f"{s['turnover_ratio']:.3f}",
            f"{s['best_day']:.2%} / {s['worst_day']:.2%}",
            f"{s['positive_day_ratio']:.2%}",
            f"{s['best_year']:.2%}",
            f"{s['worst_year']:.2%}",
            f"{s['positive_year_ratio']:.2%}",
            "/".join(
                _weight_text(w[key]).rstrip("%")
                for key in ["NASDAQ", "TECH", "OIL", "GOLD", "CASH"]
            )
            + "%",
        ]
    return pd.DataFrame(columns, index=labels)


def run_all():
    from strategy4 import run_strategy4

    strategy4 = run_strategy4()
    dates = strategy4["nav"].index
    if dates[0] < pd.Timestamp(UNIFIED_START):
        raise ValueError(
            f"策略4起点 {dates[0].date()} 早于统一起点下限 {UNIFIED_START}"
        )

    frames, open_full, close_full, _, calendar, _ = load_panel()
    calendar = pd.DatetimeIndex(sorted(set(calendar).union(set(dates))))
    open_df = open_full.reindex(dates)
    close_df = close_full.reindex(dates).ffill()
    if close_df.isna().any().any():
        raise ValueError("统一区间内策略1~3收盘价前向填充后仍有缺失")
    start = dates[0]
    signals = build_strategy_signals(frames, calendar, dates)

    tradable = open_df.notna()
    panel = pd.concat(
        [
            open_df.add_suffix("_open"),
            close_df.add_suffix("_close"),
            tradable.add_suffix("_tradable"),
        ],
        axis=1,
    )
    panel.to_csv(
        PROCESSED / "strategy_prices.csv", encoding="utf-8-sig", index_label="date"
    )

    s2_signals = {
        a: signals[(a, "M" if a == "NASDAQ" else "W")]
        for a in STRATEGY_ASSETS
    }
    s3_signals = {a: signals[(a, "W")] for a in STRATEGY_ASSETS}
    s2_signals_plus = {
        a: signals[(a, "M_MACD" if a == "NASDAQ" else "W_MACD")]
        for a in STRATEGY_ASSETS
    }
    s3_signals_plus = {a: signals[(a, "W_MACD")] for a in STRATEGY_ASSETS}

    strategy_defs = [
        ("策略1_70被动", STRATEGY_WEIGHTS, {}, {}, None),
        ("策略2_70技术", {}, STRATEGY_WEIGHTS, s2_signals, None),
        ("策略2+_70技术", {}, STRATEGY_WEIGHTS, s2_signals_plus, None),
        (
            "策略3_50半技术",
            STRATEGY3_BASE_WEIGHTS,
            STRATEGY3_TECH_WEIGHTS,
            s3_signals,
            None,
        ),
        (
            "策略3+_50半技术",
            STRATEGY3_BASE_WEIGHTS,
            STRATEGY3_TECH_WEIGHTS,
            s3_signals_plus,
            None,
        ),
        ("策略2_闲钱纳指", {}, STRATEGY_WEIGHTS, s2_signals, "NASDAQ"),
        (
            "策略3_闲钱纳指",
            STRATEGY3_BASE_WEIGHTS,
            STRATEGY3_TECH_WEIGHTS,
            s3_signals,
            "NASDAQ",
        ),
    ]

    benchmark = load_benchmark()
    simulated = [
        simulate(name, open_df, close_df, base, tech, sig, sweep)
        for name, base, tech, sig, sweep in strategy_defs
    ]
    benchmark_mid = load_benchmark(dates, "100%纳指中等周期")
    benchmark_short = load_benchmark(dates, "100%纳指短周期")
    strategy4_variants = list(strategy4["variants"].values())
    detail_results = (
        [benchmark] + simulated + strategy4_variants + [benchmark_mid, benchmark_short]
    )
    results = [benchmark] + simulated

    sleeve_rows = build_sleeve_breakdown(
        dates=dates,
        frames=frames,
        open_df=open_df,
        close_df=close_df,
        signals=signals,
        strategy4=strategy4,
        simulate=simulate,
    )

    # 净值与仓位（策略1~3使用共同区间；策略4及短周期基准单独保存）
    nav_df = pd.DataFrame({r["name"]: r["nav"] for r in simulated})
    for r in simulated:
        nav_df[f"{r['name']}_return"] = r["returns"]
        nav_df[f"{r['name']}_exposure"] = r["exposure"]
        nav_df[f"{r['name']}_cash"] = r["cash"]
    nav_df.to_csv(
        RESULTS / "strategy_nav.csv", encoding="utf-8-sig", index_label="date"
    )
    pd.DataFrame(
        {"nav": benchmark["nav"], "return": benchmark["returns"]}
    ).to_csv(
        RESULTS / "benchmark_nasdaq_nav.csv",
        encoding="utf-8-sig",
        index_label="date",
    )

    # 交易明细
    trades_df = pd.concat([r["trades"] for r in results], ignore_index=True)
    trades_df.to_csv(
        RESULTS / "strategy_trades.csv", encoding="utf-8-sig", index=False
    )

    # 信号状态
    order = [
        ("NASDAQ", "W"),
        ("NASDAQ", "M"),
        ("TECH", "W"),
        ("OIL", "W"),
        ("GOLD", "W"),
    ]
    signal_df = pd.DataFrame(
        {
            f"{asset}_{freq}": signals[(asset, freq)][1]
            for asset, freq in order
        },
        index=dates,
    )
    signal_df.to_csv(
        RESULTS / "strategy_signals.csv", encoding="utf-8-sig", index_label="date"
    )

    # 详细数值指标（机器可读，包含策略4、三个纳指周期与闲钱变体）
    rows = []
    for r in detail_results:
        row = {"strategy": r["name"], **r["stats"]}
        for key in ["NASDAQ", "TECH", "OIL", "GOLD", "CASH"]:
            row[f"w_{key}"] = r["stats"]["final_weights"][key]
        row.pop("final_weights")
        rows.append(row)

    weight_fields = [f"w_{k}" for k in ["NASDAQ", "TECH", "OIL", "GOLD", "CASH"]]
    detail = (
        pd.DataFrame(rows)
        .set_index("strategy")
        .reindex(columns=SUMMARY_FIELDS + weight_fields)
    )
    detail.to_csv(
        RESULTS / "strategy_metrics_detail.csv",
        encoding="utf-8-sig",
        float_format="%.6f",
    )

    # 固定展示表：策略1~4 + 纳指中/短/全三个周期，字段和顺序不变
    report_names = [
        "策略1_70被动",
        "策略2_70技术",
        "策略2+_70技术",
        "策略3_50半技术",
        "策略3+_50半技术",
        "策略4_50选技术补",
        "策略4+_50选技术补",
        "策略5_50选技术不补",
        "策略5+_50选技术不补",
        "策略6_50选增强技术补",
        "策略6+_50选增强技术补",
        "策略7_50选增强技术不补",
        "策略7+_50选增强技术不补",
        "100%纳指中等周期",
        "100%纳指短周期",
        "100%纳指全周期",
    ]
    by_name = {r["name"]: r for r in detail_results}
    report = build_report([by_name[name] for name in report_names])

    # 子仓明细并入同一张表：每个 a/b/c 子仓按内部权重归一到 100% 独立回测
    sleeve_df = pd.DataFrame(sleeve_rows)
    sleeve_lookup = {
        (row["strategy"], row["part"]): row for _, row in sleeve_df.iterrows()
    }
    for part in ["a", "b", "c"]:
        label = f"{part}子仓（原始→100%口径；累计 / 年化）"
        values = {}
        for name in report_names:
            row = sleeve_lookup.get((name, part))
            if row is None:
                values[name] = "—"
            else:
                values[name] = (
                    f"{row['original_weight']} → {row['allocation_100']}；"
                    f"累计 {row['cumulative_return']:.2%}；年化 {row['cagr']:.2%}"
                )
        report.loc[label] = values

    report.to_csv(
        RESULTS / "strategy_metrics.csv",
        encoding="utf-8-sig",
        index_label="字段",
    )
    sleeve_df.to_csv(
        RESULTS / "strategy_sleeve_annual.csv",
        encoding="utf-8-sig",
        index=False,
        float_format="%.6f",
    )

    print(f"策略回测区间: {dates[0].date()} ~ {dates[-1].date()} "
          f"({len(dates)} 个交易日; 统一首日 {start.date()})")
    bench_stats = benchmark["stats"]
    print(f"100%纳指区间: {bench_stats['start_date']} ~ {bench_stats['end_date']} "
          f"({bench_stats['trading_days']} 个交易日; 513100 首条行情)")
    missing = open_df.isna().sum()
    print("各资产无行情日数: " + ", ".join(f"{a}={int(missing[a])}" for a in missing.index))
    print(f"成交价口径: 信号确认后下一交易日开盘价（近似 9:45）; 费率={FEE_RATE:.4f}")

    # 各策略 × 各标的的平均年化贡献（日贡献均值 × 252，合计=策略平均年化）
    own = {}
    for asset in STRATEGY_ASSETS:
        s = frames[asset]["close"]
        s = s[(s.index >= dates[0]) & (s.index <= dates[-1])]
        own[asset] = float(s.pct_change().dropna().mean() * 252)

    labels = {
        "NASDAQ": "513100 纳指",
        "TECH": "159908 创业板",
        "OIL": "160723 原油",
        "GOLD": "518880 黄金",
        "FEE": "费用",
    }
    contrib_annual = pd.DataFrame(
        {r["name"]: r["contrib"].mean() * 252 for r in simulated}
    )
    contrib_annual.index = [labels.get(i, i) for i in contrib_annual.index]
    contrib_annual.insert(
        0,
        "标的自身平均年化",
        pd.Series({labels[a]: own[a] for a in own}).reindex(contrib_annual.index),
    )
    total_row = contrib_annual.drop(columns=["标的自身平均年化"]).sum()
    total_row["标的自身平均年化"] = np.nan
    contrib_annual.loc["合计"] = total_row
    contrib_annual.to_csv(
        RESULTS / "strategy_asset_annual.csv",
        encoding="utf-8-sig",
        float_format="%.6f",
    )

    print("\n各标的平均年化贡献（日贡献均值×252；合计=策略平均年化）:")
    show = contrib_annual.copy()
    for col in show.columns:
        show[col] = show[col].map(lambda x: f"{x:.2%}" if pd.notna(x) else "-")
    print(show.to_string())

    print("\n固定字段对比（策略1~4 + 纳指中/短/全周期；字段与顺序固定）:")
    print(report.to_string())

    print("\n结果文件: results/reports/strategy_metrics.csv（单表固定字段+子仓明细）, "
          "strategy_sleeve_annual.csv（子仓独立年化）, "
          "strategy_metrics_detail.csv（12组合数值明细）, strategy_nav.csv, "
          "strategy4_nav.csv, strategy4_trades.csv, strategy4_selections.csv, "
          "strategy4_targets.csv, benchmark_nasdaq_nav.csv, "
          "strategy_asset_annual.csv, strategy_trades.csv, strategy_signals.csv")
    print("数据文件: data/processed/strategy_prices.csv, strategy4_prices.csv")
    return detail_results, detail


if __name__ == "__main__":
    run_all()

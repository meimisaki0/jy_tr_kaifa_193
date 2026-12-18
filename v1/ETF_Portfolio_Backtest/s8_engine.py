"""S8风 策略回测引擎（网站集成版，月线风控）。

网站单文件策略插槽：本文件位于 v1/ETF_Portfolio_Backtest/on_run_py/，
该目录必须且只能有一个文件，且必须是 .py 文件；替换本文件即可更换策略。
入口依赖 CODES 与 run()。
对外接口：
    CODES = [...]                             # 日报需要补齐行情的 6 位标的代码
    run() -> dict                             # 完整 JSON 载荷；期末日从 S8_END_DATE 读取
    run_variant(name) -> dict                 # s8风 / s8风-4 / s8风-6 / s8风-8（可选）
    latest_only() -> dict                     # 只返回最新持仓 + 次日目标（可选）

不依赖任何 _tmp_* 脚本，只依赖上级目录的 config / strategy4 / metrics / signals。

S8风 规则（按层）：
    长线-长纳指补（513100 纳指ETF）：
        标准 20% 底仓；空闲仓位 20%-100%：日线收盘同时站上 EMA8 与 EMA13 时才全买纳指，
        否则持现金。
        月线风控：月K盘中（含未收盘当月）收盘同时低于月线 EMA8、EMA13 时，最终仓位 ×0.5。
    长线-技术长费半（501225 费半ETF）：
        标准 30%：日线收盘在 MA32 上方持有 30%，在 MA32 下方清仓 0%。
        月线风控：月K盘中（含未收盘当月）收盘同时低于月线 EMA8、EMA13 时，最终仓位 ×0.5。
    中线-中线选股：
        标准 40%：N/K/O/A 四个池子每周各挑涨幅第一的标的，
        用周线 MACD 控制 0 / 50% / 100% 仓位。
    短线-短线选股：
        标准 10%：N/K/O/A 四个池子每天各挑涨幅第一的标的，
        用日线 MACD 控制仓位（0 / 50% / 100%）。

区间  2024-05-20 ~ 2026-12-07（666 交易日），万1.2 单边，100 股取整
可选：
    monthly_mdd_threshold=-0.04  自然月内回撤达阈值即清仓，至下月恢复（S8风-4）
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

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
from strategy4 import (
    ASSETS,
    build_ema_states,
    build_rank_inputs,
    build_selections,
    load_panel,
)

# ---------------------------------------------------------------- 常量
CODES = list(ASSETS)                 # 单文件策略插槽：日报需要补齐行情的标的
BASE = STRATEGY4_BASE_CODE          # 513100 纳指
FEE = "501225"                      # 费半
BASE_WEIGHTS = {BASE: 0.20, FEE: 0.30}
FEE_MA_WINDOW = 32
GATE_EMA_FAST = 8
GATE_EMA_SLOW = 13
EPS = 1e-6
LOT = 100
MIN_FEE = 0.0

ASSET_NAMES = {
    "513100": "纳指ETF", "501225": "费半ETF", "513880": "日经ETF",
    "513310": "韩国半导体ETF", "513290": "纳指生物科技ETF",
    "515980": "人工智能ETF", "159770": "机器人ETF", "512480": "半导体ETF",
    "160723": "华宝油气LOF", "513350": "标普油气上游ETF", "561760": "中油ETF",
    "518880": "黄金ETF", "517520": "黄金股ETF", "161226": "白银LOF",
}
ASSET_ALIAS = {
    "513100": "ndx", "501225": "sox", "513880": "225", "513310": "kos",
    "513290": "nbi", "515980": "人", "159770": "机", "512480": "半",
    "160723": "wti", "513350": "xop", "561760": "zzo", "518880": "xau",
    "517520": "ssh", "161226": "xag",
}
CATEGORY_CODES = {
    "NASDAQ": {"513100"},
    "TECH": {"501225", "513880", "513310", "513290", "159770", "512480", "515980"},
    "OIL": {"160723", "513350", "561760"},
    "GOLD": {"518880", "517520", "161226"},
}
POOL_LABEL = {"N": "纳指池", "K": "A股科技池", "O": "原油池", "A": "黄金池"}

#: S8风：月线风控只作用于这两个标的；月K盘中(含未收盘当月)收盘同时低于月线 EMA8、EMA13 时最终仓位×0.5
RISK_CODES = (BASE, FEE)
RISK_FACTOR = 0.5
RISK_RULE = "513100 / 501225 月K盘中(含未收盘当月)收盘 < 月线EMA8 且 < 月线EMA13 时，最终仓位×0.5"


# ---------------------------------------------------------------- 基础工具

#: A股法定休市日（ISO yyyy-mm-dd）。"次日"会跳过周末与这里登记的日期，落到下一个交易日。
#: 维护时按年份把交易所公告的休市日加进来即可（不含周末，周末自动跳过）。
TRADING_HOLIDAYS: set[str] = set()


def next_trading_day(ts) -> pd.Timestamp:
    """从 ts 的下一天起，跳过周末与法定休市日，返回下一个交易日。"""
    d = ts + pd.Timedelta(days=1)
    while d.weekday() >= 5 or d.date().isoformat() in TRADING_HOLIDAYS:
        d += pd.Timedelta(days=1)
    return d


def _fee(value: float) -> float:
    if value <= 0:
        return 0.0
    return max(value * FEE_RATE, MIN_FEE)


def _lot_round(shares: float) -> int:
    return int(shares // LOT) * LOT


def _to_exec(cond: pd.Series, calendar: pd.DatetimeIndex,
             dates: pd.DatetimeIndex, fill: float) -> pd.Series:
    """收盘信号顺延一个交易日，再对齐到回测日期。"""
    series = cond.reindex(calendar).ffill()
    return series.shift(1).reindex(dates).fillna(fill)


def rule_raw(close_full: pd.Series, rule) -> pd.Series:
    """收盘当日原始信号（未顺延）。"""
    kind = rule[0]
    if kind == "none":
        return pd.Series(True, index=close_full.index).astype(float)
    if kind == "ema":
        f, s = rule[1], rule[2]
        ef = close_full.ewm(span=f, adjust=False).mean()
        es = close_full.ewm(span=s, adjust=False).mean()
        raw = (close_full > ef) & (close_full > es)
    elif kind == "ema_slow":
        s = rule[2]
        raw = close_full > close_full.ewm(span=s, adjust=False).mean()
    elif kind == "ma":
        n = rule[1]
        raw = close_full > close_full.rolling(n).mean()
    else:
        raise ValueError(rule)
    return raw.astype(float)


def rule_signal(close_full: pd.Series, calendar, dates, rule) -> pd.Series:
    """rule: ("ema", f, s) / ("ema_slow", f, s) / ("ma", n) / ("none",)

    回测用：收盘信号顺延一个交易日，避免用当日收盘价在当日开盘成交。
    """
    return _to_exec(rule_raw(close_full, rule), calendar, dates, 0.0).astype(bool)


def rule_signal_last(close_full: pd.Series, calendar, dates, rule) -> float:
    """最后交易日收盘的原始信号（不顺延），供次日目标使用。"""
    series = rule_raw(close_full, rule).reindex(calendar).ffill()
    last = dates[-1]
    if last not in series.index:
        return 0.0
    value = series.loc[last]
    return 0.0 if pd.isna(value) else float(value)


# ---------------------------------------------------------------- 月线风控（S8风）
def _data_raw_dir() -> Path:
    """定位 data/raw：兼容策略文件放在 on_run_py/ 或回测根目录两种布局。"""
    here = Path(__file__).resolve().parent
    for base in (here, here.parent):
        if (base / "data" / "raw").is_dir():
            return base / "data" / "raw"
    return here.parent / "data" / "raw"


def _monthly_risk_raw(code: str, dates: pd.DatetimeIndex):
    """逐日判断月线风控：当日收盘价作为「未收盘当月」的临时月K收盘，
    计算含当月的月线 EMA8/EMA13；收盘同时低于两条 EMA 记为触发。

    返回 (raw_signal: bool Series index=评估交易日, last_info: dict)。
    raw_signal 在 T 日收盘后可知，T+1 开盘生效。
    """
    path = _data_raw_dir() / f"{code}.csv"
    df = pd.read_csv(path, parse_dates=["date"])
    close = (
        df.dropna(subset=["close"])
        .set_index("date")["close"]
        .astype(float)
        .sort_index()
        .loc[: dates[-1]]
    )
    if close.empty:
        raise RuntimeError(f"{code} 没有可用行情，无法计算月线风控")
    monthly = close.resample("ME").last().dropna()
    e8 = monthly.ewm(span=8, adjust=False).mean()
    e13 = monthly.ewm(span=13, adjust=False).mean()
    months = monthly.index.to_period("M")

    # 评估日：从 dates 首日的上一交易日开始（供 shift 到首日），到 dates 最后一日
    left = max(close.index.searchsorted(dates[0], side="left") - 1, 0)
    right = close.index.searchsorted(dates[-1], side="right")
    eval_days = close.index[left:right]
    if len(eval_days) == 0:
        raise RuntimeError(f"{code} 在回测区间内没有行情，无法计算月线风控")

    raw = pd.Series(False, index=eval_days)
    last_detail = {"price": None, "ema8": None, "ema13": None, "risk": False}
    for t in eval_days:
        px = float(close.loc[t])
        ym = t.to_period("M")
        k = months.searchsorted(ym, side="left")  # 严格早于当月的已完成月份数
        if k > 0:
            prev_idx = monthly.index[k - 1]
            e8p = float(e8.loc[prev_idx])
            e13p = float(e13.loc[prev_idx])
            e8t = e8p + (px - e8p) * 2.0 / (8 + 1)
            e13t = e13p + (px - e13p) * 2.0 / (13 + 1)
        else:
            e8t = e13t = px
        hit = (px < e8t) and (px < e13t)
        raw.loc[t] = hit
        if t == eval_days[-1]:
            last_detail = {
                "price": px, "ema8": float(e8t), "ema13": float(e13t), "risk": bool(hit),
            }
    return raw, last_detail


def build_monthly_risk(dates: pd.DatetimeIndex, codes=RISK_CODES):
    """返回 (exec_factors, last_factors, last_details)。

    exec_factors: DataFrame(index=dates, columns=codes)，值为 1.0/0.5；
                  T 日收盘信号已顺延到下一交易日，直接用于 T 日开盘调仓。
    last_factors: {code: 1.0/0.5}，按最后日期收盘计算，供次日目标使用。
    last_details: 每个标的最后日期的收盘价与月线 EMA8/EMA13 值。
    """
    exec_factors = pd.DataFrame(1.0, index=dates, columns=list(codes))
    last_factors: dict[str, float] = {}
    last_details: dict[str, dict] = {}
    for code in codes:
        raw, detail = _monthly_risk_raw(code, dates)
        exec_sig = raw.shift(1).reindex(dates).ffill().fillna(False).astype(bool)
        exec_factors[code] = np.where(exec_sig.to_numpy(), RISK_FACTOR, 1.0)
        last_factors[code] = RISK_FACTOR if detail["risk"] else 1.0
        last_details[code] = detail
    return exec_factors, last_factors, last_details


# ---------------------------------------------------------------- 回测核心
def simulate(
    open_df: pd.DataFrame,
    close_df: pd.DataFrame,
    dates: pd.DatetimeIndex,
    mid_selection: pd.DataFrame,
    short_selection: pd.DataFrame,
    daily_state: pd.DataFrame,
    weekly_state: pd.DataFrame,
    name: str = "S8风",
    base_weights: dict | None = None,
    base_scales: dict | None = None,
    sweep_code: str | None = BASE,
    sweep_gate: np.ndarray | None = None,
    sweep_exit: bool = True,
    monthly_mdd_threshold: float | None = None,
    risk_factors: pd.DataFrame | None = None,
) -> dict:
    """执行 S8风 逐日回测；monthly_mdd_threshold 为 None 时不做月内熔断。
    risk_factors: index=dates, columns=标的代码，值为 1.0/0.5 的月线风控系数。"""
    base_weights = dict(base_weights or BASE_WEIGHTS)
    assets = ASSETS
    base = {c: 0.0 for c in assets}
    mid = {c: 0.0 for c in assets}
    short = {c: 0.0 for c in assets}
    sweep = {c: 0.0 for c in assets}
    cash = float(INITIAL_CAPITAL)
    trades: list[dict] = []
    nav_list, exposure_list, cash_list, weight_rows = [], [], [], []

    def held(code: str) -> float:
        return base[code] + mid[code] + short[code] + sweep[code]

    def rf_at(code: str, date) -> float:
        if risk_factors is None or code not in risk_factors.columns:
            return 1.0
        try:
            return float(risk_factors.at[date, code])
        except (KeyError, TypeError, ValueError):
            return 1.0

    def record(date, sleeve, code, side, shares, price):
        category = ("BASE" if sleeve == "BASE" else
                    "SWEEP" if sleeve == "SWEEP" else
                    "MID" if sleeve == "MID" else "SHORT")
        trades.append({
            "date": date, "sleeve": sleeve, "category": category,
            "asset": code, "side": side, "shares": shares, "price": price,
            "value": shares * price, "fee": _fee(shares * price),
        })

    def sell(book, sleeve, code, desired_value, price, date, side="SELL"):
        nonlocal cash
        if pd.isna(price) or desired_value <= EPS:
            return 0.0
        target = min(desired_value / price, book[code])
        lot_target = _lot_round(target)
        shares = lot_target if lot_target >= LOT else target
        if shares <= EPS:
            return 0.0
        value = shares * price
        book[code] -= shares
        cash += value - _fee(value)
        record(date, sleeve, code, side, shares, price)
        return value

    def buy(book, sleeve, code, desired_value, price, date):
        nonlocal cash
        if pd.isna(price) or desired_value <= EPS:
            return 0.0
        # 资金不足时先卖补仓层的纳指腾挪
        if sweep_code and cash + EPS < desired_value:
            if code == sweep_code:
                transfer = min(desired_value - cash, sweep[code] * price)
                if transfer > EPS:
                    shares = _lot_round(transfer / price)
                    if shares >= LOT:
                        sweep[code] -= shares
                        book[code] += shares
                        desired_value -= shares * price
            else:
                p = float(open_df.at[date, sweep_code])
                if pd.notna(p):
                    sell(sweep, "SWEEP", sweep_code, desired_value - cash, p, date, "SELL_SWEEP")
        if cash <= MIN_FEE + EPS:
            return 0.0
        spend = min(desired_value, cash / (1.0 + FEE_RATE))
        if spend <= EPS:
            return 0.0
        shares = _lot_round(spend / price)
        if shares < LOT:
            return 0.0
        actual = shares * price
        book[code] += shares
        cash -= actual + _fee(actual)
        record(date, sleeve, code, "BUY", shares, price)
        return actual

    def rebalance_to(book, sleeve, targets, date):
        for code in assets:
            price = open_df.at[date, code]
            if pd.isna(price):
                continue
            current = book[code] * price
            if current > targets.get(code, 0.0) + EPS:
                sell(book, sleeve, code, current - targets.get(code, 0.0), float(price), date)

    def sleeve_targets(selection, states, weights, date, nav_open):
        targets = {}
        for category, pool in STRATEGY4_POOLS.items():
            selected = selection.at[date, category]
            weight = weights[category] if weights else STRATEGY4_SHORT_WEIGHT
            state = float(states.at[date, selected])
            for code in pool:
                targets[code] = (
                    weight * nav_open * state * rf_at(selected, date)
                    if code == selected else 0.0
                )
        return targets

    def buy_underweight(book, sleeve, selection, states, weights, date, nav_open, mark_open):
        for category, pool in STRATEGY4_POOLS.items():
            selected = selection.at[date, category]
            weight = weights[category] if sleeve == "MID" else STRATEGY4_SHORT_WEIGHT
            target = weight * nav_open * float(states.at[date, selected]) * rf_at(selected, date)
            current = sum(book[code] * mark_open[code] for code in pool)
            if target - current > EPS:
                buy(book, sleeve, selected, target - current,
                    open_df.at[date, selected], date)

    def clear_all(date):
        for code in assets:
            price = open_df.at[date, code]
            if pd.isna(price):
                continue
            for sleeve_name, book in (("BASE", base), ("MID", mid),
                                      ("SHORT", short), ("SWEEP", sweep)):
                if book[code] > EPS:
                    sell(book, sleeve_name, code, book[code] * price,
                         float(price), date, "SELL_FREEZE")

    # 月内熔断状态
    freeze_on = monthly_mdd_threshold is not None
    frozen = False
    frozen_ym = None
    current_ym = None
    month_peak = float(INITIAL_CAPITAL)
    freeze_events: list[dict] = []
    frozen_days = 0
    sleeve_snapshot: dict | None = None

    for i, date in enumerate(dates):
        ym = (date.year, date.month)
        open_row = open_df.loc[date]
        mark_open = open_row.copy() if i == 0 else open_row.where(
            open_row.notna(), close_df.iloc[i - 1])
        nav_open = cash + sum(held(c) * mark_open[c] for c in assets)

        if ym != current_ym:
            current_ym = ym
            month_peak = nav_open
            if frozen and frozen_ym != ym:
                frozen = False
                frozen_ym = None

        if frozen:
            clear_all(date)
            nav = cash
            weights = {c: 0.0 for c in assets}
            weights["CASH"] = 1.0
            nav_list.append(nav)
            exposure_list.append(0.0)
            cash_list.append(1.0)
            weight_rows.append(weights)
            sleeve_snapshot = {
                "base": {}, "mid": {}, "short": {}, "sweep": {},
                "cash": 1.0,
            }
            frozen_days += 1
            if cash > month_peak:
                month_peak = cash
            continue

        nav_open = cash + sum(held(c) * mark_open[c] for c in assets)

        # 1) 底仓：每日按 w×scale×开盘净值拉回目标，避免建仓后随价格漂移
        for code, w in base_weights.items():
            if w <= 0:
                continue
            scale = 1.0
            if base_scales and code in base_scales:
                scale = float(base_scales[code][i])
            price = open_df.at[date, code]
            if pd.isna(price):
                continue
            target = w * scale * rf_at(code, date) * nav_open
            current = base[code] * price
            if current > target + EPS:
                sell(base, "BASE", code, current - target, float(price), date)
            elif target - current > EPS:
                buy(base, "BASE", code, target - current, float(price), date)

        # 2) 中线（周线 MACD state）
        mt = sleeve_targets(mid_selection, weekly_state, STRATEGY4_MID_WEIGHTS, date, nav_open)
        rebalance_to(mid, "MID", mt, date)
        buy_underweight(mid, "MID", mid_selection, weekly_state,
                        STRATEGY4_MID_WEIGHTS, date, nav_open, mark_open)

        # 3) 短线（日线 MACD state）
        st = sleeve_targets(short_selection, daily_state, None, date, nav_open)
        rebalance_to(short, "SHORT", st, date)
        buy_underweight(short, "SHORT", short_selection, daily_state,
                        None, date, nav_open, mark_open)

        # 4) 补仓层（S8风：513100 风控触发时，补仓额度按 S8 原始额度×0.5）
        if sweep_code:
            raw_base_total = 0.0
            for c, w in base_weights.items():
                if w <= 0:
                    continue
                sc = 1.0
                if base_scales and c in base_scales:
                    sc = float(base_scales[c][i])
                raw_base_total += w * sc
            raw_mid_total = 0.0
            for cat in STRATEGY4_POOLS:
                sel = mid_selection.at[date, cat]
                if isinstance(sel, str):
                    raw_mid_total += STRATEGY4_MID_WEIGHTS[cat] * float(weekly_state.at[date, sel])
            raw_short_total = 0.0
            for cat in STRATEGY4_POOLS:
                sel = short_selection.at[date, cat]
                if isinstance(sel, str):
                    raw_short_total += STRATEGY4_SHORT_WEIGHT * float(daily_state.at[date, sel])
            raw_sweep_weight = max(0.0, 1.0 - raw_base_total - raw_mid_total - raw_short_total)

            gate_on = True if sweep_gate is None else bool(sweep_gate[i])
            price = open_df.at[date, sweep_code]
            current = sweep[sweep_code] * price if pd.notna(price) else 0.0
            sr = rf_at(sweep_code, date)
            if gate_on:
                if sr >= 1.0 - EPS:
                    if cash > EPS and pd.notna(price):
                        buy(sweep, "SWEEP", sweep_code, cash, float(price), date)
                else:
                    desired = raw_sweep_weight * sr * nav_open
                    if desired - current > EPS and pd.notna(price):
                        buy(sweep, "SWEEP", sweep_code, desired - current, float(price), date)
                    elif current - desired > EPS and pd.notna(price):
                        sell(sweep, "SWEEP", sweep_code, current - desired,
                             float(price), date, "SELL_SWEEP")
            elif sweep_exit and pd.notna(price) and current > EPS:
                sell(sweep, "SWEEP", sweep_code, current, float(price), date, "SELL_SWEEP")

        close = close_df.loc[date]
        nav = cash + sum(held(c) * close[c] for c in assets)
        weights = {c: held(c) * close[c] / nav for c in assets}
        weights["CASH"] = cash / nav
        nav_list.append(nav)
        exposure_list.append((nav - cash) / nav)
        cash_list.append(cash / nav)
        weight_rows.append(weights)

        def _sv(book):
            out = {}
            for c in assets:
                p = close[c]
                if pd.notna(p) and book[c] * p / nav > 1e-4:
                    out[c] = book[c] * p / nav
            return out

        sleeve_snapshot = {
            "base": _sv(base), "mid": _sv(mid),
            "short": _sv(short), "sweep": _sv(sweep),
            "cash": cash / nav,
        }

        if nav > month_peak:
            month_peak = nav
        if freeze_on and month_peak > 0:
            dd = nav / month_peak - 1.0
            if dd <= monthly_mdd_threshold:
                frozen = True
                frozen_ym = ym
                freeze_events.append({
                    "month": f"{ym[0]}-{ym[1]:02d}",
                    "trigger_date": date.date().isoformat(),
                    "month_drawdown": dd,
                })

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
    return {
        "name": name,
        "nav": nav_series,
        "returns": returns,
        "weights": weights_df,
        "trades": trades_df,
        "stats": stats,
        "sleeves_last": sleeve_snapshot,
        "freeze": {
            "enabled": freeze_on,
            "threshold": monthly_mdd_threshold,
            "events": freeze_events,
            "frozen_days": frozen_days,
        },
    }


# ---------------------------------------------------------------- 次日目标
def next_targets(
    mid_selection, short_selection, weekly_macd, daily_macd,
    last_date, nav: float, fee_scale_last: float, gate_last: bool,
    risk_last: dict[str, float] | None = None,
) -> dict:
    """按 T 日收盘信号推算 T+1 开盘的理论目标仓位（按层级拆分）。

    risk_last: {code: 1.0/0.5}；513100/501225 触发月线风控时最终仓位×0.5。
    """
    risk_last = risk_last or {}

    def rf(code: str) -> float:
        return float(risk_last.get(code, 1.0))

    layers = {"base": [], "mid": [], "short": [], "sweep": []}
    totals = {"base": 0.0, "mid": 0.0, "short": 0.0, "sweep": 0.0}
    raw_totals = {"base": 0.0, "mid": 0.0, "short": 0.0}

    for code, w in BASE_WEIGHTS.items():
        scale = fee_scale_last if code == FEE else 1.0
        raw_weight = w * scale
        raw_totals["base"] += raw_weight
        factor = rf(code)
        weight = raw_weight * factor
        layers["base"].append({
            "code": code, "alias": ASSET_ALIAS.get(code, code),
            "name": ASSET_NAMES.get(code, code),
            "weight": weight, "enabled": scale > 0,
            "risk_factor": factor,
            "rule": ("收盘 > MA32" if code == FEE else "每日拉回 20%"),
        })
        totals["base"] += weight

    for cat in STRATEGY4_POOLS:
        code = mid_selection.at[last_date, cat]
        state = float(weekly_macd.at[last_date, code])
        raw_weight = STRATEGY4_MID_WEIGHTS[cat] * state
        raw_totals["mid"] += raw_weight
        factor = rf(code)
        weight = raw_weight * factor
        layers["mid"].append({
            "pool": cat, "pool_name": POOL_LABEL[cat],
            "code": code, "alias": ASSET_ALIAS.get(code, code),
            "name": ASSET_NAMES.get(code, code),
            "state": state, "quota": STRATEGY4_MID_WEIGHTS[cat],
            "weight": weight, "risk_factor": factor,
        })
        totals["mid"] += weight

    for cat in STRATEGY4_POOLS:
        code = short_selection.at[last_date, cat]
        state = float(daily_macd.at[last_date, code])
        raw_weight = STRATEGY4_SHORT_WEIGHT * state
        raw_totals["short"] += raw_weight
        factor = rf(code)
        weight = raw_weight * factor
        layers["short"].append({
            "pool": cat, "pool_name": POOL_LABEL[cat],
            "code": code, "alias": ASSET_ALIAS.get(code, code),
            "name": ASSET_NAMES.get(code, code),
            "state": state, "quota": STRATEGY4_SHORT_WEIGHT,
            "weight": weight, "risk_factor": factor,
        })
        totals["short"] += weight

    sweep_raw = 0.0
    if gate_last:
        sweep_raw = max(0.0, 1.0 - raw_totals["base"] - raw_totals["mid"] - raw_totals["short"])
    sweep_factor = rf(BASE)
    sweep_weight = sweep_raw * sweep_factor
    layers["sweep"].append({
        "code": BASE, "alias": ASSET_ALIAS.get(BASE, BASE),
        "name": ASSET_NAMES.get(BASE, BASE),
        "weight": sweep_weight,
        "enabled": bool(gate_last),
        "risk_factor": sweep_factor,
        "rule": "513100 日收盘同时 > EMA8 与 EMA13 时补满",
    })
    totals["sweep"] = sweep_weight

    targets: dict[str, float] = {}
    for group in ("base", "mid", "short", "sweep"):
        for item in layers[group]:
            targets[item["code"]] = targets.get(item["code"], 0.0) + item["weight"]

    # 全标的清单（含 0% 仓位），按权重降序；供网页“按标的合并”完整展示
    universe: dict[str, dict] = {}
    for code in list(BASE_WEIGHTS) + [c for pool in STRATEGY4_POOLS.values() for c in pool]:
        if code in universe:
            continue
        universe[code] = {
            "code": code,
            "alias": ASSET_ALIAS.get(code, code),
            "name": ASSET_NAMES.get(code, code),
            "weight": targets.get(code, 0.0),
        }

    total = sum(totals.values())
    risk_control = {
        code: {"triggered": bool(rf(code) < 1.0 - EPS), "factor": rf(code)}
        for code in RISK_CODES
    }
    return {
        "layers": layers,
        "layer_totals": totals,
        "targets": targets,
        "universe": sorted(universe.values(), key=lambda x: (-x["weight"], x["code"])),
        "by_category": _by_category(targets),
        "total_position": total,
        "cash": max(0.0, 1.0 - total),
        "risk_control": risk_control,
    }


def _by_category(weights: dict[str, float]) -> dict:
    out = {}
    for cat, codes in CATEGORY_CODES.items():
        out[cat] = sum(weights.get(c, 0.0) for c in codes if c in weights)
    out["CASH"] = max(0.0, 1.0 - sum(out.values()))
    return out


def _yearly(nav: pd.Series) -> list[dict]:
    try:
        year_end = nav.resample("YE").last()
    except ValueError:
        return []
    prev = year_end.shift(1)
    if len(prev):
        prev.iloc[0] = INITIAL_CAPITAL
    yearly = (year_end / prev - 1.0).dropna()
    return [{"year": int(idx.year), "return": float(val)} for idx, val in yearly.items()]


def _clean(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        val = float(obj)
        return None if (math.isnan(val) or math.isinf(val)) else round(val, 8)
    if isinstance(obj, (pd.Timestamp,)):
        return obj.date().isoformat()
    return obj


# ---------------------------------------------------------------- 对外入口
def run(
    monthly_mdd_threshold: float | None = None,
    with_trades: bool = False,
    with_positions: bool = True,
) -> dict:
    """跑一次 S8风（或带月内熔断的变体），返回可直接 json.dumps 的载荷。"""
    frames, open_df, close_df, dates, calendar, _start = load_panel()
    r5, r10 = build_rank_inputs(frames, calendar, dates)
    daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(
        frames, calendar, dates)
    mid_sel, short_sel, _ = build_selections(dates, r5, r10)

    fee_scale = rule_signal(frames[FEE]["close"], calendar, dates,
                            ("ma", FEE_MA_WINDOW)).astype(float)
    gate = rule_signal(frames[BASE]["close"], calendar, dates,
                       ("ema", GATE_EMA_FAST, GATE_EMA_SLOW))
    risk_exec, risk_last_factors, risk_last_details = build_monthly_risk(dates)

    if monthly_mdd_threshold is None:
        name = "S8风"
    else:
        name = f"S8风-{abs(int(round(monthly_mdd_threshold * 100)))}"

    res = simulate(
        open_df, close_df, dates, mid_sel, short_sel,
        daily_macd, weekly_macd,
        name=name,
        base_weights=BASE_WEIGHTS,
        base_scales={FEE: fee_scale.to_numpy()},
        sweep_code=BASE,
        sweep_gate=gate.to_numpy(),
        monthly_mdd_threshold=monthly_mdd_threshold,
        risk_factors=risk_exec,
    )

    last = dates[-1]
    nav_last = float(res["nav"].iloc[-1])
    # 次日目标用最后交易日收盘的原始信号，不能沿用已顺延的 exec 信号
    fee_last = rule_signal_last(frames[FEE]["close"], calendar, dates,
                                ("ma", FEE_MA_WINDOW))
    gate_last = bool(rule_signal_last(frames[BASE]["close"], calendar, dates,
                                      ("ema", GATE_EMA_FAST, GATE_EMA_SLOW)))
    nxt = next_targets(mid_sel, short_sel, weekly_macd, daily_macd,
                       last, nav_last, fee_last, gate_last,
                       risk_last=risk_last_factors)

    weights_last = res["weights"].iloc[-1].to_dict()
    positions = {}
    for code in ASSETS:
        w = float(weights_last.get(code, 0.0))
        if w > 1e-4:
            positions[code] = {
                "alias": ASSET_ALIAS.get(code, code),
                "name": ASSET_NAMES.get(code, code),
                "weight": w,
            }

    payload: dict[str, Any] = {
        "strategy": name,
        "meta": {
            "name": (f"策略{name}_月线风控"),
            "start": dates[0].date().isoformat(),
            "end": last.date().isoformat(),
            "next_date": next_trading_day(last).date().isoformat(),
            "trading_days": int(len(dates)),
            "initial_capital": float(INITIAL_CAPITAL),
            "final_nav": nav_last,
            "fee_rate": FEE_RATE,
            "lot_size": LOT,
            "rules": {
                "base": {"513100": 0.20, "501225": "0.30×(收盘>MA32)"},
                "mid": STRATEGY4_MID_WEIGHTS,
                "short": STRATEGY4_SHORT_WEIGHT,
                "sweep": "513100 日收盘 > EMA8 且 > EMA13 时补满空闲现金",
                "risk": RISK_RULE,
                "freeze": (f"自然月内回撤 ≤ {monthly_mdd_threshold:.0%} 清仓至下月"
                           if monthly_mdd_threshold is not None else None),
            },
        },
        "metrics": res["stats"],
        "yearly": _yearly(res["nav"]),
        "nav": [
            {"date": idx.date().isoformat(), "nav": float(val)}
            for idx, val in res["nav"].items()
        ],
        "latest": {
            "date": last.date().isoformat(),
            "nav": nav_last,
            "positions": positions,
            "by_category": {
                **{cat: sum(float(weights_last.get(c, 0.0)) for c in codes)
                   for cat, codes in CATEGORY_CODES.items()},
                "CASH": float(weights_last.get("CASH", 0.0)),
            },
            "layers": res["sleeves_last"],
        },
        "next": {
            "date": next_trading_day(last).date().isoformat(),
            "gate_on": gate_last,
            "fee_scale": fee_last,
            "risk_factors": risk_last_factors,
            "risk_details": risk_last_details,
            **nxt,
        },
        "risk_control": {
            "codes": list(RISK_CODES),
            "factor": RISK_FACTOR,
            "rule": RISK_RULE,
            "last": risk_last_details,
            "last_factors": risk_last_factors,
        },
        "freeze": res["freeze"],
    }

    if with_positions:
        payload["positions_daily"] = [
            {
                "date": idx.date().isoformat(),
                **{c: float(row.get(c, 0.0)) for c in ASSETS if float(row.get(c, 0.0)) > 1e-4},
                "CASH": float(row.get("CASH", 0.0)),
            }
            for idx, row in res["weights"].iterrows()
        ]

    if with_trades:
        td = res["trades"]
        payload["trades"] = [
            {
                "date": r["date"].date().isoformat(),
                "sleeve": r["sleeve"], "code": r["asset"],
                "alias": ASSET_ALIAS.get(r["asset"], r["asset"]),
                "side": r["side"], "shares": float(r["shares"]),
                "price": float(r["price"]), "value": float(r["value"]),
                "fee": float(r["fee"]),
            }
            for _, r in td.iterrows()
        ]

    return _clean(payload)


def run_variant(name: str) -> dict:
    """name: s8风 / s8风-4 / s8风-6 / s8风-8（s8 为兼容别名）"""
    key = name.lower().replace("_", "-")
    mapping = {
        "s8": None, "s8-0": None, "s8风": None, "s8风-0": None,
        "s8-4": -0.04, "s8-6": -0.06, "s8-8": -0.08,
        "s8风-4": -0.04, "s8风-6": -0.06, "s8风-8": -0.08,
    }
    if key not in mapping:
        raise ValueError(f"未知变体: {name}（可选 s8风 / s8风-4 / s8风-6 / s8风-8）")
    return run(monthly_mdd_threshold=mapping[key])


def latest_only() -> dict:
    """轻量接口：只要最新持仓与次日目标。"""
    payload = run(with_trades=False, with_positions=False)
    return {
        "strategy": payload["strategy"],
        "meta": payload["meta"],
        "metrics": payload["metrics"],
        "latest": payload["latest"],
        "next": payload["next"],
    }


if __name__ == "__main__":
    data = run()
    m = data["metrics"]
    print(f"{data['strategy']}  {data['meta']['start']} ~ {data['meta']['end']}  "
          f"{data['meta']['trading_days']} 交易日")
    print(f"平均年化 {m['avg_annual_return']*100:.2f}%  CAGR {m['cagr']*100:.2f}%  "
          f"MDD {m['max_drawdown']*100:.2f}%  Sharpe {m['sharpe']:.3f}  "
          f"期末净值 {m['final_nav']:,.0f}")
    nx = data["next"]
    print(f"\n次日 {nx['date']} 目标仓位 {nx['total_position']*100:.2f}%  "
          f"现金 {nx['cash']*100:.2f}%  gate={nx['gate_on']}")
    for group in ("base", "mid", "short", "sweep"):
        for item in nx["layers"][group]:
            if item["weight"] > 1e-6:
                print(f"  [{group}] {item['alias']:<5s} {item['name']:<14s} "
                      f"{item['weight']*100:6.2f}%")

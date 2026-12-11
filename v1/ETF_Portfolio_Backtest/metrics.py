"""绩效指标：收益、风险、回撤、交易与持仓，字段固定。"""

from __future__ import annotations

import numpy as np
import pandas as pd

TRADING_DAYS = 252

# 固定输出字段：所有策略、所有回测共用同一套列，顺序不变
SUMMARY_FIELDS = [
    "start_date",
    "end_date",
    "trading_days",
    "final_nav",
    "cumulative_return",
    "cagr",
    "avg_annual_return",
    "annual_volatility",
    "max_drawdown",
    "max_drawdown_start",
    "max_drawdown_end",
    "max_drawdown_recovery",
    "calmar",
    "sharpe",
    "sortino",
    "longest_underwater_days",
    "end_underwater_days",
    "avg_exposure",
    "avg_cash",
    "avg_holdings",
    "n_trades",
    "n_buy",
    "n_sell",
    "turnover_ratio",
    "total_fees",
    "best_day",
    "worst_day",
    "positive_day_ratio",
    "best_year",
    "worst_year",
    "positive_year_ratio",
]

# 固定展示表：字段和顺序不再变化
REPORT_FIELDS = [
    ("description", "操作方法"),
    ("period", "区间 / 交易日"),
    ("final_nav", "期末净值"),
    ("cumulative_return", "累计收益"),
    ("cagr", "CAGR"),
    ("avg_annual_return", "平均年化"),
    ("annual_volatility", "年化波动"),
    ("max_drawdown", "最大回撤"),
    ("drawdown_range", "回撤区间"),
    ("max_drawdown_recovery", "回撤恢复日"),
    ("calmar", "Calmar"),
    ("sharpe", "Sharpe"),
    ("sortino", "Sortino"),
    ("longest_underwater_days", "最长水下"),
    ("end_underwater_days", "期末仍水下"),
    ("avg_exposure", "平均仓位"),
    ("avg_cash", "平均现金"),
    ("avg_holdings", "平均持仓数"),
    ("trade_count", "交易次数（买/卖）"),
    ("turnover_ratio", "累计换手率"),
    ("day_extremes", "单日最佳/最差"),
    ("positive_day_ratio", "日胜率"),
    ("best_year", "最佳年度"),
    ("worst_year", "最差年度"),
    ("positive_year_ratio", "年度胜率"),
    ("final_weights", "期末权重（纳指/科技/原油/黄金/现金）"),
]


def max_drawdown(nav: pd.Series) -> float:
    drawdown = nav / nav.cummax() - 1.0
    return float(drawdown.min())


def _runs(flags: np.ndarray) -> list[int]:
    runs: list[int] = []
    current = 0
    for flag in flags:
        if flag:
            current += 1
        elif current:
            runs.append(current)
            current = 0
    if current:
        runs.append(current)
    return runs


def longest_underwater(nav: pd.Series) -> int:
    """最长连续低于历史高点的交易日数。"""
    under = (nav < nav.cummax()).to_numpy()
    runs = _runs(under)
    return int(max(runs)) if runs else 0


def current_underwater(nav: pd.Series) -> int:
    under = (nav < nav.cummax()).to_numpy()
    count = 0
    for flag in under[::-1]:
        if not flag:
            break
        count += 1
    return count


def _drawdown_detail(nav: pd.Series) -> dict:
    peak = nav.cummax()
    drawdown = nav / peak - 1.0
    trough_date = drawdown.idxmin()
    peak_value = float(nav.loc[:trough_date].max())
    peak_date = nav.loc[:trough_date].idxmax()

    after = nav.loc[trough_date:]
    recovered = after[after >= peak_value]
    recovery_date = recovered.index[0] if len(recovered) else None

    return {
        "max_drawdown_start": peak_date.date().isoformat(),
        "max_drawdown_end": trough_date.date().isoformat(),
        "max_drawdown_recovery": (
            recovery_date.date().isoformat() if recovery_date is not None else "未恢复"
        ),
    }


def summarize(
    nav: pd.Series,
    returns: pd.Series,
    exposure: pd.Series,
    cash_ratio: pd.Series,
    weights: pd.DataFrame | None = None,
    trades: pd.DataFrame | None = None,
    initial: float = 100000.0,
) -> dict:
    final_nav = float(nav.iloc[-1])
    days = max((nav.index[-1] - nav.index[0]).days, 1)
    years = days / 365.25
    cumulative = final_nav / initial - 1.0
    cagr = (final_nav / initial) ** (1.0 / years) - 1.0

    vol = float(returns.std(ddof=1) * np.sqrt(TRADING_DAYS))
    mean_annual = float(returns.mean() * TRADING_DAYS)
    sharpe = mean_annual / vol if vol > 0 else np.nan
    downside = float(
        np.sqrt(np.mean(np.minimum(returns.to_numpy(), 0.0) ** 2))
        * np.sqrt(TRADING_DAYS)
    )
    sortino = mean_annual / downside if downside > 0 else np.nan
    maxdd = max_drawdown(nav)
    calmar = cagr / abs(maxdd) if maxdd < 0 else np.nan

    year_end = nav.resample("YE").last()
    prev = year_end.shift(1)
    prev.iloc[0] = initial
    yearly = year_end / prev - 1.0
    yearly = yearly.dropna()

    if trades is not None and len(trades):
        n_trades = int(len(trades))
        n_buy = int(trades["side"].str.startswith("BUY").sum())
        n_sell = int(trades["side"].str.startswith("SELL").sum())
        total_fees = float(trades["fee"].sum())
        turnover_ratio = float(trades["value"].abs().sum() / nav.mean())
    else:
        n_trades = n_buy = n_sell = 0
        total_fees = 0.0
        turnover_ratio = 0.0

    if weights is not None and len(weights):
        holdings = weights.drop(columns=["CASH"], errors="ignore")
        avg_holdings = float((holdings > 1e-9).sum(axis=1).mean())
    else:
        avg_holdings = np.nan

    detail = _drawdown_detail(nav)

    return {
        "start_date": nav.index[0].date().isoformat(),
        "end_date": nav.index[-1].date().isoformat(),
        "trading_days": int(len(nav)),
        "final_nav": final_nav,
        "cumulative_return": cumulative,
        "cagr": cagr,
        "avg_annual_return": mean_annual,
        "annual_volatility": vol,
        "max_drawdown": maxdd,
        **detail,
        "calmar": calmar,
        "sharpe": sharpe,
        "sortino": sortino,
        "longest_underwater_days": longest_underwater(nav),
        "end_underwater_days": current_underwater(nav),
        "avg_exposure": float(exposure.mean()),
        "avg_cash": float(cash_ratio.mean()),
        "avg_holdings": avg_holdings,
        "n_trades": n_trades,
        "n_buy": n_buy,
        "n_sell": n_sell,
        "turnover_ratio": turnover_ratio,
        "total_fees": total_fees,
        "best_day": float(returns.max()),
        "worst_day": float(returns.min()),
        "positive_day_ratio": float((returns > 0).mean()),
        "best_year": float(yearly.max()) if len(yearly) else np.nan,
        "worst_year": float(yearly.min()) if len(yearly) else np.nan,
        "positive_year_ratio": float((yearly > 0).mean()) if len(yearly) else np.nan,
    }

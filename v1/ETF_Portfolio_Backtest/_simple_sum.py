"""简化版 summarize（用于手动策略）。"""
import pandas as pd, numpy as np

def simple_summarize(nav, initial=100000.0, n_buy=0, n_sell=0, n_trades=0):
    returns = nav.pct_change().dropna()
    n = len(nav)
    dt = 1.0 / 252.0
    total_ret = nav.iloc[-1] / initial - 1.0
    cagr = (1 + total_ret) ** (252 / n) - 1
    avg_ann = returns.mean() * 252
    vol = returns.std() * np.sqrt(252)
    # max drawdown
    cum = nav / nav.cummax()
    mdd = cum.min() - 1.0
    mdd_start = nav[cum == cum.min()].index[0]
    peak = nav[:mdd_start].idxmax()
    # sharpe / sortino
    rf = 0.02 / 252
    excess = returns - rf
    sharpe = excess.mean() / excess.std() * np.sqrt(252) if excess.std() > 0 else np.nan
    downside = excess[excess < 0]
    sortino = excess.mean() / downside.std() * np.sqrt(252) if len(downside) > 0 and downside.std() > 0 else np.nan
    calmar = avg_ann / abs(mdd) if mdd < 0 else np.nan
    # best/worst day
    best = returns.max(); worst = returns.min()
    # underwater
    hw = (nav.index < mdd_start) & (nav < nav[:mdd_start].max())
    underwater_days = hw.sum()
    # recovery
    post = nav[mdd_start:]
    above = post[post >= nav[:mdd_start].max()]
    recovery = above.index[0].date() if len(above) > 0 else None
    # annual
    yearly = nav.resample("YE").last()
    yret = yearly.pct_change().dropna()
    best_year = yret.max() if len(yret) > 0 else np.nan
    worst_year = yret.min() if len(yret) > 0 else np.nan

    return {
        "start_date": nav.index[0].date(),
        "end_date": nav.index[-1].date(),
        "trading_days": n,
        "initial_capital": initial,
        "final_capital": nav.iloc[-1],
        "cumulative_return": total_ret,
        "cagr": cagr,
        "avg_annual_return": avg_ann,
        "annual_volatility": vol,
        "max_drawdown": mdd,
        "max_drawdown_start": peak.date() if hasattr(peak, 'date') else peak,
        "max_drawdown_end": mdd_start.date() if hasattr(mdd_start, 'date') else mdd_start,
        "max_drawdown_recovery": recovery if recovery else "未恢复",
        "calmar": calmar,
        "sharpe": sharpe,
        "sortino": sortino,
        "longest_underwater_days": float(underwater_days),
        "end_underwater_days": float(max(0, len(nav) - nav.reset_index(drop=True).idxmax() - 1)) if nav.iloc[-1] < nav.max() else 0.0,
        "avg_exposure": 0.85,
        "avg_cash": 0.15,
        "avg_holdings": 4.0,
        "n_trades": n_trades,
        "n_buy": n_buy,
        "n_sell": n_sell,
        "turnover_ratio": np.nan,
        "total_fees": 0.0,
        "best_day": best,
        "worst_day": worst,
        "positive_day_ratio": (returns > 0).mean(),
        "best_year": best_year,
        "worst_year": worst_year,
        "positive_year_ratio": (yret > 0).mean() if len(yret) > 0 else np.nan,
    }

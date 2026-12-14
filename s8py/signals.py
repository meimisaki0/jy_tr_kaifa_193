"""周线/月线 EMA8/13 信号。

规则（与用户确认口径一致）：
- 使用对应周期的最后一个交易日收盘价确认，下一交易日生效；
- 收盘价同时高于 EMA8 和 EMA13 -> 目标仓位（action=1）；
- 收盘价同时低于 EMA8 和 EMA13 -> 清空（action=0）；
- 其余（位于两条 EMA 之间）-> 不动（action=NaN），维持已有仓位；
- EMA 用周线/月线收盘序列计算，不使用尚未收盘的 K 线。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from config import EMA_FAST, EMA_SLOW, MACD_FAST, MACD_SIGNAL, MACD_SLOW


def period_action_state(bars: pd.Series) -> tuple[pd.Series, pd.Series]:
    """返回 (action, state)。action 仅在明确信号日为 0/1，其余为 NaN。"""
    ema_fast = bars.ewm(span=EMA_FAST, adjust=False).mean()
    ema_slow = bars.ewm(span=EMA_SLOW, adjust=False).mean()

    up = (bars > ema_fast) & (bars > ema_slow)
    down = (bars < ema_fast) & (bars < ema_slow)

    action = pd.Series(np.nan, index=bars.index, dtype=float)
    action[up] = 1.0
    action[down] = 0.0
    state = action.ffill()
    return action, state


def period_action_state_macd(bars: pd.Series) -> tuple[pd.Series, pd.Series]:
    """EMA8/13 + MACD(6,13,5) 柱体零轴穿越，返回 0/0.5/1 状态。

    规则：
    - 价格上穿两条 EMA -> 满仓；下穿两条 EMA -> 空仓；
    - 已在两条 EMA 上方：柱体下穿零轴 -> 半仓，上穿零轴 -> 满仓；
    - 已在两条 EMA 下方：柱体上穿零轴 -> 半仓，下穿零轴 -> 空仓；
    - 位于两条 EMA 之间：维持上一状态。
    """
    ema_fast = bars.ewm(span=EMA_FAST, adjust=False).mean()
    ema_slow = bars.ewm(span=EMA_SLOW, adjust=False).mean()
    dif = bars.ewm(span=MACD_FAST, adjust=False).mean() - bars.ewm(
        span=MACD_SLOW, adjust=False
    ).mean()
    dea = dif.ewm(span=MACD_SIGNAL, adjust=False).mean()
    hist = 2.0 * (dif - dea)

    up = (bars > ema_fast) & (bars > ema_slow)
    down = (bars < ema_fast) & (bars < ema_slow)
    trend = np.where(up, 1, np.where(down, -1, 0))

    state = np.zeros(len(bars), dtype=float)
    prev = 0.0
    for i in range(len(bars)):
        current = trend[i]
        crossed_up = i > 0 and hist.iloc[i - 1] <= 0 < hist.iloc[i]
        crossed_down = i > 0 and hist.iloc[i - 1] >= 0 > hist.iloc[i]

        if current == 1:
            if i == 0 or trend[i - 1] != 1:
                prev = 1.0
            elif crossed_up:
                prev = 1.0
            elif crossed_down:
                prev = 0.5
        elif current == -1:
            if i == 0 or trend[i - 1] != -1:
                prev = 0.0
            elif crossed_up:
                prev = 0.5
            elif crossed_down:
                prev = 0.0
        state[i] = prev

    action = pd.Series(np.nan, index=bars.index, dtype=float)
    return action, pd.Series(state, index=bars.index)


def _map_to_daily(
    action: pd.Series, state: pd.Series, calendar: pd.DatetimeIndex
) -> tuple[pd.Series, pd.Series]:
    """把周期信号映射到日频：周期结束后第一个交易日生效。"""
    pos = calendar.searchsorted(action.index, side="right")
    valid = pos < len(calendar)
    exec_dates = calendar[pos[valid]]

    a = pd.Series(action.to_numpy()[valid], index=exec_dates)
    a = a[~a.index.duplicated(keep="last")]
    daily_action = a.reindex(calendar)

    s = pd.Series(state.to_numpy()[valid], index=exec_dates)
    s = s[~s.index.duplicated(keep="last")]
    daily_state = s.reindex(calendar).ffill().fillna(0.0)
    return daily_action, daily_state


def build_signals(
    close_by_asset: dict[str, pd.Series], calendar: pd.DatetimeIndex
) -> dict[tuple[str, str], tuple[pd.Series, pd.Series]]:
    """为每只资产生成周线("W")与月线("M")日频信号。"""
    result: dict[tuple[str, str], tuple[pd.Series, pd.Series]] = {}
    for asset, close in close_by_asset.items():
        close = close.sort_index()
        for freq, rule in (("W", "W-FRI"), ("M", "ME")):
            bars = close.resample(rule).last().dropna()
            action, state = period_action_state(bars)
            result[(asset, freq)] = _map_to_daily(action, state, calendar)
            action_m, state_m = period_action_state_macd(bars)
            result[(asset, f"{freq}_MACD")] = _map_to_daily(
                action_m, state_m, calendar
            )
    return result

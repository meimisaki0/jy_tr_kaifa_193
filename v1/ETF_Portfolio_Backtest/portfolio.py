import pandas as pd
import numpy as np
from pathlib import Path

from config import WEIGHTS, INITIAL_CAPITAL, ASSETS

DATA = Path("data/processed")
RESULTS = Path("results/reports")
RESULTS.mkdir(parents=True, exist_ok=True)

TARGET = pd.Series(WEIGHTS, dtype=float)
TARGET = TARGET / TARGET.sum()

# 读取价格和收益率
prices = pd.read_csv(
    DATA / "adjusted_prices.csv",
    index_col=0,
    parse_dates=True
)

returns = pd.read_csv(
    DATA / "daily_returns.csv",
    index_col=0,
    parse_dates=True
)

prices = prices.sort_index()
returns = returns.sort_index()

# 保证资产顺序一致
prices = prices[TARGET.index]
returns = returns[TARGET.index]

# 首日没有前一日收益，设为 0
returns = returns.fillna(0.0)

assert prices.index.equals(returns.index)
assert not prices.isna().any().any()
assert np.isfinite(returns.to_numpy()).all()


def load_tradable_mask(index):
    """
    根据原始成交量判断当日是否可交易。
    原始文件中没有记录的日期，视为不可交易。
    """
    frames = []

    for name, code in ASSETS.items():
        raw = pd.read_csv(
            Path("data/raw") / f"{code}.csv"
        )

        raw["date"] = pd.to_datetime(raw["date"])
        raw = raw.set_index("date").sort_index()

        volume = pd.to_numeric(
            raw["volume"], errors="coerce"
        )

        mask = (volume > 0).rename(name)
        frames.append(mask)

    result = pd.concat(frames, axis=1, sort=True)
    result = result.reindex(index).fillna(False)

    return result[TARGET.index].astype(bool)


tradable = load_tradable_mask(prices.index)

# 验证 2022-01-13 的停牌标记
suspension_date = pd.Timestamp("2022-01-13")

if suspension_date in tradable.index:
    print(
        "2022-01-13 NASDAQ 可交易:",
        tradable.loc[suspension_date, "NASDAQ"]
    )


def simulate(rebalance_dates=None):
    """
    rebalance_dates:
        None = 永久不再平衡
        日期集合 = 指定日期收盘后恢复目标权重

    当日收益使用前一日持仓权重。
    当日收盘再平衡，从下一交易日开始生效。
    """

    nav = INITIAL_CAPITAL
    weights = TARGET.copy()

    nav_records = []
    weight_records = []
    return_records = []

    for i, date in enumerate(prices.index):

        if i == 0:
            daily_return = 0.0
        else:
            asset_return = returns.iloc[i]

            daily_return = float(
                (weights * asset_return).sum()
            )

            nav *= (1 + daily_return)

            # 根据当日收益计算自然漂移后的权重
            new_values = weights * (1 + asset_return)

            if (1 + daily_return) <= 0:
                raise ValueError("组合净值出现非正数")

            weights = new_values / new_values.sum()

        # 收盘后再平衡，影响下一交易日
        if (
            rebalance_dates is not None
            and date in rebalance_dates
        ):
            if tradable.loc[date].all():
                weights = TARGET.copy()

        nav_records.append(nav)
        weight_records.append(weights.copy())
        return_records.append(daily_return)

    nav_series = pd.Series(
        nav_records, index=prices.index, name="NAV"
    )

    weight_df = pd.DataFrame(
        weight_records, index=prices.index
    )

    return_df = pd.Series(
        return_records,
        index=prices.index,
        name="portfolio_return"
    )

    return nav_series, weight_df, return_df


# A：永久不再平衡
nav_hold, weights_hold, ret_hold = simulate()

# B：每年首次四只 ETF 均可交易的交易日收盘后再平衡
annual_dates = []

for year in sorted(prices.index.year.unique()):
    year_dates = prices.index[
        prices.index.year == year
    ]

    for date in year_dates:
        if tradable.loc[date].all():
            if date != prices.index[0]:
                annual_dates.append(date)
            break

nav_annual, weights_annual, ret_annual = simulate(
    set(annual_dates)
)

# 输出结果
result = pd.DataFrame({
    "buy_and_hold": nav_hold,
    "annual_rebalance": nav_annual,
    "hold_return": ret_hold,
    "annual_return": ret_annual
})

result.to_csv(
    RESULTS / "portfolio_nav.csv",
    encoding="utf-8-sig"
)

weights_hold.to_csv(
    RESULTS / "weights_buy_and_hold.csv",
    encoding="utf-8-sig"
)

weights_annual.to_csv(
    RESULTS / "weights_annual.csv",
    encoding="utf-8-sig"
)

print("\n初始净值:", INITIAL_CAPITAL)

print("\n永久不再平衡:")
print("最终净值:", round(nav_hold.iloc[-1], 2))
print("累计收益率:",
      round(nav_hold.iloc[-1] / INITIAL_CAPITAL - 1, 4))

print("\n年度再平衡:")
print("最终净值:", round(nav_annual.iloc[-1], 2))
print("累计收益率:",
      round(nav_annual.iloc[-1] / INITIAL_CAPITAL - 1, 4))

print("\n年度再平衡日期:")
for date in annual_dates:
    print(date.date())

print("\n最终权重：")
print(weights_hold.iloc[-1].round(4))

print("\n回测完成，结果已保存。")

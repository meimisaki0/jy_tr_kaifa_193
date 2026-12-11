"""第二阶段：统一四只 ETF 的交易日期与收益口径。

口径约定：
- 收盘价一律使用前端复权（qfq）收盘价，份额拆分/分红已由数据源折算；
- 交易日取四只 ETF 的并集，保留全部有效交易日（如 513100 停牌日）；
- 某只 ETF 当日无行情时，用上一有效收盘价估值（ffill），不制造零收益日之外的缺口；
- 模拟起点由四只 ETF 均有有效行情的首个共同交易日决定（2019-08-16）。
"""

from pathlib import Path

import pandas as pd

from config import ASSETS, START_DATE

BASE_DIR = Path(__file__).resolve().parent
RAW = BASE_DIR / "data" / "raw"
OUT = BASE_DIR / "data" / "processed"

OUT.mkdir(parents=True, exist_ok=True)

prices = {}
for name, code in ASSETS.items():
    df = pd.read_csv(RAW / f"{code}.csv")
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").set_index("date")
    # 使用前复权收盘价
    prices[name] = df["close"].rename(name)

# 外连接：保留任一 ETF 有行情的日期（含 513100 停牌而其他 ETF 交易的日期）
price_df = pd.concat(prices.values(), axis=1, join="outer", sort=True)
price_df = price_df.loc[START_DATE:]

# 停牌日按上一有效收盘价估值；上市前的导期无法填充，予以剔除
before_rows = len(price_df)
price_df = price_df.ffill()
incomplete = price_df.isna().any(axis=1)
dropped_days = price_df.index[incomplete]
price_df = price_df.loc[~incomplete]

# 检查是否还存在缺失
assert not price_df.isna().any().any()

# 计算每日收益率
returns = price_df.pct_change(fill_method=None)

# 保存数据
price_df.to_csv(OUT / "adjusted_prices.csv", encoding="utf-8-sig")
returns.to_csv(OUT / "daily_returns.csv", encoding="utf-8-sig")

print("价格数据维度:", price_df.shape)
print("收益数据维度:", returns.shape)
print("剩余缺失值:", price_df.isna().sum().sum())
print(f"剔除的上市前导期交易日: {before_rows - len(price_df)} 个, "
      f"{dropped_days[0].date()} ~ {dropped_days[-1].date()}")
print(f"实际回测区间: {price_df.index[0].date()} ~ {price_df.index[-1].date()}")
print(f"收益首个交易日缺失(基期): {returns.isna().sum().sum()} 个")

print("\n各资产累计收益率:")
print(((1 + returns).prod() - 1).map(lambda x: f"{x:.2%}"))

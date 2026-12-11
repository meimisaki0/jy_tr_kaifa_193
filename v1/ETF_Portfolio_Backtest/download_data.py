"""下载行情到 data/raw/{code}.csv。

用法：
    python download_data.py            下载原基准四只 ETF（东方财富）
    python download_data.py strategy   下载三套策略四只基金（腾讯，含 LOF）
    python download_data.py strategy4  补齐策略4选股池行情（腾讯，已有文件跳过）
"""

import sys
import time
from pathlib import Path

import akshare as ak
import pandas as pd

from config import (
    ASSETS,
    END_DATE,
    START_DATE,
    STRATEGY4_EXTRA_CODES,
    STRATEGY4_POOLS,
    STRATEGY_ASSETS,
)

BASE_DIR = Path(__file__).resolve().parent
RAW_DIR = BASE_DIR / "data" / "raw"

COLUMN_MAP = {
    "日期": "date",
    "开盘": "open",
    "收盘": "close",
    "最高": "high",
    "最低": "low",
    "成交量": "volume",
    "成交额": "amount",
}
KEEP = ["date", "open", "close", "high", "low", "volume", "amount"]


def download_one(code: str) -> pd.DataFrame:
    """下载单只 ETF 前复权日线，返回规整后的 DataFrame。"""
    df = ak.fund_etf_hist_em(
        symbol=code,
        period="daily",
        start_date=START_DATE,
        end_date=END_DATE,
        adjust="qfq",
    )
    if df is None or df.empty:
        raise RuntimeError(f"{code} 接口返回空数据")

    missing = [c for c in COLUMN_MAP if c not in df.columns]
    if missing:
        raise RuntimeError(f"{code} 缺少预期列 {missing}，实际列: {list(df.columns)}")

    df = df.rename(columns=COLUMN_MAP)[KEEP].copy()
    df["date"] = pd.to_datetime(df["date"])
    df = (
        df.sort_values("date")
        .drop_duplicates(subset="date", keep="last")
        .reset_index(drop=True)
    )
    return df


def tx_symbol(code: str) -> str:
    return ("sh" if code.startswith(("5", "6")) else "sz") + code


def download_index_one(code: str) -> pd.DataFrame:
    """下载中证指数官网全历史日线；早期无开高低时用当日收盘价填充。"""
    import requests

    url = (
        "https://www.csindex.com.cn/csindex-home/perf/index-perf"
        f"?indexCode={code}&startDate=20141231&endDate={END_DATE}"
    )
    session = requests.Session()
    session.trust_env = False
    resp = session.get(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.csindex.com.cn/"},
        timeout=60,
    )
    resp.raise_for_status()
    data = resp.json().get("data") or []
    if not data:
        raise RuntimeError(f"{code} 中证指数官网返回空数据")

    df = pd.DataFrame(data)
    df["date"] = pd.to_datetime(
        df["tradeDate"].astype(str).str.replace("-", ""),
        format="%Y%m%d",
        errors="coerce",
    )
    df = df.dropna(subset=["date"]).copy()

    for col in ["open", "high", "low", "close"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["close"] = df["close"].ffill()
    for col in ["open", "high", "low"]:
        # 官网 2024-03-08 前只有收盘价，缺失时退化为当日收盘
        df[col] = df[col].where(df[col] > 0, df["close"])
    df["volume"] = pd.to_numeric(df["tradingVol"], errors="coerce").fillna(0)
    df["amount"] = pd.to_numeric(df["tradingValue"], errors="coerce").fillna(0)

    return (
        df[KEEP]
        .sort_values("date")
        .drop_duplicates(subset="date", keep="last")
        .reset_index(drop=True)
    )


def download_strategy_one(code: str) -> pd.DataFrame:
    """腾讯接口下载 LOF/ETF 前复权日线（东方财富限流时的替代源）。"""
    df = ak.stock_zh_a_hist_tx(
        symbol=tx_symbol(code),
        start_date="20100101",
        end_date=END_DATE,
        adjust="qfq",
    )
    if df is None or df.empty:
        raise RuntimeError(f"{code} 接口返回空数据")

    missing = [c for c in KEEP if c not in df.columns]
    if missing:
        raise RuntimeError(f"{code} 缺少预期列 {missing}，实际列: {list(df.columns)}")

    df = df[KEEP].copy()
    df["date"] = pd.to_datetime(df["date"])
    df = (
        df.sort_values("date")
        .drop_duplicates(subset="date", keep="last")
        .reset_index(drop=True)
    )
    return df


def main_strategy() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    failures = []

    for name, code in STRATEGY_ASSETS.items():
        try:
            df = download_strategy_one(code)
            path = RAW_DIR / f"{code}.csv"
            df.to_csv(path, index=False, encoding="utf-8-sig")
            first, last = df["date"].iloc[0].date(), df["date"].iloc[-1].date()
            print(f"[OK] {name} {code}: {len(df)} 条, {first} ~ {last} -> {path}")
        except Exception as exc:
            failures.append((name, code, repr(exc)))
            print(f"[FAIL] {name} {code}: {exc!r}")
        time.sleep(1.0)

    if failures:
        print("\n下载失败明细:")
        for name, code, err in failures:
            print(f"  {name} {code}: {err}")
        sys.exit(1)


def main() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    failures = []

    for name, code in ASSETS.items():
        try:
            df = download_one(code)
            path = RAW_DIR / f"{code}.csv"
            df.to_csv(path, index=False, encoding="utf-8-sig")
            first, last = df["date"].iloc[0].date(), df["date"].iloc[-1].date()
            print(f"[OK] {name} {code}: {len(df)} 条, {first} ~ {last} -> {path}")
        except Exception as exc:  # 单只失败不阻断其余标的，最后统一报告
            failures.append((name, code, repr(exc)))
            print(f"[FAIL] {name} {code}: {exc!r}")

    if failures:
        print("\n下载失败明细:")
        for name, code, err in failures:
            print(f"  {name} {code}: {err}")
        sys.exit(1)


def main_strategy4() -> None:
    """补齐策略4选股池；已有原始文件不覆盖，避免改变既有回测口径。"""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    codes = [code for pool in STRATEGY4_POOLS.values() for code in pool]
    codes += [code for code in STRATEGY4_EXTRA_CODES if code not in codes]
    failures = []

    for code in codes:
        path = RAW_DIR / f"{code}.csv"
        if path.exists():
            print(f"[SKIP] {code}: 已存在 {path}")
            continue
        try:
            if code.startswith("93"):
                df = download_index_one(code)
            else:
                df = download_strategy_one(code)
            df.to_csv(path, index=False, encoding="utf-8-sig")
            first, last = df["date"].iloc[0].date(), df["date"].iloc[-1].date()
            print(f"[OK] {code}: {len(df)} 条, {first} ~ {last} -> {path}")
        except Exception as exc:
            failures.append((code, repr(exc)))
            print(f"[FAIL] {code}: {exc!r}")
        time.sleep(1.0)

    if failures:
        print("\n下载失败明细:")
        for code, err in failures:
            print(f"  {code}: {err}")
        sys.exit(1)


if __name__ == "__main__":
    command = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    if command == "strategy":
        main_strategy()
    elif command == "strategy4":
        main_strategy4()
    else:
        main()

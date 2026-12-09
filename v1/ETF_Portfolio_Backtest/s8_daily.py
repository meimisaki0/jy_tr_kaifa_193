"""每日更新 S8 回测数据并导出次日目标仓位。

流程：
    1. 确定目标交易日（今日 15:05 后取今日，否则取上一个工作日）
    2. 检查 data/raw 里 S8 全部标的是否已有目标交易日行情；
       缺失的用腾讯接口补齐（只追加新增行，不改历史）
    3. 只要有一个标的拿不到目标日收盘价 -> 报错退出（不生成数据）
    4. 以目标日为期末重跑 s8_export，输出 web/s8.json（次日 = 目标日的下一个工作日）

用法：
    python s8_daily.py                      # 更新到今天并导出
    python s8_daily.py --date 20261208      # 指定期末日
    python s8_daily.py --also-copy ..\\..\\s8.json   # 同时复制到网站根目录
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
RAW = BASE_DIR / "data" / "raw"
SITE_JSON = BASE_DIR / "web" / "s8.json"
KEEP = ["date", "open", "close", "high", "low", "volume", "amount"]


def s8_codes() -> list[str]:
    from config import STRATEGY4_BASE_CODE, STRATEGY4_EXTRA_CODES, STRATEGY4_POOLS

    return list(dict.fromkeys(
        [c for pool in STRATEGY4_POOLS.values() for c in pool]
        + [STRATEGY4_BASE_CODE]
        + list(STRATEGY4_EXTRA_CODES)
    ))


def prev_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def next_weekday(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def target_trade_date(now: datetime | None = None) -> date:
    now = now or datetime.now()
    today = now.date()
    if today.weekday() >= 5:
        return prev_weekday(today)
    if now.hour < 15 or (now.hour == 15 and now.minute < 5):
        return prev_weekday(today)
    return today


def fetch_tx(code: str, start: date, end: date) -> pd.DataFrame:
    import akshare as ak

    symbol = ("sh" if code.startswith(("5", "6")) else "sz") + code
    df = ak.stock_zh_a_hist_tx(
        symbol=symbol,
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
        adjust="qfq",
    )
    if df is None or df.empty:
        raise RuntimeError("腾讯接口返回空数据")
    df = df.rename(columns={"amount": "amount"})
    missing = [c for c in KEEP if c not in df.columns]
    if missing:
        raise RuntimeError(f"缺少列 {missing}，实际列 {list(df.columns)}")
    df = df[KEEP].copy()
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").drop_duplicates("date", keep="last")


def update_one(code: str, target: date) -> date:
    path = RAW / f"{code}.csv"
    if not path.exists():
        raise RuntimeError(f"缺少原始行情文件 {path}")
    old = pd.read_csv(path, parse_dates=["date"])
    old = old[old["date"] <= pd.Timestamp(target)]
    # 上市前/节假日占位行为 NaN，不能用它们判断“最新交易日”，否则会误判数据已齐而不再补抓
    valid = old.dropna(subset=["open", "close"])
    if valid.empty:
        raise RuntimeError(f"{code} 在 {target} 之前没有任何有效行情")
    last = valid["date"].max().date()

    if last < target:
        start = last + timedelta(days=1)
        # 往前多取几天，便于校验复权衔接
        probe_start = last - timedelta(days=5)
        new = fetch_tx(code, probe_start, target)
        overlap = old.set_index("date").join(
            new.set_index("date")[["close"]], rsuffix="_tx", how="inner"
        )
        if not overlap.empty:
            diff = (overlap["close"] - overlap["close_tx"]).abs().max()
            if diff > 0.005:
                raise RuntimeError(
                    f"腾讯行情与本地历史不连续（最大收盘差 {diff:.4f}），请人工核对 {code}"
                )
        add = new[new["date"] > pd.Timestamp(last)]
        if add.empty:
            raise RuntimeError(f"接口未返回 {last} 之后的行情")
        merged = pd.concat([old, add], ignore_index=True)
        merged = merged.drop_duplicates("date", keep="last").sort_values("date")
        merged.to_csv(path, index=False, encoding="utf-8-sig")
        time.sleep(0.4)

    cur = pd.read_csv(path, parse_dates=["date"])
    have = cur[cur["date"] == pd.Timestamp(target)]
    if have.empty or have[["open", "close"]].isna().any().any():
        raise RuntimeError(f"{code} 缺少 {target} 的开盘/收盘价")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="S8 每日数据更新 + 导出次日目标")
    parser.add_argument("--date", help="期末交易日 YYYYMMDD，默认按当前时间推断")
    parser.add_argument("--also-copy", help="导出后同时复制到的路径（例如网站根目录 s8.json）")
    args = parser.parse_args()

    target = (
        datetime.strptime(args.date, "%Y%m%d").date() if args.date else target_trade_date()
    )
    os.environ["S8_END_DATE"] = target.strftime("%Y%m%d")
    print(f"[1/3] 期末交易日 = {target}")

    failures = []
    for code in s8_codes():
        try:
            update_one(code, target)
            print(f"  [OK] {code} {target} 行情就绪")
        except Exception as exc:
            failures.append((code, str(exc)))
            print(f"  [FAIL] {code}: {exc}")

    if failures:
        print("\n[ERROR] 以下标的拿不到期末日行情，终止，不生成次日仓位：")
        for code, err in failures:
            print(f"  - {code}: {err}")
        sys.exit(2)

    print("[2/3] 数据齐全，重跑回测并导出")
    from s8_engine import run  # noqa: PLC0415

    data = run(monthly_mdd_threshold=None, with_trades=False, with_positions=True)
    data["generated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")

    expect_next = next_weekday(target)
    got_next = date.fromisoformat(data["next"]["date"])
    if got_next != expect_next:
        raise SystemExit(
            f"[ERROR] 次日日期异常：得到 {got_next}，应为 {expect_next}"
        )

    import json

    SITE_JSON.parent.mkdir(parents=True, exist_ok=True)
    with SITE_JSON.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))

    if args.also_copy:
        dest = Path(args.also_copy).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SITE_JSON, dest)
        print(f"  已复制 -> {dest}")

    print("[3/3] 完成")
    print(f"  期末 {data['meta']['end']} -> 次日 {data['next']['date']}")
    print(f"  次日总仓位 {data['next']['total_position']*100:.2f}%  "
          f"现金 {data['next']['cash']*100:.2f}%")
    print(f"  输出 {SITE_JSON} ({SITE_JSON.stat().st_size/1024:.1f} KB)")


if __name__ == "__main__":
    main()

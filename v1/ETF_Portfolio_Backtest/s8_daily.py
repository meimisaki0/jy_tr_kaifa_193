"""每日更新当前策略的回测数据并导出次日目标仓位。

策略是单个可替换 Python 文件，默认加载同目录 s8_engine.py；也可通过
S8_STRATEGY_FILE 指定其他文件。策略须声明 CODES 并实现 run()，期末日通过
S8_END_DATE 传入。只替换策略文件即可，无需修改日报、Node 服务或前端。

流程：
    1. 确定目标交易日（今日 15:05 后取今日，否则取上一个工作日）
    2. 按策略 CODES 检查并补齐行情，任一标的缺失即报错且不发布新数据
    3. 调用策略 run()，校验最小输出契约后写 web/s8.json

用法：
    python s8_daily.py                      # 默认 S8，更新到今天并导出
    python s8_daily.py --date 20261208      # 指定期末日
    python s8_daily.py --also-copy ..\\..\\s8.json   # 同时复制到网站根目录
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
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
MANUAL_PATH = BASE_DIR / "data" / "manual_quotes.json"
KEEP = ["date", "open", "close", "high", "low", "volume", "amount"]


def load_strategy():
    """加载单个回测文件；默认插槽为 s8_engine.py，也可用 S8_STRATEGY_FILE 指定路径。"""
    configured = os.environ.get("S8_STRATEGY_FILE", "s8_engine.py")
    path = Path(configured)
    if not path.is_absolute():
        path = BASE_DIR / path
    path = path.resolve()
    if not path.is_file():
        raise RuntimeError(f"策略文件不存在：{path}")

    spec = importlib.util.spec_from_file_location("_active_backtest_strategy", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载策略文件：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise

    codes = getattr(module, "CODES", None)
    if not isinstance(codes, (list, tuple)) or not codes:
        raise RuntimeError("策略文件必须声明非空 CODES = ['6位标的代码', ...]")
    codes = list(dict.fromkeys(str(code) for code in codes))
    if any(len(code) != 6 or not code.isdigit() for code in codes):
        raise RuntimeError(f"策略 CODES 含非法标的代码：{codes}")
    if not callable(getattr(module, "run", None)):
        raise RuntimeError("策略文件必须实现 run() -> dict")
    return module, codes


def validate_payload(data, target: date, strategy) -> date:
    """校验跨策略最小输出契约，异常时拒绝发布，保留上一份可用数据。"""
    if not isinstance(data, dict):
        raise RuntimeError("策略 run() 必须返回 dict")
    try:
        end = date.fromisoformat(data["meta"]["end"])
        next_value = data["next"]
        got_next = date.fromisoformat(next_value["date"])
        targets = next_value["targets"]
        total = float(next_value["total_position"])
        cash = float(next_value["cash"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"策略输出缺少有效字段：{exc}") from exc
    if end != target:
        raise RuntimeError(f"期末日期异常：得到 {end}，应为 {target}")

    next_day = getattr(strategy, "next_trading_day", None)
    if callable(next_day):
        expected_next = next_day(pd.Timestamp(target)).date()
    else:
        expected_next = next_weekday(target)
    if got_next != expected_next:
        raise RuntimeError(f"次日日期异常：得到 {got_next}，应为 {expected_next}")

    if not isinstance(targets, dict) or not targets:
        raise RuntimeError("next.targets 必须是非空 {标的代码: 仓位} 字典")
    for code, value in targets.items():
        weight = float(value)
        if not math.isfinite(weight) or weight < 0 or weight > 1:
            raise RuntimeError(f"标的 {code} 仓位非法：{value}")
    target_sum = sum(float(value) for value in targets.values())
    if not math.isfinite(total) or abs(total - target_sum) > 1e-6:
        raise RuntimeError(f"次日总仓位与标的明细不一致：{total} != {target_sum}")
    if total > 1 + 1e-6 or not math.isfinite(cash) or abs(cash - (1 - total)) > 1e-6:
        raise RuntimeError(f"总仓位/现金非法：total={total}, cash={cash}")
    return expected_next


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


def _normalize(df: pd.DataFrame, mapping: dict) -> pd.DataFrame:
    df = df.rename(columns=mapping)
    missing = [c for c in KEEP if c not in df.columns]
    if missing:
        raise RuntimeError(f"缺少列 {missing}，实际列 {list(df.columns)}")
    df = df[KEEP].copy()
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").drop_duplicates("date", keep="last")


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
    return _normalize(df, {})


def fetch_em(code: str, start: date, end: date) -> pd.DataFrame:
    import akshare as ak

    # LOF（160/161/501 等）与 ETF 是两套不同接口，混用会拿不到数据
    is_lof = code.startswith(("16", "50"))
    fn = ak.fund_lof_hist_em if is_lof else ak.fund_etf_hist_em
    df = fn(
        symbol=code, period="daily",
        start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"),
        adjust="qfq",
    )
    if df is None or df.empty:
        raise RuntimeError("东方财富接口返回空数据")
    return _normalize(df, {
        "日期": "date", "开盘": "open", "收盘": "close",
        "最高": "high", "最低": "low", "成交量": "volume", "成交额": "amount",
    })


def fetch_sina(code: str, start: date, end: date) -> pd.DataFrame:
    import akshare as ak

    # stock_zh_a_hist_sina 在当前 akshare 版本对所有代码都会抛 Length mismatch，
    # 改用 fund_etf_hist_sina（返回全量历史，ETF 与 LOF 均可），本地再按区间截取
    symbol = ("sh" if code.startswith(("5", "6")) else "sz") + code
    df = ak.fund_etf_hist_sina(symbol=symbol)
    if df is None or df.empty:
        raise RuntimeError("新浪接口返回空数据")
    df = _normalize(df, {})
    df = df[(df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))]
    if df.empty:
        raise RuntimeError("新浪接口未返回该区间数据")
    return df


def fetch_manual(code: str, start: date, end: date) -> pd.DataFrame:
    """最终兜底：所有在线源都失败/数据不可靠时，使用人工填写的行情。

    文件 data/manual_quotes.json，格式：
        {"160723": {"date": "2026-12-11", "open": 2.20, "close": 2.21},
         "513100": [{"date": "2026-12-11", "open": 2.10, "close": 2.12, "high": 2.13, "low": 2.09}]}
    date/open/close 必填；high/low/volume/amount 可省略（high/low 缺省用 open/close 的较大/较小值）。
    手动数据同样要通过与本地历史的重叠校验，填错会被拒绝而不是静默写错仓位。
    """
    if not MANUAL_PATH.exists():
        raise RuntimeError("未提供手动行情文件 data/manual_quotes.json")
    payload = json.loads(MANUAL_PATH.read_text(encoding="utf-8-sig"))
    rows = payload.get(code)
    if not rows:
        raise RuntimeError("manual_quotes.json 中未填写该标的")
    if isinstance(rows, dict):
        rows = [rows]
    df = pd.DataFrame(rows)
    for col in ("date", "open", "close"):
        if col not in df.columns:
            raise RuntimeError("手动行情必须包含 date/open/close")
    for col in ("open", "close", "high", "low", "volume", "amount"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if df[["open", "close"]].isna().any().any() or (df[["open", "close"]] <= 0).any().any():
        raise RuntimeError("手动行情 open/close 必须是大于 0 的数字")
    df["high"] = df["high"].fillna(df[["open", "close"]].max(axis=1)) if "high" in df else df[["open", "close"]].max(axis=1)
    df["low"] = df["low"].fillna(df[["open", "close"]].min(axis=1)) if "low" in df else df[["open", "close"]].min(axis=1)
    for col in ("volume", "amount"):
        if col not in df.columns:
            df[col] = 0.0
        else:
            df[col] = df[col].fillna(0.0)
    df = _normalize(df, {})
    df = df[(df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))]
    if df.empty:
        raise RuntimeError("手动行情的日期不在本次补抓区间内")
    return df


def _retry(fn, tries: int = 2, delay: float = 1.0):
    """同一行情源内部重试，规避偶发超时/连接重置。"""
    last = None
    for attempt in range(tries):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt + 1 < tries:
                time.sleep(delay)
    raise last


def _attempt(fn, code: str, start: date, end: date) -> pd.DataFrame:
    return _retry(lambda: fn(code, start, end))


#: 行情源优先级：腾讯 -> 新浪 -> 东方财富 -> 手动补数；每个源独立记录成功/失败
#: 东财对同一 IP 的限流最重，放在在线源最后，避免前两个源可用时白白触发限流
#: manual 是最终兜底：全部源失败、或所有源数据与本地历史对不上（不可靠）时，允许人工填写
SOURCES = (("tencent", fetch_tx), ("sina", fetch_sina), ("eastmoney", fetch_em), ("manual", fetch_manual))
SOURCE_LOG: list[dict] = []


def bootstrap_full_history(code: str, target: date) -> None:
    """data/raw/{code}.csv 缺失时（首次部署 / 容器 tmp 被清空），从最早可用日拉全量历史。

    只在文件缺失时触发；正常增量更新不走这里，避免每次刷新都全量下载。
    拉取失败不掩盖：抛异常由调用方按"拿不到期末行情"处理，保留上一份可用数据。
    """
    start = date(2010, 1, 1)
    errors = []
    for name, fn in SOURCES:
        try:
            df = _attempt(fn, code, start, target)
            RAW.mkdir(parents=True, exist_ok=True)
            df.to_csv(RAW / f"{code}.csv", index=False, encoding="utf-8-sig")
            print(f"    [{code}] 首次引导全量历史 "
                  f"{df['date'].min().date()}~{target} 使用 {name} ({len(df)} 行)")
            return
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)[:180]
            errors.append(f"{name}={msg}")
    raise RuntimeError(f"{code} 原始行情缺失且全部源无法引导：" + "；".join(errors))


def update_one(code: str, target: date) -> date:
    path = RAW / f"{code}.csv"
    if not path.exists():
        bootstrap_full_history(code, target)
    old = pd.read_csv(path, parse_dates=["date"])
    old = old[old["date"] <= pd.Timestamp(target)]
    # 上市前/节假日占位行为 NaN，不能用它们判断“最新交易日”，否则会误判数据已齐而不再补抓
    valid = old.dropna(subset=["open", "close"])
    if valid.empty:
        raise RuntimeError(f"{code} 在 {target} 之前没有任何有效行情")
    last = valid["date"].max().date()

    if last < target:
        # 往前多取几天，便于校验复权衔接
        probe_start = last - timedelta(days=5)
        errors = []
        for name, fn in SOURCES:
            try:
                new = _attempt(fn, code, probe_start, target)
                # 用 merge 而不是 join：join 的 suffixes 参数只有 pandas 3.x 支持，
                # 容器内是 pandas 2.2，会抛 "unexpected keyword argument 'suffixes'"
                overlap = valid.set_index("date")[["close"]].merge(
                    new.set_index("date")[["close"]],
                    left_index=True, right_index=True,
                    suffixes=("", "_new"), how="inner",
                )
                if not overlap.empty:
                    diff = (overlap["close"] - overlap["close_new"]).abs().max()
                    if diff > 0.005:
                        raise RuntimeError(f"与本地历史不连续（最大收盘差 {diff:.4f}）")
                add = new[new["date"] > pd.Timestamp(last)]
                if add.empty:
                    raise RuntimeError(f"未返回 {last} 之后的行情")
                merged = pd.concat([old, add], ignore_index=True)
                merged = merged.drop_duplicates("date", keep="last").sort_values("date")
                merged.to_csv(path, index=False, encoding="utf-8-sig")
                SOURCE_LOG.append({"code": code, "source": name, "ok": True, "error": None})
                print(f"    [{code}] 补抓 {last}~{target} 使用 {name}")
                break
            except Exception as exc:
                msg = str(exc)[:180]
                SOURCE_LOG.append({"code": code, "source": name, "ok": False, "error": msg})
                errors.append(f"{name}={msg}")
        else:
            raise RuntimeError("全部行情源都无法补齐数据：" + "；".join(errors))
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
    try:
        strategy, codes = load_strategy()
    except Exception as exc:
        raise SystemExit(f"[ERROR] 策略加载失败：{exc}") from exc
    print(f"[1/3] 期末交易日 = {target}；策略文件 = {strategy.__file__}")

    failures = []
    for code in codes:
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
        print("\n[行情源明细] 每个源的失败原因（用于定位是限流、断连还是数据未发布）：")
        for log in SOURCE_LOG:
            if not log["ok"]:
                print(f"  - {log['code']} {log['source']}: {log['error']}")
        print("\n[手动补数] 如确认为源故障，可在 data/manual_quotes.json 填写，例如：")
        print('  {"160723": {"date": "%s", "open": 2.20, "close": 2.21}}' % target)
        print("  支持同标的数组多行；high/low/volume/amount 可省略。填好后重新运行本脚本。")
        sys.exit(2)

    print("[2/3] 数据齐全，重跑回测并导出")
    data = strategy.run()
    validate_payload(data, target, strategy)
    data["generated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")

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

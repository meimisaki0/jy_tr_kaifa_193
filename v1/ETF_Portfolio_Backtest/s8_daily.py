"""每日更新当前策略的回测数据并导出次日目标仓位。

策略是单个可替换 Python 文件，固定从同目录 on_run_py/ 加载：
该目录必须且只能有一个文件，且必须是 .py 文件（当前为 s8_engine.py = S8风）。
策略须声明 CODES 并实现 run()，期末日通过 S8_END_DATE 传入。
替换 on_run_py/ 里的唯一 .py 文件即可换策略，无需修改日报、Node 服务或前端。

流程：
    1. 确定目标交易日（今日 15:05 后取今日，否则取上一个工作日）
    2. 按策略 CODES 检查并补齐行情，多源可用时交叉校验收盘价；
       在线源 ≥3 正常，2 源执行并提示，1 源需 --allow-single-source 人工放行，0 源报错
       （在线源：腾讯 / 万得 Wind / 新浪 / 东方财富，共 4 个）
    3. 调用策略 run()，校验最小输出契约后写 web/s8.json

用法：
    python s8_daily.py                      # 加载 on_run_py/ 唯一策略，更新到今天并导出
    python s8_daily.py --date 20261208      # 指定期末日
    python s8_daily.py --also-copy ..\\..\\s8.json   # 同时复制到网站根目录
    python s8_daily.py --allow-single-source        # 只有 1 个源时人工放行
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

# 策略目录 on_run_py/ 只允许存在唯一的 .py 文件；禁止生成 __pycache__，否则会破坏该约束
sys.dont_write_bytecode = True

BASE_DIR = Path(__file__).resolve().parent
STRATEGY_DIR = BASE_DIR / "on_run_py"
RAW = BASE_DIR / "data" / "raw"
SITE_JSON = BASE_DIR / "web" / "s8.json"
MANUAL_PATH = BASE_DIR / "data" / "manual_quotes.json"
KEEP = ["date", "open", "close", "high", "low", "volume", "amount"]


def _find_strategy_file() -> Path:
    """策略目录 on_run_py/ 必须存在，且只能有一个文件，只能是 .py 文件。"""
    if not STRATEGY_DIR.is_dir():
        raise RuntimeError(f"策略目录不存在：{STRATEGY_DIR}（请在该目录放置唯一的 .py 策略文件）")
    entries = sorted(STRATEGY_DIR.iterdir(), key=lambda p: p.name)
    if len(entries) != 1:
        names = "、".join(p.name for p in entries) if entries else "空目录"
        raise RuntimeError(
            f"策略目录 {STRATEGY_DIR} 必须且只能有 1 个文件，当前 {len(entries)} 个（{names}）"
        )
    path = entries[0]
    if not path.is_file() or path.suffix.lower() != ".py":
        raise RuntimeError(f"策略目录 {STRATEGY_DIR} 只能放 .py 文件，当前为：{path.name}")
    return path


def load_strategy():
    """加载 on_run_py/ 下唯一的 .py 策略文件。"""
    path = _find_strategy_file()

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


def fetch_wind(code: str, start: date, end: date) -> pd.DataFrame:
    """万得 Wind AIFin（第 4 个在线源）：HTTP 直连 MCP 端点取场内基金/ETF 日 K。

    无需本地 Wind 终端，容器内纯 Python urllib 即可调用；鉴权用环境变量
    WIND_API_KEY（Bearer）。返回前复权日 K，与腾讯/新浪/东财同口径，可参与交叉
    校验。取不到数据或鉴权失败时抛 RuntimeError，由调用方按“源失败”降级，不影响
    其它源；因此 WIND_API_KEY 缺失/过期时整套流程仍照常运行。
    """
    import urllib.error
    import urllib.request

    token = os.environ.get("WIND_API_KEY", "").strip()
    if not token:
        raise RuntimeError("未配置 WIND_API_KEY")
    windcode = code + (".SH" if code.startswith(("5", "6")) else ".SZ")
    endpoint = "https://mcp.wind.com.cn/vserver_fund_data/mcp/"
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    params = {
        "name": "get_fund_kline",
        "arguments": {
            "windcode": windcode,
            "begin_date": start.strftime("%Y%m%d"),
            "end_date": end.strftime("%Y%m%d"),
            "period": "10",   # 日 K；与其它源日线对齐
            "aftime": "0",    # 前复权，与 tencent/sina/em 的 qfq 对齐
        },
        "_meta": {"clientVersion": "s8_daily"},
    }
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    ).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"Wind HTTP {exc.code}: {detail}") from exc
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Wind 请求失败: {exc}") from exc

    # 响应可能是 SSE（取最后一行 data:）或纯 JSON
    if text.lstrip().startswith("{"):
        payload = json.loads(text)
    else:
        last = None
        for line in text.splitlines():
            if line.startswith("data: "):
                last = line[6:]
        if not last:
            raise RuntimeError("Wind 响应格式无法识别")
        payload = json.loads(last)

    if not isinstance(payload, dict):
        raise RuntimeError("Wind 响应非对象")
    if payload.get("error"):
        raise RuntimeError(f"Wind 调用错误: {payload['error']}")
    result = payload.get("result") or {}
    if result.get("isError"):
        raise RuntimeError(f"Wind 工具错误: {json.dumps(result, ensure_ascii=False)[:200]}")
    content = result.get("content") or []
    inner_text = content[0].get("text") if content and isinstance(content[0], dict) else None
    if not inner_text:
        raise RuntimeError("Wind 返回空内容")
    try:
        inner = json.loads(inner_text)
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f"Wind 内容解析失败: {exc}") from exc
    if not isinstance(inner, dict) or inner.get("error"):
        err = inner.get("error") if isinstance(inner, dict) else inner
        raise RuntimeError(f"Wind 业务错误: {err}")
    data = inner.get("data") or {}
    columns = [c.get("name") for c in data.get("columns", []) if isinstance(c, dict)]
    rows = data.get("rows") or []
    if not columns or not rows:
        raise RuntimeError("Wind 接口返回空数据")
    df = pd.DataFrame(rows, columns=columns)
    # Wind 日期带时区（2026-12-15T00:00:00.000+08:00），截成 YYYY-MM-DD 保持与
    # 本地历史（无时区）一致，否则 merge/比较会因 tz 不匹配而失效
    if "TIME" in df.columns:
        df["TIME"] = df["TIME"].astype(str).str[:10]
    # Wind 数值列都是字符串，先转数字再交给 _normalize
    for col in ("OPEN", "MATCH", "HIGH", "LOW", "TURNOVER", "VOLUME"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df = _normalize(df, {
        "TIME": "date", "OPEN": "open", "MATCH": "close",
        "HIGH": "high", "LOW": "low", "TURNOVER": "amount", "VOLUME": "volume",
    })
    if df.empty:
        raise RuntimeError("Wind 未返回该区间数据")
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


#: 行情源优先级：腾讯 -> 万得(Wind) -> 新浪 -> 东方财富；每个源独立记录成功/失败
#: Wind 是权威交易所行情且稳定，放在第二位做交叉校验；东财对同一 IP 的限流最重，
#: 放在在线源最后，避免前面的源可用时白白触发限流
ONLINE_SOURCES = (("tencent", fetch_tx), ("wind", fetch_wind),
                  ("sina", fetch_sina), ("eastmoney", fetch_em))
#: manual 是最终兜底：全部在线源失败、或所有源数据与本地历史对不上（不可靠）时，允许人工填写
SOURCES = ONLINE_SOURCES + (("manual", fetch_manual),)
SOURCE_LOG: list[dict] = []
#: 多源交叉校验：同一标的同一交易日收盘价的相对偏差上限
CROSS_CHECK_TOL = 0.003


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


def _fetch_candidate(name, fn, code: str, start: date, end: date,
                     valid: pd.DataFrame, last: date) -> dict:
    """抓取单个源的增量行情，并做与本地历史的衔接校验。"""
    new = _attempt(fn, code, start, end)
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
    today = new[new["date"] == pd.Timestamp(end)]
    if today.empty or pd.isna(today["close"].iloc[0]):
        raise RuntimeError(f"未返回期末日 {end} 的收盘价")
    return {"name": name, "add": add, "close": float(today["close"].iloc[0])}


def _cross_check(cands: list[dict]) -> tuple[dict, list[str]]:
    """在多个在线源之间交叉校验期末日收盘价。

    3 源时按“收盘价一致”投票，取一致性最高的源（同票按源优先级）；
    2 源不一致时无法表决，直接采用优先级更高的源并把差异作为冲突上报。
    返回 (选中的候选, 冲突描述列表)。
    """
    def rel(a: float, b: float) -> float:
        return abs(a - b) / max(abs(a), abs(b), 1e-9)

    priority = {name: idx for idx, (name, _) in enumerate(ONLINE_SOURCES)}
    scored = sorted(
        cands,
        key=lambda c: (
            -sum(1 for other in cands if rel(other["close"], c["close"]) <= CROSS_CHECK_TOL),
            priority.get(c["name"], 99),
        ),
    )
    chosen = scored[0]
    conflicts = [
        f"{c['name']}={c['close']:.4f} 与 {chosen['name']}={chosen['close']:.4f} "
        f"相差 {rel(c['close'], chosen['close']) * 100:.2f}%"
        for c in cands
        if c is not chosen and rel(c["close"], chosen["close"]) > CROSS_CHECK_TOL
    ]
    return chosen, conflicts


def update_one(code: str, target: date) -> dict:
    """补齐单个标的到 target 的行情，并返回本次用到的行情源信息。"""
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
    info = {"code": code, "source": None, "online": [], "manual": False,
            "conflict": None, "needed": last < target}

    if last < target:
        # 往前多取几天，便于校验复权衔接
        probe_start = last - timedelta(days=5)
        errors, cands = [], []
        for name, fn in ONLINE_SOURCES:
            try:
                cands.append(_fetch_candidate(name, fn, code, probe_start, target, valid, last))
                SOURCE_LOG.append({"code": code, "source": name, "ok": True, "error": None})
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)[:180]
                SOURCE_LOG.append({"code": code, "source": name, "ok": False, "error": msg})
                errors.append(f"{name}={msg}")

        info["online"] = [c["name"] for c in cands]
        if cands:
            chosen, conflicts = _cross_check(cands)
            if conflicts:
                info["conflict"] = "；".join(conflicts)
                print(f"    [WARN] {code} 多源收盘价不一致：{info['conflict']}（已采用 {chosen['name']}）")
        else:
            # 在线源全部失败：只能人工补数（不参与交叉校验）
            try:
                chosen = _fetch_candidate("manual", fetch_manual, code, probe_start, target, valid, last)
                SOURCE_LOG.append({"code": code, "source": "manual", "ok": True, "error": None})
                info["manual"] = True
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)[:180]
                SOURCE_LOG.append({"code": code, "source": "manual", "ok": False, "error": msg})
                raise RuntimeError("全部行情源都无法补齐数据：" + "；".join(errors + [f"manual={msg}"]))

        info["source"] = chosen["name"]
        merged = pd.concat([old, chosen["add"]], ignore_index=True)
        merged = merged.drop_duplicates("date", keep="last").sort_values("date")
        merged.to_csv(path, index=False, encoding="utf-8-sig")
        used = "manual（人工补数）" if info["manual"] else f"{chosen['name']}，在线源 {len(info['online'])} 个"
        print(f"    [{code}] 补抓 {last}~{target} 使用 {used}")
        time.sleep(0.4)

    cur = pd.read_csv(path, parse_dates=["date"])
    have = cur[cur["date"] == pd.Timestamp(target)]
    if have.empty or have[["open", "close"]].isna().any().any():
        raise RuntimeError(f"{code} 缺少 {target} 的开盘/收盘价")
    return info


def main() -> None:
    parser = argparse.ArgumentParser(description="S8 每日数据更新 + 导出次日目标")
    parser.add_argument("--date", help="期末交易日 YYYYMMDD，默认按当前时间推断")
    parser.add_argument("--also-copy", help="导出后同时复制到的路径（例如网站根目录 s8.json）")
    parser.add_argument("--allow-single-source", action="store_true",
                        help="只拿到 1 个行情源时也生成仓位（需人工确认行情无误后使用）")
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

    failures, infos = [], []
    for code in codes:
        try:
            infos.append(update_one(code, target))
            print(f"  [OK] {code} {target} 行情就绪")
        except Exception as exc:
            failures.append((code, str(exc)))
            print(f"  [FAIL] {code}: {exc}")

    online_union = sorted({name for info in infos for name in info["online"]})
    fetched = [info for info in infos if info["needed"]]
    counts = [len(info["online"]) for info in fetched]
    summary = {
        "sources": len(online_union),
        "source_names": online_union,
        "online_min": min(counts) if counts else 0,
        "fetched_codes": len(fetched),
        "single_source_codes": [info["code"] for info in fetched if len(info["online"]) == 1],
        "manual_codes": [info["code"] for info in infos if info["manual"]],
        "conflicts": [{"code": info["code"], "detail": info["conflict"]}
                      for info in infos if info["conflict"]],
        "allow_single_source": bool(args.allow_single_source),
    }
    print("[SOURCES] " + json.dumps(summary, ensure_ascii=False))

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

    n_sources = summary["sources"]
    # 手动补数属于用户自己确认过的数据，不算“无交叉校验的在线单源”，无需再放行
    manual_only = n_sources == 0 and bool(summary["manual_codes"])
    # 没有抓取动作（行情本来就齐）时不存在单源风险
    if fetched and n_sources <= 1 and not manual_only and not args.allow_single_source:
        print("\n[PAUSED] 本次只有 %d 个行情源可用（%s），缺少交叉校验，已暂停生成仓位。"
              % (n_sources, "、".join(online_union) or "无"))
        print("  请确认该源行情无误后，手动放行：python s8_daily.py --allow-single-source")
        sys.exit(3)
    if not fetched:
        print("\n[INFO] 所有标的行情已是最新，本次没有抓取动作。")
    if manual_only:
        print("\n[WARN] 全部行情来自手动补数（data/manual_quotes.json），按人工确认执行。")
    if n_sources == 2:
        print("\n[WARN] 本次仅 2 个行情源可用（%s），将执行回测，但没有第三个源可交叉校验。"
              % "、".join(online_union))
    if n_sources <= 1 and args.allow_single_source:
        print("\n[WARN] 已按人工放行使用单源行情（%s），请注意核对收盘价。"
              % ("、".join(online_union) or "手动补数"))
    if summary["single_source_codes"]:
        print("[WARN] 以下标的只有一个源可用：%s" % "、".join(summary["single_source_codes"]))
    for item in summary["conflicts"]:
        print("[WARN] %s 多源收盘价不一致：%s" % (item["code"], item["detail"]))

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

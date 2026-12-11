"""把 S8 回测结果导出成 JSON，供静态网站直接托管（无需后端）。

用法：
    python s8_export.py                        # 默认 web/s8.json（s8 原版）
    python s8_export.py --variant s8-4         # 导出月4熔断版本
    python s8_export.py --with-trades          # 附带全部交割记录（文件会大 0.5MB 左右）
    python s8_export.py --out public/data/s8.json
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from s8_engine import run

BASE_DIR = Path(__file__).resolve().parent
THRESHOLDS = {"s8": None, "s8-4": -0.04, "s8-6": -0.06, "s8-8": -0.08}


def main() -> None:
    parser = argparse.ArgumentParser(description="导出 S8 回测 JSON")
    parser.add_argument("--variant", default="s8", choices=list(THRESHOLDS),
                        help="策略变体：s8 / s8-4 / s8-6 / s8-8")
    parser.add_argument("--out", default=None, help="输出路径，默认 web/<variant>.json")
    parser.add_argument("--with-trades", action="store_true", help="附带逐笔交割单")
    parser.add_argument("--no-positions", action="store_true", help="不导出每日持仓")
    parser.add_argument("--pretty", action="store_true", help="缩进美化输出")
    args = parser.parse_args()

    out_path = Path(args.out) if args.out else BASE_DIR / "web" / f"{args.variant}.json"
    if not out_path.is_absolute():
        out_path = BASE_DIR / out_path

    data = run(
        monthly_mdd_threshold=THRESHOLDS[args.variant],
        with_trades=args.with_trades,
        with_positions=not args.no_positions,
    )
    data["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False,
                  indent=2 if args.pretty else None,
                  separators=None if args.pretty else (",", ":"))

    size_kb = out_path.stat().st_size / 1024
    m = data["metrics"]
    print(f"已导出 {data['strategy']} -> {out_path}  ({size_kb:.1f} KB)")
    print(f"  平均年化 {m['avg_annual_return']*100:.2f}%  "
          f"CAGR {m['cagr']*100:.2f}%  MDD {m['max_drawdown']*100:.2f}%  "
          f"Sharpe {m['sharpe']:.3f}")
    print(f"  净值点 {len(data['nav'])}  次日目标仓位 "
          f"{data['next']['total_position']*100:.2f}%")


if __name__ == "__main__":
    main()

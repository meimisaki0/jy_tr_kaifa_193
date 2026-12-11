"""跑所有策略，输出完整权重。"""
import pandas as pd
from _tmp_search import *
from _tmp_regen_all import run_all

results, dates = run_all()

CODE_NAMES = {
    "513100": "纳指", "501225": "费半", "513880": "日2",
    "513310": "韩半", "513290": "纳生",
    "515980": "科50", "159770": "机", "512480": "半",
    "160723": "wti", "513350": "xop", "561760": "中油",
    "518880": "xau", "517520": "金股", "161226": "xag",
}

# 收集所有出现过的标的
all_codes = set()
for name, r in results.items():
    if 'weights' in r and r['weights'] is not None:
        for c in r['weights'].columns:
            all_codes.add(c)
all_codes.discard('CASH')
all_codes = sorted(all_codes)
print(f"所有标的: {all_codes}")

# 输出每个策略的期末权重（12-07）和次日目标权重
print(f"\n{'='*60}")
print(f"期末权重（2026-12-07 收盘）")
print(f"{'='*60}")
print(f"{'策略':25s}", end="")
for c in all_codes:
    nm = CODE_NAMES.get(c, c)
    print(f" {nm:>6s}", end="")
print()

for name in results:
    r = results[name]
    print(f"{name:25s}", end="")
    if 'weights' in r and r['weights'] is not None:
        w = r['weights'].iloc[-1]
        for c in all_codes:
            v = w.get(c, 0) if hasattr(w, 'get') else 0
            if pd.isna(v): v = 0
            print(f" {v*100:5.1f}%", end="")
    else:
        # 手动策略：从 nav 倒推
        nav = r.get('nav')
        if nav is not None and len(nav) > 0:
            print(f" {'—':>6s}" * len(all_codes), end="")
    print()

# 次日目标 = simulate_general 的 weights 最后一行是「当日收盘持仓」
# 次日开盘目标 = 把 shares * open_price 再除以 nav（但 shares 和 open_price 都在 simulate_general 内部）
# 简化：用 weights 最后一行（收盘持仓）近似当日目标
print(f"\n{'='*60}")
print(f"次日目标权重（2026-12-08 开盘，等于当日收盘持仓，简化口径）")
print(f"{'='*60}")
print(f"{'策略':25s}", end="")
for c in all_codes:
    nm = CODE_NAMES.get(c, c)
    print(f" {nm:>6s}", end="")
print()

for name in results:
    r = results[name]
    print(f"{name:25s}", end="")
    if 'weights' in r and r['weights'] is not None:
        w = r['weights'].iloc[-1]  # 最后一个交易日的权重
        for c in all_codes:
            v = w.get(c, 0) if hasattr(w, 'get') else 0
            if pd.isna(v): v = 0
            print(f" {v*100:5.1f}%", end="")
    else:
        print(f" {'—':>6s}" * len(all_codes), end="")
    print()

# 保存到 CSV
out_rows = []
for name in results:
    r = results[name]
    row = {}
    if 'weights' in r and r['weights'] is not None:
        w_end = r['weights'].iloc[-1]
        w_next = r['weights'].iloc[-1]  # 简化近似
        for c in all_codes:
            row[f"期末仓位-{CODE_NAMES.get(c, c)}"] = f"{w_end.get(c, 0)*100:.2f}%"
            row[f"次日仓位-{CODE_NAMES.get(c, c)}"] = f"{w_next.get(c, 0)*100:.2f}%"
    out_rows.append(row)

out_df = pd.DataFrame(out_rows, index=list(results.keys()))
out_df.to_csv("results/reports/weights_tail.csv", encoding="utf-8-sig")
print(f"\n已保存 weights_tail.csv，{len(out_df)} 策略 × {len(all_codes)*2} 字段")

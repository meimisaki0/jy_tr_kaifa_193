"""精确填 30 行仓位大表（期末 12-07 + 次日 12-08）。
所有策略的 weights 直接来自 run_all 返回值（刚修改过）。
"""
import pandas as pd
from pathlib import Path
from _tmp_regen_all import run_all

results, dates = run_all()
LAST = dates[-1]

# 行映射
CODE_MAP = {
    "费半": "501225", "日2": "513880", "韩半": "513310", "纳生": "513290",
    "人": "—",
    "机": "159770", "半": "512480", "wti": "160723", "xop": "513350",
    "中油": "561760", "xau": "518880", "金股": "517520", "xag": "161226",
    "科50": "515980", "纳指": "513100",
}
LABELS_END = [f"期末仓位-{k}" for k in CODE_MAP]
LABELS_NEXT = [f"次日仓位-{k}" for k in CODE_MAP]
NAMES = list(results.keys())

def get_weight(name, code):
    """从 results 里拿权重"""
    if code == "—":
        return 0.0
    r = results.get(name)
    if r is None or r.get('weights') is None:
        return 0.0
    w = r['weights'].iloc[-1]
    v = float(w.get(code, 0.0)) if not pd.isna(w.get(code)) else 0.0
    return max(v, 0.0)  # 负数也截 0

def fmt(v):
    if v <= 0.001:
        return ""
    return f"{v*100:.2f}%"

# 构建表格
lines = []
lines.append("| | " + " | ".join(NAMES) + " |")
lines.append("|" + "---|" * (len(NAMES) + 1))

for label in LABELS_END:
    nm = label.split("-", 1)[1]
    code = CODE_MAP[nm]
    row = [fmt(get_weight(n, code)) for n in NAMES]
    lines.append(f"| {label} | " + " | ".join(row) + " |")

for label in LABELS_NEXT:
    nm = label.split("-", 1)[1]
    code = CODE_MAP[nm]
    row = [fmt(get_weight(n, code)) for n in NAMES]
    lines.append(f"| {label} | " + " | ".join(row) + " |")

out = "\n".join(lines)
print(out)

out_path = Path("results/reports/仓位大表_1207.md")
out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_text(out, encoding="utf-8")
print(f"\n✅ 已保存 {out_path}，共 {len(LABELS_END)+len(LABELS_NEXT)+2} 行")

# 验证：每列权重和应该接近 100%（含 CASH）
print("\n=== 各策略期末权重和验证（含 CASH）===")
for name in NAMES:
    r = results.get(name)
    if r is None or r.get('weights') is None:
        continue
    w = r['weights'].iloc[-1]
    total = w.sum()
    print(f"  {name}: sum={total*100:.2f}%")

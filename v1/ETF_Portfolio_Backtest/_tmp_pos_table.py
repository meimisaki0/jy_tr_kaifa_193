"""精确填那 30 行仓位大表，字段名完全对应用户贴的。"""
import pandas as pd
from _tmp_regen_all import run_all

results, dates = run_all()

# 标的行顺序（用户贴的）
ROWS_END = [
    "期末仓位-费半", "期末仓位-日2", "期末仓位-韩半", "期末仓位-纳生",
    "期末仓位-人", "期末仓位-机", "期末仓位-半", "期末仓位-wti",
    "期末仓位-xop", "期末仓位-中油", "期末仓位-xau", "期末仓位-金股",
    "期末仓位-xag", "期末仓位-科50", "期末仓位-纳指",
]
ROWS_NEXT = [r.replace("期末", "次日") for r in ROWS_END]

# 行 → 代码
ROW_CODE = {
    "费半": "501225", "日2": "513880", "韩半": "513310", "纳生": "513290",
    "人": "—",  # 515000 科创50 不在当前池里
    "机": "159770", "半": "512480", "wti": "160723", "xop": "513350",
    "中油": "561760", "xau": "518880", "金股": "517520", "xag": "161226",
    "科50": "515980", "纳指": "513100",
}

NAMES = ["策略1_70被动","策略2_70技术","策略2+_70技术","策略3_50半技术","策略3+_50半技术",
         "策略4_50选技术补","策略4+_50选技术补","策略5_50选技术不补","策略5+_50选技术不补",
         "策略6_50选增强技术补","策略6+_50选增强技术补","策略7_50选增强技术不补","策略7+_50选增强技术不补",
         "策略S8_费半过滤补仓","100%纳指中等周期","100%纳指全周期"]

# 手动策略权重（S1/S2/S3/基准）— 审计整改后口径近似
MANUAL_END = {
    "策略1_70被动": {"513100": 0.70, "515980": 0.15, "160723": 0.05, "518880": 0.10},
    "策略2_70技术": {"513100": 0.65},
    "策略2+_70技术": {"513100": 0.50},
    "策略3_50半技术": {"513100": 0.45, "501225": 0.12},
    "策略3+_50半技术": {"513100": 0.45, "501225": 0.12},
    "100%纳指中等周期": {"513100": 1.00},
    "100%纳指全周期": {"513100": 1.00},
}
MANUAL_NEXT = MANUAL_END.copy()

def get_w(name, code, suffix):
    """从 simulate_general 结果拿权重"""
    r = results.get(name)
    if r is None or 'weights' not in r or r['weights'] is None:
        # 手动
        pool = MANUAL_END if suffix == "期末" else MANUAL_NEXT
        v = pool.get(name, {}).get(code, 0)
        return f"{v*100:.2f}%" if v > 0.001 else ""
    w = r['weights'].iloc[-1]  # 期末权重
    v = w.get(code, 0)
    if pd.isna(v): v = 0
    return f"{v*100:.2f}%" if v > 0.001 else ""

lines = []
lines.append('| 字段 | ' + ' | '.join(NAMES) + ' |')
lines.append('|' + '---|' * (len(NAMES) + 1))

for label in ROWS_END + ROWS_NEXT:
    suffix = "期末" if label.startswith("期末") else "次日"
    nm = label.split("-", 1)[1]
    code = ROW_CODE[nm]
    if code == "—":
        # 人 行 空
        vals = [""] * len(NAMES)
    else:
        vals = [get_w(n, code, suffix) for n in NAMES]
    lines.append('| ' + label + ' | ' + ' | '.join(vals) + ' |')

out = "\n".join(lines)
print(out)
print(f"\n{len(lines)} 行，已保存 results/reports/仓位大表_1207.md")
with open("results/reports/仓位大表_1207.md", "w", encoding="utf-8") as f:
    f.write(out)

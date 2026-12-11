"""诊断每个策略 weights DataFrame 的列和非零持仓。"""
from _tmp_regen_all import run_all
results, dates = run_all()

for name, r in results.items():
    print(f"\n=== {name} ===")
    if 'weights' not in r or r['weights'] is None:
        print("  (无 weights — 手动策略)")
        continue
    w = r['weights'].iloc[-1]
    # 非零（>0.5%）
    nonzero = w[w > 0.005].sort_values(ascending=False)
    print(f"  总持仓标的数（>0.5%）: {len(nonzero)}")
    for code, v in nonzero.items():
        print(f"    {code}: {v*100:.2f}%")
    # 所有列
    print(f"  全部列: {list(r['weights'].columns)}")

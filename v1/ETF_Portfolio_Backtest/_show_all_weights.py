from _tmp_regen_all import run_all
results, dates = run_all()
for name in results:
    r = results[name]
    print(f"\n{'='*60}")
    print(name)
    print('='*60)
    w = r['weights'].iloc[-1].sort_values(ascending=False)
    for code, v in w.items():
        if v > 0.0001:
            print(f"  {code}: {v*100:.2f}%")
    print(f"  SUM: {w.sum()*100:.2f}%")

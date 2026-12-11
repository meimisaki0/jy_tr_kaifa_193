import pandas as pd

a = pd.read_csv("_tmp_search_results.csv")
b = pd.read_csv("_tmp_search2_results.csv")
c = pd.read_csv("_tmp_search2b_results.csv")

allrows = pd.concat([a, b, c], ignore_index=True)
allrows = allrows.drop_duplicates(subset=["name"])
ok = allrows[(allrows.avg_annual >= 0.30) & (allrows.mdd >= -0.16)].copy()
ok = ok.sort_values("calmar", ascending=False).reset_index(drop=True)

cols = ["name", "avg_annual", "cagr", "mdd", "calmar", "sharpe", "sortino",
        "avg_exposure", "n_trades"]
out = ok[cols].head(20).copy()
for c_ in ["avg_annual", "cagr", "mdd", "avg_exposure"]:
    out[c_] = (out[c_] * 100).round(2)
for c_ in ["calmar", "sharpe", "sortino"]:
    out[c_] = out[c_].round(3)
out.to_csv("_tmp_top20.csv", index=False, encoding="utf-8-sig")

print(f"总测试组合 {len(allrows)}，满足约束 {len(ok)}")
print("\n=== 前 20 个满足约束的组合（按 Calmar）===")
print("name | 平均年化% | CAGR% | MDD% | Calmar | Sharpe | Sortino | 平均仓位% | 交易次数")
for _, r in out.iterrows():
    print(f"{r['name']} | {r['avg_annual']:.2f} | {r['cagr']:.2f} | {r['mdd']:.2f} | "
          f"{r['calmar']:.3f} | {r['sharpe']:.3f} | {r['sortino']:.3f} | "
          f"{r['avg_exposure']:.2f} | {r['n_trades']}")

print(f"\n已写 _tmp_top20.csv；满足约束比例 {len(ok)}/{len(allrows)}")

import pandas as pd

pd.set_option("display.width", 200)
df = pd.read_csv("_tmp_search2_results.csv")
ok = df[(df.avg_annual >= 0.30) & (df.mdd >= -0.16)]
print("total", len(df), "ok", len(ok))

print("\n--- 各 filter × sweep 最优 Calmar（base 20B30F）---")
sub = df[df.base == "20B30F"]
piv = sub.pivot_table(index="filter", columns="sweep", values="calmar")
print(piv.round(2).to_string())

print("\n--- MA 窗口邻域：20B30F + swB_D8/13 ---")
s2 = df[(df.base == "20B30F") & (df.sweep == "swB_D8/13")].sort_values("filter")
for _, r in s2.iterrows():
    print(f"{r['filter']:10s} ann={r['avg_annual']*100:6.2f} mdd={r['mdd']*100:7.2f} "
          f"Cal={r['calmar']:4.2f} Sh={r['sharpe']:4.2f} So={r['sortino']:4.2f} "
          f"exp={r['avg_exposure']*100:5.1f} n={r['n_trades']}")

print("\n--- MA 窗口邻域：20B30F + nosweep ---")
s2 = df[(df.base == "20B30F") & (df.sweep == "nosweep")].sort_values("filter")
for _, r in s2.iterrows():
    print(f"{r['filter']:10s} ann={r['avg_annual']*100:6.2f} mdd={r['mdd']*100:7.2f} "
          f"Cal={r['calmar']:4.2f} Sh={r['sharpe']:4.2f} So={r['sortino']:4.2f} "
          f"exp={r['avg_exposure']*100:5.1f} n={r['n_trades']}")

print("\n--- base 拆分邻域（MA32 + swB_D8/13）---")
s3 = df[(df["filter"] == "MA32") & (df.sweep == "swB_D8/13")].sort_values("base")
for _, r in s3.iterrows():
    print(f"{r['base']:10s} ann={r['avg_annual']*100:6.2f} mdd={r['mdd']*100:7.2f} "
          f"Cal={r['calmar']:4.2f} Sh={r['sharpe']:4.2f} So={r['sortino']:4.2f} "
          f"exp={r['avg_exposure']*100:5.1f} n={r['n_trades']}")

print("\n--- 约束满足率（按 filter）---")
for f, g in df.groupby("filter"):
    okf = g[(g.avg_annual >= 0.30) & (g.mdd >= -0.16)]
    print(f"{f:10s} {len(okf)}/{len(g)}")

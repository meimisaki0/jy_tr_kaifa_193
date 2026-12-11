import pandas as pd

df = pd.read_csv("_tmp_search_results.csv")
ok = df[(df.avg_annual >= 0.30) & (df.mdd >= -0.16)]
print("total", len(df), "ok", len(ok))


def show(title, g, n=10):
    print(f"\n--- {title} ---")
    for _, r in g.head(n).iterrows():
        print(f"{r['name']:32s} ann={r['avg_annual']*100:6.2f} mdd={r['mdd']*100:7.2f} "
              f"Cal={r['calmar']:4.2f} Sh={r['sharpe']:4.2f} So={r['sortino']:4.2f} "
              f"exp={r['avg_exposure']*100:5.1f} n={r['n_trades']}")


show("按 Sharpe 排序 TOP10", ok.sort_values("sharpe", ascending=False), 10)

print("\n--- 各 filter 的最优（按 Calmar）---")
for f, g in ok.groupby("filter"):
    r = g.sort_values("calmar", ascending=False).iloc[0]
    print(f"{f:12s} {r['name']:32s} ann={r['avg_annual']*100:6.2f} "
          f"mdd={r['mdd']*100:7.2f} Cal={r['calmar']:4.2f} Sh={r['sharpe']:4.2f}")

print("\n--- 各 base 的最优（按 Calmar）---")
for f, g in ok.groupby("base"):
    r = g.sort_values("calmar", ascending=False).iloc[0]
    print(f"{f:8s} {r['name']:32s} ann={r['avg_annual']*100:6.2f} "
          f"mdd={r['mdd']*100:7.2f} Cal={r['calmar']:4.2f} Sh={r['sharpe']:4.2f}")

print("\n--- 各 sweep 的最优（按 Calmar）---")
for f, g in ok.groupby("sweep"):
    r = g.sort_values("calmar", ascending=False).iloc[0]
    print(f"{f:15s} {r['name']:32s} ann={r['avg_annual']*100:6.2f} "
          f"mdd={r['mdd']*100:7.2f} Cal={r['calmar']:4.2f} Sh={r['sharpe']:4.2f}")

print("\n--- 全部 MA30_s0 / MA60_s0 / W8/13_s0 组合（按 Calmar）---")
sub = df[df["filter"].isin(["MA30_s0", "MA60_s0", "W8/13_s0", "MA20_s0"])]
show("MA 系列", sub.sort_values("calmar", ascending=False), 25)

import pandas as pd
from pathlib import Path

base = Path(__file__).resolve().parent
rep = base / "results" / "reports"
raw = base / "data" / "raw"

label_to_code = {"NASDAQ": "513100", "TECH": "159908", "OIL": "160723", "GOLD": "518880"}
buy_sides = {"BUY", "BUY_BASE", "BUY_SWEEP", "BUY"}
sell_sides = {"SELL", "SELL_SWEEP"}

def positions_from(path):
    df = pd.read_csv(path, encoding="utf-8-sig")
    df["sign"] = df["side"].map(lambda s: 1 if s in buy_sides else (-1 if s in sell_sides else 0))
    df["code"] = df["asset"].map(lambda a: label_to_code.get(a, str(a)))
    df = df[df["sign"] != 0]
    df["signed_shares"] = df["shares"] * df["sign"]
    return df.groupby(["strategy", "code"], as_index=False)["signed_shares"].sum()

pos_a = positions_from(rep / "strategy_trades.csv")
pos_b = positions_from(rep / "strategy4_family_trades.csv")
pos = pd.concat([pos_a, pos_b], ignore_index=True)
pos = pos[pos["signed_shares"].abs() > 1e-6]

metrics = pd.read_csv(rep / "strategy_metrics_detail.csv", encoding="utf-8-sig").set_index("strategy")
close = {}
for code in sorted(pos["code"].unique()):
    df = pd.read_csv(raw / f"{code}.csv", parse_dates=["date"]).set_index("date").sort_index()
    close[code] = float(df.loc[pd.Timestamp("2026-12-04"), "close"])

order = ["策略1_70被动", "策略2_70技术", "策略2+_70技术", "策略3_50半技术", "策略3+_50半技术",
         "策略4_50选技术补", "策略4+_50选技术补", "策略5_50选技术不补", "策略5+_50选技术不补",
         "策略6_50选增强技术补", "策略6+_50选增强技术补", "策略7_50选增强技术不补", "策略7+_50选增强技术不补"]
for strat in order:
    sub = pos[pos["strategy"] == strat].copy()
    nav = float(metrics.loc[strat, "final_nav"])
    sub["value"] = sub["signed_shares"] * sub["code"].map(close)
    sub["weight"] = sub["value"] / nav
    sub = sub.sort_values("value", ascending=False)
    print(f"\n{strat}  nav={nav:,.2f}  n={len(sub)}")
    print(sub[["code", "signed_shares", "value", "weight"]].to_string(index=False, formatters={
        "signed_shares": "{:.2f}".format, "value": "{:,.2f}".format, "weight": "{:.2%}".format
    }))

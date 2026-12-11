import pandas as pd
import numpy as np
from pathlib import Path
from signals import period_action_state, period_action_state_macd
from config import STRATEGY4_POOLS, STRATEGY4_RANK_TOLERANCE

base = Path(__file__).resolve().parent
raw = base / "data" / "raw"

codes = ["513100", "513880", "513310", "513290", "159509", "515980", "159770",
         "512480", "160723", "513350", "931248", "518880", "517520", "161226",
         "159908", "515000", "159930", "161130", "588000", "159258", "159309"]

close = {}
for code in codes:
    df = pd.read_csv(raw / f"{code}.csv", parse_dates=["date"]).set_index("date").sort_index()
    close[code] = df["close"].astype(float)

def last_state(series, freq=None, macd=False):
    s = series.copy()
    if freq:
        s = s.resample(freq).last().dropna()
    fn = period_action_state_macd if macd else period_action_state
    _, st = fn(s)
    return float(st.iloc[-1])

def weekly_state(code, macd=False):
    return last_state(close[code], "W-FRI", macd)

def monthly_state(code, macd=False):
    return last_state(close[code], "ME", macd)

def daily_state(code, macd=False):
    return last_state(close[code], None, macd)

def select_one(category):
    metrics = []
    for code in STRATEGY4_POOLS[category]:
        s = close[code]
        r5 = float(s.iloc[-1] / s.iloc[-6] - 1.0)
        r10 = float(s.iloc[-1] / s.iloc[-11] - 1.0)
        metrics.append((code, r5, r10))
    best5 = max(x[1] for x in metrics)
    near = [x for x in metrics if best5 - x[1] < STRATEGY4_RANK_TOLERANCE]
    if len(near) >= 2:
        return max(near, key=lambda x: (x[2], x[1], x[0]))[0]
    return max(metrics, key=lambda x: (x[1], x[0]))[0]

def s4_set(base_codes, plus, sweep_code):
    out = set(base_codes)
    for cat in STRATEGY4_POOLS:
        sel = select_one(cat)
        if weekly_state(sel, plus) > 0:
            out.add(sel)
        if daily_state(sel, plus) > 0:
            out.add(sel)
    if sweep_code:
        out.add(sweep_code)
    return out

print("selected mid/short (12-04 close -> 12-07 open):")
for cat in STRATEGY4_POOLS:
    sel = select_one(cat)
    print(cat, sel, "weekly", weekly_state(sel, False), weekly_state(sel, True),
          "daily", daily_state(sel, False), daily_state(sel, True))

print("\nstrategy sets:")
sets = {}
sets["策略1_70被动"] = {"513100", "159908", "160723", "518880"}
for name, plus in [("策略2_70技术", False), ("策略2+_70技术", True)]:
    out = set()
    if monthly_state("513100", plus) > 0:
        out.add("513100")
    for code in ["159908", "160723", "518880"]:
        if weekly_state(code, plus) > 0:
            out.add(code)
    sets[name] = out
for name, plus in [("策略3_50半技术", False), ("策略3+_50半技术", True)]:
    out = {"513100"}
    for code in ["513100", "159908", "160723", "518880"]:
        if weekly_state(code, plus) > 0:
            out.add(code)
    sets[name] = out
sets["策略4_50选技术补"] = s4_set({"513100"}, False, "513100")
sets["策略4+_50选技术补"] = s4_set({"513100"}, True, "513100")
sets["策略5_50选技术不补"] = s4_set({"513100"}, False, None)
sets["策略5+_50选技术不补"] = s4_set({"513100"}, True, None)
sets["策略6_50选增强技术补"] = s4_set({"513100", "159509"}, False, "159509")
sets["策略6+_50选增强技术补"] = s4_set({"513100", "159509"}, True, "159509")
sets["策略7_50选增强技术不补"] = s4_set({"513100", "159509"}, False, None)
sets["策略7+_50选增强技术不补"] = s4_set({"513100", "159509"}, True, None)
for name in ["100%纳指中等周期", "100%纳指短周期", "100%纳指全周期"]:
    sets[name] = {"513100"}

for k, v in sets.items():
    print(k, sorted(v))

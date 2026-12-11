import pandas as pd
import numpy as np
from pathlib import Path
import strategies as st
import strategy4 as s4
from config import (
    STRATEGY_WEIGHTS, STRATEGY3_BASE_WEIGHTS, STRATEGY3_TECH_WEIGHTS,
    STRATEGY_ASSETS, STRATEGY4_BASE_CODE, STRATEGY4_BASE_WEIGHT,
    STRATEGY4_ENHANCED_BASE, STRATEGY4_ENHANCED_SWEEP,
)

NEXT = pd.Timestamp("2026-12-07")

def append_day(frames, open_df, close_df, dates, calendar):
    last = dates[-1]
    for code, df in frames.items():
        row = df.loc[last].copy()
        df.loc[NEXT] = row
        frames[code] = df.sort_index()
    open_df.loc[NEXT] = close_df.loc[last]
    close_df.loc[NEXT] = close_df.loc[last]
    dates = dates.append(pd.DatetimeIndex([NEXT]))
    calendar = calendar.append(pd.DatetimeIndex([NEXT]))
    return frames, open_df, close_df, dates, calendar

# ---------- strategies 1-3 ----------
frames, open_df, close_df, dates, calendar, start = st.load_panel()
sig04 = st.build_strategy_signals(frames, calendar, dates)
defs = [
    ("策略1_70被动", STRATEGY_WEIGHTS, {}, {}, None),
    ("策略2_70技术", {}, STRATEGY_WEIGHTS, {a: sig04[(a, "M" if a == "NASDAQ" else "W")] for a in STRATEGY_ASSETS}, None),
    ("策略2+_70技术", {}, STRATEGY_WEIGHTS, {a: sig04[(a, "M_MACD" if a == "NASDAQ" else "W_MACD")] for a in STRATEGY_ASSETS}, None),
    ("策略3_50半技术", STRATEGY3_BASE_WEIGHTS, STRATEGY3_TECH_WEIGHTS, {a: sig04[(a, "W")] for a in STRATEGY_ASSETS}, None),
    ("策略3+_50半技术", STRATEGY3_BASE_WEIGHTS, STRATEGY3_TECH_WEIGHTS, {a: sig04[(a, "W_MACD")] for a in STRATEGY_ASSETS}, None),
]
res04_13 = {name: st.simulate(name, open_df, close_df, b, t, s, sw) for name, b, t, s, sw in defs}
frames, open_df, close_df, dates2, calendar2 = append_day(frames, open_df, close_df, dates, calendar)
sig07 = st.build_strategy_signals(frames, calendar2, dates2)
defs07 = [
    ("策略1_70被动", STRATEGY_WEIGHTS, {}, {}, None),
    ("策略2_70技术", {}, STRATEGY_WEIGHTS, {a: sig07[(a, "M" if a == "NASDAQ" else "W")] for a in STRATEGY_ASSETS}, None),
    ("策略2+_70技术", {}, STRATEGY_WEIGHTS, {a: sig07[(a, "M_MACD" if a == "NASDAQ" else "W_MACD")] for a in STRATEGY_ASSETS}, None),
    ("策略3_50半技术", STRATEGY3_BASE_WEIGHTS, STRATEGY3_TECH_WEIGHTS, {a: sig07[(a, "W")] for a in STRATEGY_ASSETS}, None),
    ("策略3+_50半技术", STRATEGY3_BASE_WEIGHTS, STRATEGY3_TECH_WEIGHTS, {a: sig07[(a, "W_MACD")] for a in STRATEGY_ASSETS}, None),
]
res07_13 = {name: st.simulate(name, open_df, close_df, b, t, s, sw) for name, b, t, s, sw in defs07}
label_map = {v: k for k, v in STRATEGY_ASSETS.items()}

# ---------- strategies 4-7+ ----------
f4, o4, c4, d4, cal4, s4start = s4.load_panel()
r5, r10 = s4.build_rank_inputs(f4, cal4, d4)
ds, ws, dm, wm = s4.build_ema_states(f4, cal4, d4)
mid, short, _ = s4.build_selections(d4, r5, r10)
variants = [
    ("策略4_50选技术补", {STRATEGY4_BASE_CODE: STRATEGY4_BASE_WEIGHT}, STRATEGY4_BASE_CODE),
    ("策略5_50选技术不补", {STRATEGY4_BASE_CODE: STRATEGY4_BASE_WEIGHT}, None),
    ("策略6_50选增强技术补", STRATEGY4_ENHANCED_BASE, STRATEGY4_ENHANCED_SWEEP),
    ("策略7_50选增强技术不补", STRATEGY4_ENHANCED_BASE, None),
]
res04_47 = {}
for name, bw, sw in variants:
    res04_47[name] = s4.simulate(o4, c4, d4, mid, short, ds, ws, name=name, base_weights=bw, sweep_code=sw)
    res04_47[name.replace("_50", "+_50", 1)] = s4.simulate(o4, c4, d4, mid, short, dm, wm, name=name.replace("_50", "+_50", 1), base_weights=bw, sweep_code=sw)

f4, o4, c4, d5, cal5 = append_day(f4, o4, c4, d4, cal4)
r5, r10 = s4.build_rank_inputs(f4, cal5, d5)
ds, ws, dm, wm = s4.build_ema_states(f4, cal5, d5)
mid, short, _ = s4.build_selections(d5, r5, r10)
res07_47 = {}
for name, bw, sw in variants:
    res07_47[name] = s4.simulate(o4, c4, d5, mid, short, ds, ws, name=name, base_weights=bw, sweep_code=sw)
    res07_47[name.replace("_50", "+_50", 1)] = s4.simulate(o4, c4, d5, mid, short, dm, wm, name=name.replace("_50", "+_50", 1), base_weights=bw, sweep_code=sw)

# combine
all04 = {}
all07 = {}
for name, r in res04_13.items():
    all04[name] = {code: r["weights"].iloc[-1].get(label, 0.0) for label, code in STRATEGY_ASSETS.items()}
for name, r in res07_13.items():
    all07[name] = {code: r["weights"].iloc[-1].get(label, 0.0) for label, code in STRATEGY_ASSETS.items()}
for name, r in res04_47.items():
    all04[name] = {code: r["weights"].iloc[-1].get(code, 0.0) for code in r["weights"].columns}
for name, r in res07_47.items():
    all07[name] = {code: r["weights"].iloc[-1].get(code, 0.0) for code in r["weights"].columns}

codes = ["513100", "513880", "513310", "513290", "159509", "515980", "159770",
         "512480", "160723", "513350", "931248", "518880", "517520", "161226",
         "159908", "515000", "159930", "161130", "588000", "159309"]
order = ["策略1_70被动", "策略2_70技术", "策略2+_70技术", "策略3_50半技术", "策略3+_50半技术",
         "策略4_50选技术补", "策略4+_50选技术补", "策略5_50选技术不补", "策略5+_50选技术不补",
         "策略6_50选增强技术补", "策略6+_50选增强技术补", "策略7_50选增强技术不补", "策略7+_50选增强技术不补"]
for code in codes:
    vals = []
    for name in order:
        a = all04[name].get(code, 0.0)
        b = all07[name].get(code, 0.0)
        if abs(a) < 1e-9 and abs(b) < 1e-9:
            vals.append("")
        else:
            vals.append(f"{a:.2%}→{b:.2%}")
    print("| " + code + " | " + " | ".join(vals) + " |")

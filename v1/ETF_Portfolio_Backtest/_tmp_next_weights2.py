import pandas as pd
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
        df.loc[NEXT] = df.loc[last].copy()
        frames[code] = df.sort_index()
    open_df.loc[NEXT] = close_df.loc[last]
    close_df.loc[NEXT] = close_df.loc[last]
    return frames, open_df, close_df, dates.append(pd.DatetimeIndex([NEXT])), calendar.append(pd.DatetimeIndex([NEXT]))

# strategy4 panel defines unified 2023-12-13 start
f4, o4, c4, d4, cal4, _ = s4.load_panel()
r5, r10 = s4.build_rank_inputs(f4, cal4, d4)
ds, ws, dm, wm = s4.build_ema_states(f4, cal4, d4)
mid, short, _ = s4.build_selections(d4, r5, r10)
variants = [
    ("策略4_50选技术补", {STRATEGY4_BASE_CODE: STRATEGY4_BASE_WEIGHT}, STRATEGY4_BASE_CODE),
    ("策略5_50选技术不补", {STRATEGY4_BASE_CODE: STRATEGY4_BASE_WEIGHT}, None),
    ("策略6_50选增强技术补", STRATEGY4_ENHANCED_BASE, STRATEGY4_ENHANCED_SWEEP),
    ("策略7_50选增强技术不补", STRATEGY4_ENHANCED_BASE, None),
]
res04_47, res07_47 = {}, {}
for name, bw, sw in variants:
    res04_47[name] = s4.simulate(o4, c4, d4, mid, short, ds, ws, name=name, base_weights=bw, sweep_code=sw)
    res04_47[name.replace("_50", "+_50", 1)] = s4.simulate(o4, c4, d4, mid, short, dm, wm, name=name.replace("_50", "+_50", 1), base_weights=bw, sweep_code=sw)
f4, o4b, c4b, d4b, cal4b = append_day(f4, o4.copy(), c4.copy(), d4, cal4)
r5, r10 = s4.build_rank_inputs(f4, cal4b, d4b)
ds, ws, dm, wm = s4.build_ema_states(f4, cal4b, d4b)
mid, short, _ = s4.build_selections(d4b, r5, r10)
for name, bw, sw in variants:
    res07_47[name] = s4.simulate(o4b, c4b, d4b, mid, short, ds, ws, name=name, base_weights=bw, sweep_code=sw)
    res07_47[name.replace("_50", "+_50", 1)] = s4.simulate(o4b, c4b, d4b, mid, short, dm, wm, name=name.replace("_50", "+_50", 1), base_weights=bw, sweep_code=sw)

# strategies 1-3: full history for signals, unified dates for simulation
frames, open_df, close_df, _, calendar, _ = st.load_panel()
o13 = open_df.reindex(d4)
c13 = close_df.reindex(d4)
sig04 = st.build_strategy_signals(frames, calendar, d4)
defs = [
    ("策略1_70被动", STRATEGY_WEIGHTS, {}, {}, None),
    ("策略2_70技术", {}, STRATEGY_WEIGHTS, {a: sig04[(a, "M" if a == "NASDAQ" else "W")] for a in STRATEGY_ASSETS}, None),
    ("策略2+_70技术", {}, STRATEGY_WEIGHTS, {a: sig04[(a, "M_MACD" if a == "NASDAQ" else "W_MACD")] for a in STRATEGY_ASSETS}, None),
    ("策略3_50半技术", STRATEGY3_BASE_WEIGHTS, STRATEGY3_TECH_WEIGHTS, {a: sig04[(a, "W")] for a in STRATEGY_ASSETS}, None),
    ("策略3+_50半技术", STRATEGY3_BASE_WEIGHTS, STRATEGY3_TECH_WEIGHTS, {a: sig04[(a, "W_MACD")] for a in STRATEGY_ASSETS}, None),
]
res04_13 = {n: st.simulate(n, o13, c13, b, t, s, sw) for n, b, t, s, sw in defs}
frames, open_df2, close_df2, d13b, cal13b = append_day(frames, open_df.copy(), close_df.copy(), open_df.index, calendar)
sig07 = st.build_strategy_signals(frames, cal13b, d13b[d13b >= d4[0]])
o13b = open_df2.reindex(d13b[d13b >= d4[0]])
c13b = close_df2.reindex(d13b[d13b >= d4[0]])
d13b = d13b[d13b >= d4[0]]
defs07 = [
    ("策略1_70被动", STRATEGY_WEIGHTS, {}, {}, None),
    ("策略2_70技术", {}, STRATEGY_WEIGHTS, {a: sig07[(a, "M" if a == "NASDAQ" else "W")] for a in STRATEGY_ASSETS}, None),
    ("策略2+_70技术", {}, STRATEGY_WEIGHTS, {a: sig07[(a, "M_MACD" if a == "NASDAQ" else "W_MACD")] for a in STRATEGY_ASSETS}, None),
    ("策略3_50半技术", STRATEGY3_BASE_WEIGHTS, STRATEGY3_TECH_WEIGHTS, {a: sig07[(a, "W")] for a in STRATEGY_ASSETS}, None),
    ("策略3+_50半技术", STRATEGY3_BASE_WEIGHTS, STRATEGY3_TECH_WEIGHTS, {a: sig07[(a, "W_MACD")] for a in STRATEGY_ASSETS}, None),
]
res07_13 = {n: st.simulate(n, o13b, c13b, b, t, s, sw) for n, b, t, s, sw in defs07}

label_to_code = {v: k for k, v in STRATEGY_ASSETS.items()}
all04, all07 = {}, {}
for n, r in res04_13.items():
    all04[n] = {code: r["weights"].iloc[-1].get(label, 0.0) for label, code in STRATEGY_ASSETS.items()}
for n, r in res07_13.items():
    all07[n] = {code: r["weights"].iloc[-1].get(label, 0.0) for label, code in STRATEGY_ASSETS.items()}
for n, r in res04_47.items():
    all04[n] = {c: r["weights"].iloc[-1].get(c, 0.0) for c in r["weights"].columns}
for n, r in res07_47.items():
    all07[n] = {c: r["weights"].iloc[-1].get(c, 0.0) for c in r["weights"].columns}
# benchmarks
for n in ["100%纳指中等周期", "100%纳指短周期", "100%纳指全周期"]:
    all04[n] = {"513100": 1.0}
    all07[n] = {"513100": 1.0}

codes = ["501225","513880","513310","513290","515980","159770","512480","160723","513350","931248","518880","517520","161226","588000","513100"]
order = ["策略1_70被动","策略2_70技术","策略2+_70技术","策略3_50半技术","策略3+_50半技术","策略4_50选技术补","策略4+_50选技术补","策略5_50选技术不补","策略5+_50选技术不补","策略6_50选增强技术补","策略6+_50选增强技术补","策略7_50选增强技术不补","策略7+_50选增强技术不补","100%纳指中等周期","100%纳指短周期","100%纳指全周期"]
for code in codes:
    old = [all04[n].get(code, 0.0) * 100 for n in order]
    new = [all07[n].get(code, 0.0) * 100 for n in order]
    if max(old) < 1e-9 and max(new) < 1e-9:
        print(f"{code} :: all blank")
    else:
        print(f"{code} :: " + " | ".join(f"{a:.2f}%→{b:.2f}%" for a, b in zip(old, new)))

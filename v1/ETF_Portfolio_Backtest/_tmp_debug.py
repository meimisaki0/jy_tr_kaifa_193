import pandas as pd
from strategy4 import load_panel, build_rank_inputs, build_selections

frames, open_df, close_df, dates, cal, start = load_panel()
r5, r10 = build_rank_inputs(frames, cal, dates)

print(f"start={start.date()}, dates[0]={dates[0].date()}, total={len(dates)}")
print(f"N类 codes in r5: {[c for c in r5.columns if c in ['501225','513880','513310','513290']]}")

# 检查 2024-05-20 附近
for d in dates[:15]:
    v = {}
    for c in ['501225','513880','513310','513290']:
        v[c] = r5.at[d, c] if c in r5.columns else 'MISSING'
    print(f"{d.date()}: r5 N = {v}")

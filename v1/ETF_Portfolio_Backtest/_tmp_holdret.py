import pandas as pd
import numpy as np
from strategies import run_all

results, _ = run_all()
dates = results[0]["nav"].index

codes = [
    ('513100', '纳指'), ('513880', '日2'), ('513310', '韩半'), ('513290', '纳生'),
    ('501225', '费半'), ('515980', '人'), ('159770', '机'), ('512480', '半'),
    ('160723', 'wti'), ('513350', 'xop'), ('931248', '中油'), ('518880', 'xau'),
    ('517520', '金股'), ('161226', 'xag'), ('588000', '科50'),
]
name = dict(codes)
prices = {}
for code, _ in codes:
    df = pd.read_csv(f'data/raw/{code}.csv', parse_dates=['date']).set_index('date').sort_index()
    s = df['close'].astype(float).reindex(dates).ffill()
    prices[code] = s
close = pd.DataFrame(prices)
rets = close.pct_change()

cat_code = {'NASDAQ': '513100', 'TECH': '588000', 'OIL': '160723', 'GOLD': '518880'}

all_rows = {}
mdd_rows = {}
for r in results:
    d = r['nav'].index
    w = r['weights'].reindex(d).copy()
    # map category columns to codes for strategies 1-3 / benchmark
    mapped = pd.DataFrame(index=w.index)
    for code, _ in codes:
        col = None
        if code in w.columns:
            col = code
        else:
            for cat, c in cat_code.items():
                if c == code and cat in w.columns:
                    col = cat
                    break
        mapped[code] = w[col] if col is not None else 0.0
    vals, mdds = {}, {}
    for code, _ in codes:
        held = (mapped[code].shift(1).fillna(0) > 1e-8).values
        if not held.any():
            vals[code] = np.nan
            mdds[code] = np.nan
            continue
        rr = rets[code].reindex(d).where(pd.Series(held, index=d), 0.0).fillna(0.0)
        vals[code] = float((1.0 + rr).prod() - 1.0)

        # 分段持仓内的最大回撤，取最差的一段
        worst = 0.0
        start = None
        for i, h in enumerate(held):
            if h and start is None:
                start = i
            if start is not None and (not h or i == len(held) - 1):
                end = i if h and i == len(held) - 1 else i - 1
                seg = close[code].reindex(d).iloc[start:end + 1].dropna()
                if len(seg) >= 2:
                    worst = min(worst, float((seg / seg.cummax() - 1).min()))
                start = None
        mdds[code] = worst
    all_rows[r['name']] = vals
    mdd_rows[r['name']] = mdds

keep = [
    '策略1_70被动', '策略2_70技术', '策略2+_70技术', '策略3_50半技术',
    '策略3+_50半技术', '策略4_50选技术补', '策略4+_50选技术补',
    '策略5_50选技术不补', '策略5+_50选技术不补', '策略6_50选增强技术补',
    '策略6+_50选增强技术补', '策略7_50选增强技术不补', '策略7+_50选增强技术不补',
    '100%纳指中等周期',
]
ret_df = pd.DataFrame(all_rows).T.reindex(keep)
mdd_df = pd.DataFrame(mdd_rows).T.reindex(keep)
ret_df.to_csv('_tmp_holdret.csv', encoding='utf-8-sig')
mdd_df.to_csv('_tmp_holdmdd.csv', encoding='utf-8-sig')

for strategy in keep:
    print(f'=== RET {strategy} ===')
    for code, v in ret_df.loc[strategy].dropna().sort_values().items():
        print(f'{name[code]}({code})\t{v*100:.2f}%')
    print(f'=== MDD {strategy} ===')
    for code, v in mdd_df.loc[strategy].dropna().sort_values().items():
        print(f'{name[code]}({code})\t{v*100:.2f}%')

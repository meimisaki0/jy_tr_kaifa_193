import pandas as pd

assets = [
    ('513100', '纳指'), ('513880', '日2'), ('513310', '韩半'), ('513290', '纳生'),
    ('501225', '费半'), ('515980', '人'), ('159770', '机'), ('512480', '半'),
    ('160723', 'wti'), ('513350', 'xop'), ('931248', '中油'), ('518880', 'xau'),
    ('517520', '金股'), ('161226', 'xag'), ('588000', '科50'),
]
start, end = '2023-12-13', '2026-12-04'
rows = []
for code, name in assets:
    df = pd.read_csv(f'data/raw/{code}.csv', parse_dates=['date']).sort_values('date')
    df = df[(df.date >= start) & (df.date <= end)]
    if len(df) < 2:
        rows.append((code, name, None, None, len(df), None))
        continue
    s = pd.Series(df['close'].astype(float).values)
    ret = s.iloc[-1] / s.iloc[0] - 1
    mdd = (s / s.cummax() - 1).min()
    rows.append((code, name, ret, mdd, len(df), df.date.min().date()))

print('=== 按总收益率从低到高 ===')
for code, name, ret, mdd, n, first in sorted(rows, key=lambda x: (x[2] is None, x[2] if x[2] is not None else 0)):
    print(f'{code}\t{name}\t{ret*100:.2f}%\t{mdd*100:.2f}%\t{n}\t{first}')

print('=== 按最大回撤从高到低（跌得最多在前） ===')
for code, name, ret, mdd, n, first in sorted(rows, key=lambda x: (x[3] is None, x[3] if x[3] is not None else 0)):
    print(f'{code}\t{name}\t{ret*100:.2f}%\t{mdd*100:.2f}%\t{n}\t{first}')

import pandas as pd
codes = ['501225','513880','513310','513290','515980','159770','512480','160723','513350','561760','518880','517520','161226','513100']
latest = None
for c in codes:
    df = pd.read_csv(f'data/raw/{c}.csv', parse_dates=['date']).set_index('date').sort_index()
    s = df.close
    first_idx = s.first_valid_index()
    if first_idx is None:
        print(f'{c}: ALL NaN!')
        continue
    d = first_idx.date()
    print(f'{c}: first close = {d}')
    if latest is None or d > latest:
        latest = d
print(f'\nLatest listing: {latest}')

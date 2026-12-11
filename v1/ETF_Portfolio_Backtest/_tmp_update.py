import time
from pathlib import Path

import pandas as pd

import download_data as dd

RAW = Path("data/raw")
CODES = [
    "513100", "501225", "513880", "513310", "513290",
    "515980", "159770", "512480", "160723", "513350",
    "931248", "518880", "517520", "161226",
]

for code in CODES:
    try:
        if code.startswith("93"):
            df = dd.download_index_one(code)
        else:
            df = dd.download_strategy_one(code)
        path = RAW / f"{code}.csv"
        if path.exists():
            old = pd.read_csv(path, parse_dates=["date"])
            df = pd.concat([old, df[df["date"] > old["date"].max()]])
            df = df.drop_duplicates(subset="date", keep="last").sort_values("date")
        df.to_csv(path, index=False, encoding="utf-8-sig")
        print(f"[OK] {code}: {df['date'].iloc[0].date()} ~ {df['date'].iloc[-1].date()} ({len(df)} 条)")
    except Exception as exc:
        print(f"[FAIL] {code}: {exc!r}")
    time.sleep(1.0)

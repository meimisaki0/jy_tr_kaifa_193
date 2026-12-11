"""快速诊断 S2/S3 的 state 和 shares"""
import _tmp_regen_all
from _tmp_regen_all import run_all
import pandas as pd

(results, dates) = run_all()
(frames, open_df, close_df, dates2, calendar, start,
 daily_state, weekly_state, daily_macd, weekly_macd,
 mid_sel, short_sel) = _tmp_regen_all.build_inputs()

LAST = dates[-1]
print(f"LAST = {LAST}")
print()

# 检查 daily_state / weekly_state / daily_macd / weekly_macd 有哪些列
print("daily_state columns:", list(daily_state.columns))
print("weekly_state columns:", list(weekly_state.columns))
print("daily_macd columns:", list(daily_macd.columns))
print("weekly_macd columns:", list(weekly_macd.columns))
print()

# 纳指月线
nas_monthly = daily_state["513100"].resample("ME").last()
nas_monthly_daily = nas_monthly.reindex(dates).ffill()
print(f"nas_monthly_daily dtype: {nas_monthly_daily.dtype}")
print(f"nas_monthly_daily[LAST] = {nas_monthly_daily.at[LAST]}")
print()

# S1 shares 检查
alloc_s1 = {"513100": 0.70, "515980": 0.15, "160723": 0.05, "518880": 0.10}
from _tmp_search import _fee, FEE_RATE, MIN_FEE, INITIAL_CAPITAL

def buy_lots(cash, code, tv, price):
    lots = max(1, int(tv / price / 100))
    qty = lots * 100
    spend = qty * price; fee = _fee(spend)
    if spend + fee > cash:
        lots = int(cash / (price * (1 + FEE_RATE)) / 100)
        if lots <= 0: return 0, cash
        qty = lots * 100
        spend = qty * price; fee = _fee(spend)
    cash -= spend + fee
    return qty, cash

cash = INITIAL_CAPITAL
shares = {}
for code, w in alloc_s1.items():
    price = open_df.at[dates[0], code]
    if pd.isna(price):
        for d in dates[:20]:
            p = open_df.at[d, code]
            if pd.notna(p): price = p; break
    print(f"  S1 init {code}: price={price}, target_value={INITIAL_CAPITAL*w:.0f}")
    if pd.notna(price) and price > 0:
        q, cash = buy_lots(cash, code, INITIAL_CAPITAL * w, price)
        shares[code] = q
        print(f"    → bought {q} shares, cash left {cash:.0f}")

print(f"\nS1 shares: {shares}")
close_vals = {c: close_df.at[LAST, c] for c in alloc_s1}
mv = sum(shares.get(c, 0) * close_vals[c] for c in alloc_s1 if pd.notna(close_vals[c]))
print(f"S1 total mv = {mv:.0f}")
for c in alloc_s1:
    print(f"  {c}: {shares.get(c,0)} shares × close={close_vals[c]:.3f} → mv={shares.get(c,0)*close_vals[c]:.0f} → w={shares.get(c,0)*close_vals[c]/mv*100:.2f}%")

# 检查 S2 rebalance
alloc_s2 = {"513100": 0.70, "515980": 0.15, "160723": 0.05, "518880": 0.10}
cash = INITIAL_CAPITAL
shares2 = {}
state_map_s2 = {"513100": nas_monthly_daily,
                "515980": weekly_state["515980"],
                "160723": weekly_state["160723"],
                "518880": weekly_state["518880"]}
print("\n--- S2 init ---")
for code, w in alloc_s2.items():
    price = open_df.at[dates[0], code]
    st = state_map_s2[code].at[dates[0]]
    print(f"  {code}: price={price}, state={st}, target={INITIAL_CAPITAL*w*(st if pd.notna(st) else 0.5):.0f}")
    if pd.isna(price) or price <= 0: continue
    q, cash = buy_lots(cash, code, INITIAL_CAPITAL * w * (st if pd.notna(st) else 0.5), price)
    shares2[code] = q
    print(f"    → bought {q}")

print(f"\nS2 shares after init: {shares2}")

# 跑 rebalance
n_trades = 0
for i, d in enumerate(dates):
    if i == 0: continue
    for code, w in alloc_s2.items():
        price = open_df.at[d, code]
        if pd.isna(price) or price <= 0: continue
        st = state_map_s2[code].at[d]
        factor = st if pd.notna(st) else 0.5
        target_val = INITIAL_CAPITAL * w * factor
        cur_val = shares2.get(code, 0) * price
        diff = target_val - cur_val
        if abs(diff) < price * 100: continue
        if diff > 0:
            q, cash = buy_lots(cash, code, diff, price)
            shares2[code] = shares2.get(code, 0) + q
            n_trades += 1
        else:
            to_sell = -diff / price
            cur_qty = shares2.get(code, 0)
            sell_qty = min(to_sell, cur_qty)
            if sell_qty >= 100 or (sell_qty > 0 and sell_qty >= cur_qty * 0.9):
                lots = int(sell_qty / 100) * 100
                if lots < 100 and sell_qty >= cur_qty * 0.9:
                    lots = cur_qty
                if lots > 0:
                    shares2[code] = cur_qty - lots
                    cash += lots * price - _fee(lots * price)
                    n_trades += 1

print(f"S2 total trades: {n_trades}")
print(f"S2 shares at LAST: {shares2}")
close_vals2 = {c: close_df.at[LAST, c] for c in alloc_s2}
mv2 = sum(shares2.get(c, 0) * close_vals2[c] for c in alloc_s2 if pd.notna(close_vals2[c]))
print(f"S2 total mv = {mv2:.0f}")
for c in alloc_s2:
    print(f"  {c}: {shares2.get(c,0)} shares × close={close_vals2[c]:.3f} → w={shares2.get(c,0)*close_vals2[c]/mv2*100:.2f}%")
print(f"  cash: {cash:.0f}")

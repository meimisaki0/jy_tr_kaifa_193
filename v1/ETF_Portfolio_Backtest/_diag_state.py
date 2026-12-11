"""查所有 state 在 LAST (12-07) 的值"""
import _tmp_regen_all
(results, dates) = _tmp_regen_all.run_all()
(frames, open_df, close_df, dates2, calendar, start,
 daily_state, weekly_state, daily_macd, weekly_macd,
 mid_sel, short_sel) = _tmp_regen_all.build_inputs()

LAST = dates[-1]
print(f"LAST = {LAST}")

nas_monthly = daily_state["513100"].resample("ME").last()
nas_monthly_daily = nas_monthly.reindex(dates).ffill()

print("\n=== daily_state at LAST ===")
for c in daily_state.columns:
    v = daily_state[c].at[LAST]
    print(f"  {c}: {v:.4f}")

print("\n=== weekly_state at LAST ===")
for c in weekly_state.columns:
    v = weekly_state[c].at[LAST]
    print(f"  {c}: {v:.4f}")

print("\n=== daily_macd at LAST ===")
for c in daily_macd.columns:
    v = daily_macd[c].at[LAST]
    print(f"  {c}: {v:.4f}")

print("\n=== weekly_macd at LAST ===")
for c in weekly_macd.columns:
    v = weekly_macd[c].at[LAST]
    print(f"  {c}: {v:.4f}")

print(f"\n=== nas_monthly_daily at LAST ===")
print(f"  {nas_monthly_daily.at[LAST]:.4f}")

print(f"\n=== 近期 nas_monthly_daily 尾部 ===")
print(nas_monthly_daily.tail(20))

print(f"\n=== mid_selection at LAST ===")
print(mid_sel.loc[LAST])
print(f"\n=== short_selection at LAST ===")
print(short_sel.loc[LAST])

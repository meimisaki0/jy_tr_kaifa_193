"""生成 S8 单策略精简表（严格按用户给定格式）。"""
import numpy as np
import pandas as pd
from pathlib import Path

import _tmp_regen_all as RA
from _tmp_search import FEE_RATE, INITIAL_CAPITAL, _fee, rule_signal, BASE, FEE
from config import STRATEGY4_POOLS, STRATEGY4_MID_WEIGHTS, STRATEGY4_SHORT_WEIGHT

results, dates = RA.run_all()
(frames, open_df, close_df, dates2, calendar, start,
 daily_state, weekly_state, daily_macd, weekly_macd,
 mid_sel, short_sel) = RA.build_inputs()

fee_scale = rule_signal(frames[FEE]["close"], calendar, dates, ("ma", 32)).astype(float)
base_gate = rule_signal(frames[BASE]["close"], calendar, dates, ("ema", 8, 13)).to_numpy()
LAST = dates[-1]

r = results["策略S8_费半过滤补仓"]
st = r["stats"]
w_last = r["weights"].iloc[-1]
nav = float(r["nav"].iloc[-1])

# ============ 期末权重-类别 ============
NASDAQ_CODES = {"513100"}
TECH_CODES = {"501225", "513880", "513310", "513290", "159770", "512480", "515980"}
OIL_CODES = {"160723", "513350", "561760"}
GOLD_CODES = {"518880", "517520", "161226"}

def cat_wt(codes):
    return sum(float(w_last.get(c, 0.0)) for c in codes if c in w_last.index)

wt_nasdaq  = cat_wt(NASDAQ_CODES)
wt_tech    = cat_wt(TECH_CODES)
wt_oil     = cat_wt(OIL_CODES)
wt_gold    = cat_wt(GOLD_CODES)
wt_cash    = float(w_last.get("CASH", 0.0))

# ============ a/b/c 子仓年化 ============
def _norm(d):
    t = sum(d.values())
    return {k: v / t for k, v in d.items()}

def _cagr(nav_s):
    days = (nav_s.index[-1] - nav_s.index[0]).days
    if days <= 0: return np.nan
    return (nav_s.iloc[-1] / INITIAL_CAPITAL) ** (365.25 / days) - 1.0

def _first_price(code):
    for d in dates:
        p = open_df.at[d, code]
        if pd.notna(p) and p > 0: return p
    return None

def _buy(cash, tv, price):
    lots = int(tv / price / 100)
    if lots <= 0: return 0, cash
    q = lots * 100
    spend = q * price
    fee = _fee(spend)
    if spend + fee > cash:
        lots = int(cash / (price * (1 + FEE_RATE)) / 100)
        if lots <= 0: return 0, cash
        q = lots * 100
        spend = q * price
        fee = _fee(spend)
    return q, cash - spend - fee

def sleeve_buyhold(weights):
    w = _norm(weights); cash = float(INITIAL_CAPITAL); shares = {}
    for code, wi in w.items():
        price = _first_price(code)
        if price is None: shares[code] = 0; continue
        q, cash = _buy(cash, INITIAL_CAPITAL * wi, price); shares[code] = q
    navs = []
    for d in dates:
        v = cash
        for c, q in shares.items():
            cl = close_df.at[d, c]
            if pd.notna(cl): v += q * cl
        navs.append(v)
    return _cagr(pd.Series(navs, index=dates))

def sleeve_state(weights, state_map):
    w = _norm(weights); cash = float(INITIAL_CAPITAL)
    shares = {c: 0 for c in weights}
    for code, wi in w.items():
        price = _first_price(code)
        if price is None: continue
        st_ = state_map.get(code)
        s0 = float(st_.at[dates[0]]) if st_ is not None and pd.notna(st_.at[dates[0]]) else 1.0
        q, cash = _buy(cash, INITIAL_CAPITAL * wi * s0, price); shares[code] = q
    navs = []
    for i, d in enumerate(dates):
        v = cash
        for c, q in shares.items():
            cl = close_df.at[d, c]
            if pd.notna(cl): v += q * cl
        navs.append(v)
        if i == 0: continue
        for code, wi in w.items():
            price = open_df.at[d, code]
            if pd.isna(price) or price <= 0: continue
            st_ = state_map.get(code)
            s = float(st_.at[d]) if st_ is not None and pd.notna(st_.at[d]) else 1.0
            target = wi * s * v
            cur = shares.get(code, 0) * price
            diff = target - cur
            if diff > price * 100:
                lots = int(diff / price / 100); q = lots * 100
                spend = q * price; fee = _fee(spend)
                if spend + fee <= cash:
                    cash -= spend + fee; shares[code] = shares.get(code, 0) + q
            elif diff < -price * 100:
                lots = min(int(-diff / price / 100) * 100, shares.get(code, 0))
                if lots > 0:
                    cash += lots * price - _fee(lots * price); shares[code] -= lots
    return _cagr(pd.Series(navs, index=dates))

def sleeve_select(cat_weights, selection, states):
    cash = float(INITIAL_CAPITAL); shares = {}
    allc = sorted(set(c for pool in STRATEGY4_POOLS.values() for c in pool))
    shares = {c: 0 for c in allc}
    navs = []
    for i, d in enumerate(dates):
        open_row = open_df.loc[d]
        mark = open_row if i == 0 else open_row.where(open_row.notna(), close_df.iloc[i-1])
        nav_open = cash + sum(shares[c] * mark[c] for c in allc if pd.notna(mark[c]))
        tgt = {c: 0.0 for c in allc}
        for cat, pool in STRATEGY4_POOLS.items():
            code = selection.at[d, cat]
            s = float(states.at[d, code])
            tgt[code] = cat_weights[cat] * nav_open * s
        for c in allc:
            price = open_row[c]
            if pd.isna(price): continue
            cur = shares[c] * price
            if cur > tgt[c] + 1e-6:
                lots = int((cur - tgt[c]) / price / 100) * 100
                if lots > 0:
                    cash += lots * price - _fee(lots * price); shares[c] -= lots
        for cat, pool in STRATEGY4_POOLS.items():
            code = selection.at[d, cat]; price = open_row[code]
            if pd.isna(price): continue
            need = tgt[code] - shares[code] * price
            if need > price * 100:
                lots = int(min(need, cash / (1 + FEE_RATE)) / price / 100)
                q = lots * 100
                if q > 0:
                    spend = q * price
                    cash -= spend + _fee(spend); shares[code] += q
        close = close_df.loc[d]
        nav = cash + sum(shares[c] * close[c] for c in allc if pd.notna(close[c]))
        navs.append(nav)
    return _cagr(pd.Series(navs, index=dates))

ones = pd.Series(1.0, index=dates)
fee_last = float(fee_scale.iloc[-1])
gate_last = bool(base_gate[-1])

a_s8 = sleeve_state({"513100": 0.4, "501225": 0.6}, {"513100": ones, "501225": fee_scale})
b_mid_macd = sleeve_select(_norm(STRATEGY4_MID_WEIGHTS), mid_sel, weekly_macd)
c_short_macd = sleeve_select({c: 1.0/len(STRATEGY4_POOLS) for c in STRATEGY4_POOLS}, short_sel, daily_macd)

# ============ 次日仓位 project_target ============
def latest_sel(sel):
    return {cat: sel.at[LAST, cat] for cat in STRATEGY4_POOLS}

def project_target(base_weights, base_scale, mid_state, short_state, sweep_code, sweep_on, nav_):
    sel_mid = latest_sel(mid_sel); sel_short = latest_sel(short_sel)
    tgt = {}
    for code, w in base_weights.items():
        s = base_scale.get(code, 1.0)
        tgt[code] = tgt.get(code, 0.0) + w * s * nav_
    for cat in STRATEGY4_POOLS:
        code = sel_mid[cat]
        st = mid_state.at[LAST, code]
        s = float(st) if pd.notna(st) else 0.0
        tgt[code] = tgt.get(code, 0.0) + STRATEGY4_MID_WEIGHTS[cat] * nav_ * s
    for cat in STRATEGY4_POOLS:
        code = sel_short[cat]
        st = short_state.at[LAST, code]
        s = float(st) if pd.notna(st) else 0.0
        tgt[code] = tgt.get(code, 0.0) + STRATEGY4_SHORT_WEIGHT * nav_ * s
    invested = sum(tgt.values())
    cash = nav_ - invested
    if sweep_code and sweep_on and cash > 0:
        tgt[sweep_code] = tgt.get(sweep_code, 0.0) + cash; cash = 0.0
    w = {c: max(v, 0.0) / nav_ for c, v in tgt.items()}
    w["CASH"] = max(cash, 0.0) / nav_
    return w

s8_next = project_target(
    {"513100": 0.20, "501225": 0.30},
    {"501225": fee_last},
    weekly_macd, daily_macd,
    "513100", gate_last, nav
)

# ============ POS_ROWS 行顺序（严格按用户给的）============
POS_ROWS = [
    ("费半", "501225"), ("日2", "513880"), ("韩半", "513310"), ("纳生", "513290"),
    ("人", None), ("机", "159770"), ("半", "512480"), ("wti", "160723"),
    ("xop", "513350"), ("中油", "561760"), ("xau", "518880"), ("金股", "517520"),
    ("xag", "161226"), ("科50", "515980"), ("纳指", "513100"),
]

def fmt_pct(v):
    if v is None or (isinstance(v, float) and np.isnan(v)): return ""
    return f"{v*100:.2f}%"

def get_pos(d, code):
    if code is None: return ""
    v = d.get(code, 0.0) if hasattr(d, "get") else 0.0
    if v is None or (isinstance(v, float) and pd.isna(v)): v = 0.0
    return fmt_pct(v) if v > 0.001 else ""

# ============ 行值 ============
def c(label):
    s = st
    if label == "平均年化":   return fmt_pct(s["avg_annual_return"])
    if label == "最大回撤":   return fmt_pct(s["max_drawdown"])
    if label == "区间起点":   return f"{dates[0].date()}"
    if label == "区间终点":   return f"{dates[-1].date()}"
    if label == "区间终点次日": return f"{(dates[-1] + pd.Timedelta(days=1)).date()}"
    if label == "共计周期":   return f"{len(dates)} 交易日"
    if label == "期末净值":   return f"{s['final_nav']:,.2f}"
    if label == "CAGR":       return fmt_pct(s["cagr"])
    if label == "年化波动":   return fmt_pct(s["annual_volatility"])
    if label == "平均仓位":
        if r["weights"] is not None and len(r["weights"]):
            ca = float(r["weights"]["CASH"].mean())
            return fmt_pct(1.0 - ca)
        return fmt_pct(s.get("avg_exposure"))
    if label == "平均持仓数":
        if r["weights"] is not None and len(r["weights"]):
            hold = r["weights"].drop(columns=["CASH"], errors="ignore")
            return f"{float((hold > 1e-9).sum(axis=1).mean()):.2f}"
        return f"{s.get('avg_holdings', 0):.2f}"
    if label == "买入次数":   return str(int(s["n_buy"]))
    if label == "卖出次数":   return str(int(s["n_sell"]))
    if label == "累计换手率":
        tr = s.get("turnover_ratio")
        if tr is None and r["weights"] is not None and len(r["weights"]):
            dw = r["weights"].drop(columns=["CASH"], errors="ignore").diff().abs().sum(axis=1)
            tr = float(0.5 * dw.sum())
        return f"{tr:.3f}"
    if label == "单日最佳":   return fmt_pct(s["best_day"])
    if label == "单日最差":   return fmt_pct(s["worst_day"])
    if label == "日胜率":     return fmt_pct(s["positive_day_ratio"])
    if label == "最佳年度":   return fmt_pct(s.get("best_year"))
    if label == "最差年度":   return fmt_pct(s.get("worst_year"))
    if label == "年度胜率":   return fmt_pct(s.get("positive_year_ratio"))

# 期末权重-类别
def cw(label):
    if label == "期末权重-纳指": return fmt_pct(wt_nasdaq)
    if label == "期末权重-a科":  return fmt_pct(wt_tech)
    if label == "期末权重-原油":  return fmt_pct(wt_oil)
    if label == "期末权重-黄金":  return fmt_pct(wt_gold)
    if label == "期末权重-现金":  return fmt_pct(wt_cash)

# 子仓年化
def cs(label):
    if label == "a子长仓年化": return f"年化 {a_s8*100:.2f}%"
    if label == "b子中仓年化": return f"年化 {b_mid_macd*100:.2f}%"
    if label == "c子短仓年化": return f"年化 {c_short_macd*100:.2f}%"

# 期末总仓位 = 1 - 现金
# 次日总仓位 = 1 - 次日现金
wt_total_last = 1.0 - wt_cash
wt_total_next = 1.0 - float(s8_next.get("CASH", 0.0))

# ============ 构建单表 ============
lines = []
lines.append("| 字段 | 策略S8_费半过滤补仓 |")
lines.append("| -------- | ----------- |")
lines.append(f"| 平均年化 | {c('平均年化')} |")
lines.append(f"| 最大回撤 | {c('最大回撤')} |")
lines.append(f"| 区间起点 | {c('区间起点')} |")
lines.append(f"| 区间终点 | {c('区间终点')} |")
lines.append(f"| 区间终点次日 | {c('区间终点次日')} |")
lines.append(f"| 共计周期 | {c('共计周期')} |")
# 净值/CAGR
nav_str = f"{st['final_nav']:,.2f}"
lines.append(f"| 期末净值 | {nav_str} |")
lines.append(f"| 累计收益 | {fmt_pct(st['cumulative_return'])} |")
lines.append(f"| CAGR | {c('CAGR')} |")
lines.append(f"| 年化波动 | {c('年化波动')} |")
# 回撤
lines.append(f"| 回撤起点 | {st['max_drawdown_start']} |")
lines.append(f"| 回撤终点 | {st['max_drawdown_end']} |")
lines.append(f"| 回撤恢复日 | {st.get('max_drawdown_recovery','未恢复')} |")
# Calmar/Sharpe/Sortino
lines.append(f"| Calmar | {st['calmar']:.3f} |")
lines.append(f"| Sharpe | {st['sharpe']:.3f} |")
lines.append(f"| Sortino | {st['sortino']:.3f} |")
# 水下
lines.append(f"| 最长水下 | {st.get('longest_underwater_days',0):.0f} 天 |")
lines.append(f"| 期末仍水下 | {st.get('end_underwater_days',0):.0f} 天 |")
# 仓位/持仓
lines.append(f"| 平均仓位 | {c('平均仓位')} |")
lines.append(f"| 平均现金 | {fmt_pct(float(r['weights']['CASH'].mean()) if r['weights'] is not None else st.get('avg_cash'))} |")
lines.append(f"| 平均持仓数 | {c('平均持仓数')} |")
# 买卖
lines.append(f"| 买入次数 | {c('买入次数')} |")
lines.append(f"| 卖出次数 | {c('卖出次数')} |")
lines.append(f"| 累计换手率 | {c('累计换手率')} |")
# 单日
lines.append(f"| 单日最佳 | {c('单日最佳')} |")
lines.append(f"| 单日最差 | {c('单日最差')} |")
lines.append(f"| 日胜率 | {c('日胜率')} |")
# 年度
lines.append(f"| 最佳年度 | {c('最佳年度')} |")
lines.append(f"| 最差年度 | {c('最差年度')} |")
lines.append(f"| 年度胜率 | {c('年度胜率')} |")
# 期末权重-类别
lines.append(f"| 期末权重-纳指 | {cw('期末权重-纳指')} |")
lines.append(f"| 期末权重-a科 | {cw('期末权重-a科')} |")
lines.append(f"| 期末权重-原油 | {cw('期末权重-原油')} |")
lines.append(f"| 期末权重-黄金 | {cw('期末权重-黄金')} |")
lines.append(f"| 期末权重-现金 | {cw('期末权重-现金')} |")
# 子仓年化
lines.append(f"| a子长仓年化 | {cs('a子长仓年化')} |")
lines.append(f"| b子中仓年化 | {cs('b子中仓年化')} |")
lines.append(f"| c子短仓年化 | {cs('c子短仓年化')} |")
# 期末仓位（按 POS_ROWS）
for nm, code in POS_ROWS:
    lines.append(f"| 期末仓位-{nm} | {get_pos(w_last, code)} |")
lines.append(f"| 期末总仓位 | {fmt_pct(wt_total_last)} |")
# 次日仓位
for nm, code in POS_ROWS:
    lines.append(f"| 次日仓位-{nm} | {get_pos(s8_next, code)} |")
lines.append(f"| 次日总仓位 | {fmt_pct(wt_total_next)} |")

out = "\n".join(lines)
out_path = Path("results/reports/S8_单策略表_20261207.md")
out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_text(out, encoding="utf-8")
print(out)
print(f"\n✅ 已保存 {out_path}")

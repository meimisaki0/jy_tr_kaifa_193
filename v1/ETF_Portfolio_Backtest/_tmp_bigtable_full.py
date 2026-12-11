"""生成完整大表（44 行指标 + 30 行仓位），审计整改后口径。
期末=2026-12-07，次日目标=2026-12-08。
"""
import numpy as np
import pandas as pd
from pathlib import Path

import _tmp_regen_all as RA
from _tmp_search import FEE_RATE, INITIAL_CAPITAL, _fee, rule_signal, BASE, FEE
from config import STRATEGY4_POOLS, STRATEGY4_MID_WEIGHTS, STRATEGY4_SHORT_WEIGHT
from strategy4 import ASSETS as ALLCODES

# ============ 回测结果 ============
results, dates = RA.run_all()
LAST = dates[-1]

(frames, open_df, close_df, dates2, calendar, start,
 daily_state, weekly_state, daily_macd, weekly_macd,
 mid_sel, short_sel) = RA.build_inputs()

NAMES = list(results.keys())

# ============ 子仓年化模拟 ============
def _norm(d):
    t = sum(d.values())
    return {k: v / t for k, v in d.items()}

def _cagr(nav):
    days = (nav.index[-1] - nav.index[0]).days
    if days <= 0:
        return np.nan
    years = days / 365.25
    return (nav.iloc[-1] / INITIAL_CAPITAL) ** (1.0 / years) - 1.0

def _first_price(code):
    for d in dates:
        p = open_df.at[d, code]
        if pd.notna(p) and p > 0:
            return p
    return None

def _buy(cash, tv, price):
    lots = int(tv / price / 100)
    if lots <= 0:
        return 0, cash
    q = lots * 100
    spend = q * price
    fee = _fee(spend)
    if spend + fee > cash:
        lots = int(cash / (price * (1 + FEE_RATE)) / 100)
        if lots <= 0:
            return 0, cash
        q = lots * 100
        spend = q * price
        fee = _fee(spend)
    return q, cash - spend - fee

def sleeve_buyhold(weights):
    w = _norm(weights)
    cash = float(INITIAL_CAPITAL)
    shares = {}
    for code, wi in w.items():
        price = _first_price(code)
        if price is None:
            shares[code] = 0
            continue
        q, cash = _buy(cash, INITIAL_CAPITAL * wi, price)
        shares[code] = q
    navs = []
    for d in dates:
        v = cash
        for c, q in shares.items():
            cl = close_df.at[d, c]
            if pd.notna(cl):
                v += q * cl
        navs.append(v)
    return _cagr(pd.Series(navs, index=dates))

def sleeve_state(weights, state_map):
    w = _norm(weights)
    cash = float(INITIAL_CAPITAL)
    shares = {c: 0 for c in weights}
    for code, wi in w.items():
        price = _first_price(code)
        if price is None:
            continue
        st = state_map.get(code)
        s0 = float(st.at[dates[0]]) if st is not None and pd.notna(st.at[dates[0]]) else 1.0
        q, cash = _buy(cash, INITIAL_CAPITAL * wi * s0, price)
        shares[code] = q
    navs = []
    for i, d in enumerate(dates):
        v = cash
        for c, q in shares.items():
            cl = close_df.at[d, c]
            if pd.notna(cl):
                v += q * cl
        navs.append(v)
        if i == 0:
            continue
        for code, wi in w.items():
            price = open_df.at[d, code]
            if pd.isna(price) or price <= 0:
                continue
            st = state_map.get(code)
            s = float(st.at[d]) if st is not None and pd.notna(st.at[d]) else 1.0
            target = wi * s * v
            cur = shares.get(code, 0) * price
            diff = target - cur
            if diff > price * 100:
                lots = int(diff / price / 100)
                q = lots * 100
                spend = q * price
                fee = _fee(spend)
                if spend + fee <= cash:
                    cash -= spend + fee
                    shares[code] = shares.get(code, 0) + q
            elif diff < -price * 100:
                lots = min(int(-diff / price / 100) * 100, shares.get(code, 0))
                if lots > 0:
                    cash += lots * price - _fee(lots * price)
                    shares[code] -= lots
    return _cagr(pd.Series(navs, index=dates))

def sleeve_select(cat_weights, selection, states):
    cash = float(INITIAL_CAPITAL)
    shares = {c: 0 for c in ALLCODES}
    navs = []
    for i, d in enumerate(dates):
        open_row = open_df.loc[d]
        mark = open_row if i == 0 else open_row.where(open_row.notna(), close_df.iloc[i - 1])
        nav_open = cash + sum(shares[c] * mark[c] for c in ALLCODES if pd.notna(mark[c]))
        tgt = {c: 0.0 for c in ALLCODES}
        for cat, pool in STRATEGY4_POOLS.items():
            code = selection.at[d, cat]
            s = float(states.at[d, code])
            tgt[code] = cat_weights[cat] * nav_open * s
        for c in ALLCODES:
            price = open_row[c]
            if pd.isna(price):
                continue
            cur = shares[c] * price
            if cur > tgt[c] + 1e-6:
                lots = int((cur - tgt[c]) / price / 100) * 100
                if lots > 0:
                    cash += lots * price - _fee(lots * price)
                    shares[c] -= lots
        for cat, pool in STRATEGY4_POOLS.items():
            code = selection.at[d, cat]
            price = open_row[code]
            if pd.isna(price):
                continue
            need = tgt[code] - shares[code] * price
            if need > price * 100:
                lots = int(min(need, cash / (1 + FEE_RATE)) / price / 100)
                q = lots * 100
                if q > 0:
                    spend = q * price
                    cash -= spend + _fee(spend)
                    shares[code] += q
        close = close_df.loc[d]
        nav = cash + sum(shares[c] * close[c] for c in ALLCODES if pd.notna(close[c]))
        navs.append(nav)
    return _cagr(pd.Series(navs, index=dates))

# 月线状态
nas_monthly = daily_state["513100"].resample("ME").last().reindex(dates).ffill()
nas_monthly_m = daily_macd["513100"].resample("ME").last().reindex(dates).ffill()
ones = pd.Series(1.0, index=dates)

fee_scale = rule_signal(frames[FEE]["close"], calendar, dates, ("ma", 32)).astype(float)
base_gate = rule_signal(frames[BASE]["close"], calendar, dates, ("ema", 8, 13)).to_numpy()

print("计算子仓年化中…")
mid_norm = _norm(STRATEGY4_MID_WEIGHTS)
short_norm = {c: 1.0 / len(STRATEGY4_POOLS) for c in STRATEGY4_POOLS}

a_nas = sleeve_buyhold({"513100": 1.0})
a_nas_ema = sleeve_state({"513100": 1.0}, {"513100": nas_monthly})
a_nas_macd = sleeve_state({"513100": 1.0}, {"513100": nas_monthly_m})
a_enh = sleeve_buyhold({"513100": 0.5, "501225": 0.5})
a_s8 = sleeve_state({"513100": 0.4, "501225": 0.6}, {"513100": ones, "501225": fee_scale})

b_s1 = sleeve_buyhold({"515980": 0.15, "160723": 0.05, "518880": 0.10})
b_s2 = sleeve_state({"515980": 0.15, "160723": 0.05, "518880": 0.10},
                    {"515980": weekly_state["515980"], "160723": weekly_state["160723"], "518880": weekly_state["518880"]})
b_s2p = sleeve_state({"515980": 0.15, "160723": 0.05, "518880": 0.10},
                     {"515980": weekly_macd["515980"], "160723": weekly_macd["160723"], "518880": weekly_macd["518880"]})
s3tech = {"513100": 0.20, "501225": 0.15, "515980": 0.15, "160723": 0.05, "518880": 0.10}
b_s3 = sleeve_state(s3tech, {c: weekly_state[c] for c in s3tech})
b_s3p = sleeve_state(s3tech, {c: weekly_macd[c] for c in s3tech})

b_mid_ema = sleeve_select(mid_norm, mid_sel, weekly_state)
c_short_ema = sleeve_select(short_norm, short_sel, daily_state)
b_mid_macd = sleeve_select(mid_norm, mid_sel, weekly_macd)
c_short_macd = sleeve_select(short_norm, short_sel, daily_macd)

SLEEVE = {
    "策略1_70被动": (a_nas, b_s1, None),
    "策略2_70技术": (a_nas_ema, b_s2, None),
    "策略2+_70技术": (a_nas_macd, b_s2p, None),
    "策略3_50半技术": (a_nas, b_s3, None),
    "策略3+_50半技术": (a_nas, b_s3p, None),
    "策略4_50选技术补": (a_nas, b_mid_ema, c_short_ema),
    "策略4+_50选技术补": (a_nas, b_mid_macd, c_short_macd),
    "策略5_50选技术不补": (a_nas, b_mid_ema, c_short_ema),
    "策略5+_50选技术不补": (a_nas, b_mid_macd, c_short_macd),
    "策略6_50选增强技术补": (a_enh, b_mid_ema, c_short_ema),
    "策略6+_50选增强技术补": (a_enh, b_mid_macd, c_short_macd),
    "策略7_50选增强技术不补": (a_enh, b_mid_ema, c_short_ema),
    "策略7+_50选增强技术不补": (a_enh, b_mid_macd, c_short_macd),
    "策略S8_费半过滤补仓": (a_s8, b_mid_macd, c_short_macd),
    "100%纳指中等周期": (None, None, None),
    "100%纳指全周期": (None, None, None),
}
print("子仓年化完成。")

# ============ 次日目标权重 ============
def latest_sel(sel):
    return {cat: sel.at[LAST, cat] for cat in STRATEGY4_POOLS}

def project_target(base_weights, base_scale, mid_state, short_state, sweep_code, sweep_on, nav):
    sel_mid = latest_sel(mid_sel)
    sel_short = latest_sel(short_sel)
    tgt = {}
    for code, w in base_weights.items():
        s = base_scale.get(code, 1.0)
        tgt[code] = tgt.get(code, 0.0) + w * s * nav
    for cat in STRATEGY4_POOLS:
        code = sel_mid[cat]
        st = mid_state.at[LAST, code]
        s = float(st) if pd.notna(st) else 0.0
        tgt[code] = tgt.get(code, 0.0) + STRATEGY4_MID_WEIGHTS[cat] * nav * s
    for cat in STRATEGY4_POOLS:
        code = sel_short[cat]
        st = short_state.at[LAST, code]
        s = float(st) if pd.notna(st) else 0.0
        tgt[code] = tgt.get(code, 0.0) + STRATEGY4_SHORT_WEIGHT * nav * s
    invested = sum(tgt.values())
    cash = nav - invested
    if sweep_code and sweep_on and cash > 0:
        tgt[sweep_code] = tgt.get(sweep_code, 0.0) + cash
        cash = 0.0
    w = {c: max(v, 0.0) / nav for c, v in tgt.items()}
    w["CASH"] = max(cash, 0.0) / nav
    return w

# 每个策略次日目标 dict
fee_last = float(fee_scale.iloc[-1])
gate_last = bool(base_gate[-1])
PROJ_CFG = {
    "策略4_50选技术补": ({"513100": 0.50}, {}, weekly_state, daily_state, "513100", True),
    "策略4+_50选技术补": ({"513100": 0.50}, {}, weekly_macd, daily_macd, "513100", True),
    "策略5_50选技术不补": ({"513100": 0.50}, {}, weekly_state, daily_state, None, False),
    "策略5+_50选技术不补": ({"513100": 0.50}, {}, weekly_macd, daily_macd, None, False),
    "策略6_50选增强技术补": ({"513100": 0.25, "501225": 0.25}, {}, weekly_state, daily_state, "501225", True),
    "策略6+_50选增强技术补": ({"513100": 0.25, "501225": 0.25}, {}, weekly_macd, daily_macd, "501225", True),
    "策略7_50选增强技术不补": ({"513100": 0.25, "501225": 0.25}, {}, weekly_state, daily_state, None, False),
    "策略7+_50选增强技术不补": ({"513100": 0.25, "501225": 0.25}, {}, weekly_macd, daily_macd, None, False),
    "策略S8_费半过滤补仓": ({"513100": 0.20, "501225": 0.30}, {"501225": fee_last}, weekly_macd, daily_macd, "513100", gate_last),
}

NEXT = {}
for name in NAMES:
    r = results[name]
    nav = float(r["nav"].iloc[-1])
    if name in PROJ_CFG:
        bw, bs, ms, ss, sw, son = PROJ_CFG[name]
        NEXT[name] = project_target(bw, bs, ms, ss, sw, son, nav)
    else:
        # S1/S2/S2+/S3/S3+/基准：不额外调仓，次日=期末
        NEXT[name] = r["weights"].iloc[-1].to_dict()

# ============ 指标行 ============
def g(st, *keys, default=None):
    for k in keys:
        if k in st and st[k] is not None and not (isinstance(st[k], float) and np.isnan(st[k])):
            return st[k]
    return default

def pct(v):
    if v is None:
        return "—"
    try:
        if isinstance(v, float) and np.isnan(v):
            return "—"
    except Exception:
        pass
    return f"{v*100:.2f}%"

def fnum(v, d=2):
    if v is None:
        return "—"
    try:
        if isinstance(v, float) and np.isnan(v):
            return "—"
    except Exception:
        pass
    return f"{v:,.{d}f}"

def day(s):
    return s if isinstance(s, str) else str(s)

# 操作说明
OP_A = {
    "策略1_70被动": "70%纳指长持", "策略2_70技术": "70%纳指月线EMA8/13",
    "策略2+_70技术": "70%纳指月线EMA8/13+MACD", "策略3_50半技术": "50%纳指长持",
    "策略3+_50半技术": "50%纳指长持", "策略4_50选技术补": "50%纳指513100长持",
    "策略4+_50选技术补": "50%纳指513100长持", "策略5_50选技术不补": "50%纳指513100长持",
    "策略5+_50选技术不补": "50%纳指513100长持", "策略6_50选增强技术补": "25%纳指513100+25%费半501225长持",
    "策略6+_50选增强技术补": "25%纳指513100+25%费半501225长持", "策略7_50选增强技术不补": "25%纳指513100+25%费半501225长持",
    "策略7+_50选增强技术不补": "25%纳指513100+25%费半501225长持", "策略S8_费半过滤补仓": "20%纳指513100+30%费半501225(MA32过滤)",
    "100%纳指中等周期": "首日开盘100%买入513100并持有，不调仓", "100%纳指全周期": "首日开盘100%买入513100并持有，不调仓",
}
OP_B = {
    "策略1_70被动": "15%科50+5%wti+10%xau长持", "策略2_70技术": "15%科50 5%wti 10%xau周线EMA8/13",
    "策略2+_70技术": "15%科50 5%wti 10%xau周线EMA8/13+MACD", "策略3_50半技术": "20%费半 15%科50 5%wti 10%xau周线EMA8/13",
    "策略3+_50半技术": "20%费半 15%科50 5%wti 10%xau周线EMA8/13+MACD",
}
for n in ["策略4_50选技术补", "策略5_50选技术不补", "策略6_50选增强技术补", "策略7_50选增强技术不补"]:
    OP_B[n] = "40%中线周选股周EMA"
for n in ["策略4+_50选技术补", "策略5+_50选技术不补", "策略6+_50选增强技术补", "策略7+_50选增强技术不补", "策略S8_费半过滤补仓"]:
    OP_B[n] = "40%中线周选股周EMA+MACD"
OP_B["100%纳指中等周期"] = "—"; OP_B["100%纳指全周期"] = "—"

OP_C = {}
for n in ["策略1_70被动", "策略2_70技术", "策略2+_70技术", "策略3_50半技术", "策略3+_50半技术", "100%纳指中等周期", "100%纳指全周期"]:
    OP_C[n] = "—"
for n in ["策略4_50选技术补", "策略5_50选技术不补", "策略6_50选增强技术补", "策略7_50选增强技术不补"]:
    OP_C[n] = "10%短线日选股日EMA"
for n in ["策略4+_50选技术补", "策略5+_50选技术不补", "策略6+_50选增强技术补", "策略7+_50选增强技术不补", "策略S8_费半过滤补仓"]:
    OP_C[n] = "10%短线日选股日EMA+MACD"

OP_NOTE = {
    "策略1_70被动": "—", "策略2_70技术": "空闲仓位不补", "策略2+_70技术": "空闲仓位不补",
    "策略3_50半技术": "空闲仓位不补", "策略3+_50半技术": "空闲仓位不补",
    "策略4_50选技术补": "空闲仓位用513100补", "策略4+_50选技术补": "空闲仓位用513100补",
    "策略5_50选技术不补": "空闲仓位不补", "策略5+_50选技术不补": "空闲仓位不补",
    "策略6_50选增强技术补": "空闲仓位用501225补", "策略6+_50选增强技术补": "空闲仓位用501225补",
    "策略7_50选增强技术不补": "空闲仓位不补", "策略7+_50选增强技术不补": "空闲仓位不补",
    "策略S8_费半过滤补仓": "费半MA32缩放;纳指EMA8/13门控补仓;万1.2免五;100股取整",
    "100%纳指中等周期": "—", "100%纳指全周期": "—",
}

def build_metric_rows():
    rows = {}
    rows["操作方法-a"] = {n: OP_A[n] for n in NAMES}
    rows["操作方法-b"] = {n: OP_B[n] for n in NAMES}
    rows["操作方法-c"] = {n: OP_C[n] for n in NAMES}
    rows["操作方法-备注"] = {n: OP_NOTE[n] for n in NAMES}
    rows["区间起点"] = {}
    rows["区间终点"] = {}
    rows["共计周期"] = {}
    rows["期末净值"] = {}
    rows["累计收益"] = {}
    rows["CAGR"] = {}
    rows["平均年化"] = {}
    rows["年化波动"] = {}
    rows["最大回撤"] = {}
    rows["回撤起点"] = {}
    rows["回撤终点"] = {}
    rows["回撤恢复日"] = {}
    rows["Calmar"] = {}
    rows["Sharpe"] = {}
    rows["Sortino"] = {}
    rows["最长水下"] = {}
    rows["期末仍水下"] = {}
    rows["平均仓位"] = {}
    rows["平均现金"] = {}
    rows["平均持仓数"] = {}
    rows["买入次数"] = {}
    rows["卖出次数"] = {}
    rows["累计换手率"] = {}
    rows["单日最佳"] = {}
    rows["单日最差"] = {}
    rows["日胜率"] = {}
    rows["最佳年度"] = {}
    rows["最差年度"] = {}
    rows["年度胜率"] = {}
    rows["期末权重-纳指"] = {}
    rows["期末权重-科技"] = {}
    rows["期末权重-原油"] = {}
    rows["期末权重-黄金"] = {}
    rows["期末权重-现金"] = {}
    rows["a子仓年化"] = {}
    rows["b子仓年化"] = {}
    rows["c子仓年化"] = {}

    NASDAQ_CODES = {"513100"}
    TECH_CODES = {"501225", "513880", "513310", "513290", "159770", "512480", "515980"}
    OIL_CODES = {"160723", "513350", "561760"}
    GOLD_CODES = {"518880", "517520", "161226"}

    for n in NAMES:
        r = results[n]
        st = r["stats"]
        wdf = r.get("weights")
        rows["区间起点"][n] = day(g(st, "start_date"))
        rows["区间终点"][n] = day(g(st, "end_date"))
        rows["共计周期"][n] = f"{g(st, 'trading_days')} 交易日"
        rows["期末净值"][n] = fnum(g(st, "final_capital", "final_nav"))
        rows["累计收益"][n] = pct(g(st, "cumulative_return"))
        rows["CAGR"][n] = pct(g(st, "cagr"))
        rows["平均年化"][n] = pct(g(st, "avg_annual_return"))
        rows["年化波动"][n] = pct(g(st, "annual_volatility"))
        rows["最大回撤"][n] = pct(g(st, "max_drawdown"))
        rows["回撤起点"][n] = day(g(st, "max_drawdown_start"))
        rows["回撤终点"][n] = day(g(st, "max_drawdown_end"))
        rows["回撤恢复日"][n] = day(g(st, "max_drawdown_recovery"))
        rows["Calmar"][n] = fnum(g(st, "calmar"), 3)
        rows["Sharpe"][n] = fnum(g(st, "sharpe"), 3)
        rows["Sortino"][n] = fnum(g(st, "sortino"), 3)
        rows["最长水下"][n] = f"{g(st, 'longest_underwater_days', default=0):.0f} 天"
        rows["期末仍水下"][n] = f"{g(st, 'end_underwater_days', default=0):.0f} 天"

        # 用真实 weights 覆盖平均仓位/现金/持仓
        if wdf is not None and len(wdf):
            cash_avg = float(wdf["CASH"].mean()) if "CASH" in wdf.columns else 0.0
            rows["平均仓位"][n] = pct(1.0 - cash_avg)
            rows["平均现金"][n] = pct(cash_avg)
            hold = wdf.drop(columns=["CASH"], errors="ignore")
            rows["平均持仓数"][n] = fnum(float((hold > 1e-9).sum(axis=1).mean()), 2)
        else:
            rows["平均仓位"][n] = pct(g(st, "avg_exposure"))
            rows["平均现金"][n] = pct(g(st, "avg_cash"))
            rows["平均持仓数"][n] = fnum(g(st, "avg_holdings"), 2)

        rows["买入次数"][n] = str(int(g(st, "n_buy", default=0)))
        rows["卖出次数"][n] = str(int(g(st, "n_sell", default=0)))
        tr = g(st, "turnover_ratio")
        if tr is None and wdf is not None and len(wdf):
            dw = wdf.drop(columns=["CASH"], errors="ignore").diff().abs().sum(axis=1)
            tr = float(0.5 * dw.sum())
        rows["累计换手率"][n] = fnum(tr, 3)
        rows["单日最佳"][n] = pct(g(st, "best_day"))
        rows["单日最差"][n] = pct(g(st, "worst_day"))
        rows["日胜率"][n] = pct(g(st, "positive_day_ratio"))
        rows["最佳年度"][n] = pct(g(st, "best_year"))
        rows["最差年度"][n] = pct(g(st, "worst_year"))
        rows["年度胜率"][n] = pct(g(st, "positive_year_ratio"))

        w = wdf.iloc[-1] if (wdf is not None and len(wdf)) else pd.Series(dtype=float)
        def wsum(codes):
            return sum(float(w.get(c, 0.0)) for c in codes if c in w.index and pd.notna(w.get(c)))
        rows["期末权重-纳指"][n] = pct(wsum(NASDAQ_CODES))
        rows["期末权重-科技"][n] = pct(wsum(TECH_CODES))
        rows["期末权重-原油"][n] = pct(wsum(OIL_CODES))
        rows["期末权重-黄金"][n] = pct(wsum(GOLD_CODES))
        rows["期末权重-现金"][n] = pct(float(w.get("CASH", 0.0)) if "CASH" in w.index else 0.0)

        a, b, c = SLEEVE[n]
        rows["a子仓年化"][n] = ("年化 " + pct(a)) if a is not None else "—"
        rows["b子仓年化"][n] = ("年化 " + pct(b)) if b is not None else "—"
        rows["c子仓年化"][n] = ("年化 " + pct(c)) if c is not None else "—"
    return rows

metrics = build_metric_rows()

# ============ 仓位表 ============
POS_ROWS = [
    ("费半", "501225"), ("日2", "513880"), ("韩半", "513310"), ("纳生", "513290"),
    ("人", None), ("机", "159770"), ("半", "512480"), ("wti", "160723"),
    ("xop", "513350"), ("中油", "561760"), ("xau", "518880"), ("金股", "517520"),
    ("xag", "161226"), ("科50", "515980"), ("纳指", "513100"),
]

def getw(name, code, nextday):
    d = NEXT[name] if nextday else results[name]["weights"].iloc[-1]
    if code is None:
        return ""
    v = d.get(code, 0.0) if hasattr(d, "get") else 0.0
    if v is None or (isinstance(v, float) and pd.isna(v)):
        v = 0.0
    return f"{v*100:.2f}%" if v > 0.001 else ""

# ============ 拼 Markdown ============
def mdrow(label, cells):
    return "| " + label + " | " + " | ".join(str(x) for x in cells) + " |"

lines = []
lines.append("| 字段 | " + " | ".join(NAMES) + " |")
lines.append("|" + "---|" * (len(NAMES) + 1))
for label in metrics:
    lines.append(mdrow(label, [metrics[label][n] for n in NAMES]))

# 空行 + 仓位表
lines.append("")
lines.append("| | " + " | ".join(NAMES) + " |")
lines.append("|" + "---|" * (len(NAMES) + 1))
for nm, code in POS_ROWS:
    lines.append(mdrow("期末仓位-" + nm, [getw(n, code, False) for n in NAMES]))
for nm, code in POS_ROWS:
    lines.append(mdrow("次日仓位-" + nm, [getw(n, code, True) for n in NAMES]))

out = "\n".join(lines)
out_path = Path("results/reports/大表_完整_20261207.md")
out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_text(out, encoding="utf-8")
print(out)
print(f"\n✅ 已保存 {out_path}")

# 验证权重和
print("\n=== 次日目标权重和（含CASH）===")
for n in NAMES:
    print(f"  {n}: {sum(NEXT[n].values())*100:.2f}%")

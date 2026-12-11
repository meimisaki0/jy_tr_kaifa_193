"""生成完整大表（严格单表格式，无空行无第二个表头）。

严格按照用户上传的参考文件格式：
- 一个表头、一个分隔线
- 没有空行、没有第二个表头
- S8-4 作为新列追加在最后
"""
import numpy as np
import pandas as pd
from pathlib import Path

import _tmp_regen_all as RA
from _tmp_search import FEE_RATE, INITIAL_CAPITAL, _fee, rule_signal, BASE, FEE
from _tmp_s8_4 import simulate_general_with_freeze
from config import STRATEGY4_POOLS, STRATEGY4_MID_WEIGHTS, STRATEGY4_SHORT_WEIGHT
from strategy4 import ASSETS as ALLCODES

# ============ 回测 ============
results, dates = RA.run_all()

(frames, open_df, close_df, dates2, calendar, start,
 daily_state, weekly_state, daily_macd, weekly_macd,
 mid_sel, short_sel) = RA.build_inputs()

fee_scale = rule_signal(frames[FEE]["close"], calendar, dates, ("ma", 32)).astype(float)
base_gate = rule_signal(frames[BASE]["close"], calendar, dates, ("ema", 8, 13)).to_numpy()

# 同时跑三个阈值：月内回撤 4% / 6% / 8%
FREEZE_CONFIGS = [
    ("策略S8-4_月4熔断", -0.04),
    ("策略S8-6_月6熔断", -0.06),
    ("策略S8-8_月8熔断", -0.08),
]
for tag, thr in FREEZE_CONFIGS:
    results[tag] = simulate_general_with_freeze(
        open_df, close_df, dates, mid_sel, short_sel,
        daily_macd, weekly_macd,
        tag, {BASE: 0.20, FEE: 0.30},
        base_scales={FEE: fee_scale.to_numpy()}, sweep_code=BASE, sweep_gate=base_gate,
        monthly_mdd_threshold=thr,
    )

LAST = dates[-1]

# ============ 列顺序（严格按参考文件第一行 + S8-4/6/8 追加）============
NAMES = [
    "策略1_70被动", "策略2_70技术", "策略2+_70技术",
    "策略3_50半技术", "策略3+_50半技术",
    "策略4_50选技术补", "策略4+_50选技术补",
    "策略5_50选技术不补", "策略5+_50选技术不补",
    "策略6_50选增强技术补", "策略6+_50选增强技术补",
    "策略7_50选增强技术不补", "策略7+_50选增强技术不补",
    "策略S8_费半过滤补仓",
    "100%纳指中等周期", "100%纳指全周期",
    "策略S8-4_月4熔断", "策略S8-6_月6熔断", "策略S8-8_月8熔断",
]

# ============ 子仓年化（同之前）============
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

ones = pd.Series(1.0, index=dates)
nas_monthly = daily_state["513100"].resample("ME").last().reindex(dates).ffill()
nas_monthly_m = daily_macd["513100"].resample("ME").last().reindex(dates).ffill()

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
    "策略S8-4_月4熔断": (a_s8, b_mid_macd, c_short_macd),
    "策略S8-6_月6熔断": (a_s8, b_mid_macd, c_short_macd),
    "策略S8-8_月8熔断": (a_s8, b_mid_macd, c_short_macd),
}

# ============ 次日目标 ============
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
    "策略S8-4_月4熔断": ({"513100": 0.20, "501225": 0.30}, {"501225": fee_last}, weekly_macd, daily_macd, "513100", gate_last),
    "策略S8-6_月6熔断": ({"513100": 0.20, "501225": 0.30}, {"501225": fee_last}, weekly_macd, daily_macd, "513100", gate_last),
    "策略S8-8_月8熔断": ({"513100": 0.20, "501225": 0.30}, {"501225": fee_last}, weekly_macd, daily_macd, "513100", gate_last),
}

NEXT = {}
for name in NAMES:
    r = results[name]
    nav = float(r["nav"].iloc[-1])
    if name in PROJ_CFG:
        bw, bs, ms, ss, sw, son = PROJ_CFG[name]
        NEXT[name] = project_target(bw, bs, ms, ss, sw, son, nav)
    else:
        NEXT[name] = r["weights"].iloc[-1].to_dict()

# ============ 操作说明（完整无重复）============
def _op_dict():
    D = {}
    # --- 操作方法-a ---
    D[("操作方法-a", "策略1_70被动")] = "70%纳指长持"
    D[("操作方法-a", "策略2_70技术")] = "70%纳指月线EMA8/13"
    D[("操作方法-a", "策略2+_70技术")] = "70%纳指月线EMA8/13+MACD"
    D[("操作方法-a", "策略3_50半技术")] = "50%纳指长持"
    D[("操作方法-a", "策略3+_50半技术")] = "50%纳指长持"
    D[("操作方法-a", "策略4_50选技术补")] = "50%纳指513100长持"
    D[("操作方法-a", "策略4+_50选技术补")] = "50%纳指513100长持"
    D[("操作方法-a", "策略5_50选技术不补")] = "50%纳指513100长持"
    D[("操作方法-a", "策略5+_50选技术不补")] = "50%纳指513100长持"
    D[("操作方法-a", "策略6_50选增强技术补")] = "25%纳指513100+25%费半501225长持"
    D[("操作方法-a", "策略6+_50选增强技术补")] = "25%纳指513100+25%费半501225长持"
    D[("操作方法-a", "策略7_50选增强技术不补")] = "25%纳指513100+25%费半501225长持"
    D[("操作方法-a", "策略7+_50选增强技术不补")] = "25%纳指513100+25%费半501225长持"
    D[("操作方法-a", "策略S8_费半过滤补仓")] = "20%纳指513100+30%费半501225(MA32过滤)"
    D[("操作方法-a", "100%纳指中等周期")] = "首日开盘100%买入513100并持有，不调仓"
    D[("操作方法-a", "100%纳指全周期")] = "首日开盘100%买入513100并持有，不调仓"
    D[("操作方法-a", "策略S8-4_月4熔断")] = "20%纳指513100+30%费半501225(MA32过滤)"
    D[("操作方法-a", "策略S8-6_月6熔断")] = "20%纳指513100+30%费半501225(MA32过滤)"
    D[("操作方法-a", "策略S8-8_月8熔断")] = "20%纳指513100+30%费半501225(MA32过滤)"
    # --- 操作方法-b ---
    D[("操作方法-b", "策略1_70被动")] = "15%科50+5%wti+10%xau长持"
    D[("操作方法-b", "策略2_70技术")] = "15%科50 5%wti 10%xau周线EMA8/13"
    D[("操作方法-b", "策略2+_70技术")] = "15%科50 5%wti 10%xau周线EMA8/13+MACD"
    D[("操作方法-b", "策略3_50半技术")] = "20%费半 15%科50 5%wti 10%xau周线EMA8/13"
    D[("操作方法-b", "策略3+_50半技术")] = "20%费半 15%科50 5%wti 10%xau周线EMA8/13+MACD"
    D[("操作方法-b", "策略4_50选技术补")] = "40%中线周选股周EMA"
    D[("操作方法-b", "策略4+_50选技术补")] = "40%中线周选股周EMA+MACD"
    D[("操作方法-b", "策略5_50选技术不补")] = "40%中线周选股周EMA"
    D[("操作方法-b", "策略5+_50选技术不补")] = "40%中线周选股周EMA+MACD"
    D[("操作方法-b", "策略6_50选增强技术补")] = "40%中线周选股周EMA"
    D[("操作方法-b", "策略6+_50选增强技术补")] = "40%中线周选股周EMA+MACD"
    D[("操作方法-b", "策略7_50选增强技术不补")] = "40%中线周选股周EMA"
    D[("操作方法-b", "策略7+_50选增强技术不补")] = "40%中线周选股周EMA+MACD"
    D[("操作方法-b", "策略S8_费半过滤补仓")] = "40%中线周选股周EMA+MACD"
    D[("操作方法-b", "100%纳指中等周期")] = "—"
    D[("操作方法-b", "100%纳指全周期")] = "—"
    D[("操作方法-b", "策略S8-4_月4熔断")] = "40%中线周选股周EMA+MACD"
    D[("操作方法-b", "策略S8-6_月6熔断")] = "40%中线周选股周EMA+MACD"
    D[("操作方法-b", "策略S8-8_月8熔断")] = "40%中线周选股周EMA+MACD"
    # --- 操作方法-c ---
    no_c = {"策略1_70被动", "策略2_70技术", "策略2+_70技术",
            "策略3_50半技术", "策略3+_50半技术",
            "100%纳指中等周期", "100%纳指全周期"}
    for n in no_c:
        D[("操作方法-c", n)] = "—"
    for n in ["策略4_50选技术补", "策略5_50选技术不补",
              "策略6_50选增强技术补", "策略7_50选增强技术不补"]:
        D[("操作方法-c", n)] = "10%短线日选股日EMA"
    for n in ["策略4+_50选技术补", "策略5+_50选技术不补",
              "策略6+_50选增强技术补", "策略7+_50选增强技术不补",
              "策略S8_费半过滤补仓",
              "策略S8-4_月4熔断", "策略S8-6_月6熔断", "策略S8-8_月8熔断"]:
        D[("操作方法-c", n)] = "10%短线日选股日EMA+MACD"
    # --- 操作方法-备注 ---
    D[("操作方法-备注", "策略1_70被动")] = "—"
    D[("操作方法-备注", "策略2_70技术")] = "空闲仓位不补"
    D[("操作方法-备注", "策略2+_70技术")] = "空闲仓位不补"
    D[("操作方法-备注", "策略3_50半技术")] = "空闲仓位不补"
    D[("操作方法-备注", "策略3+_50半技术")] = "空闲仓位不补"
    D[("操作方法-备注", "策略4_50选技术补")] = "空闲仓位用513100补"
    D[("操作方法-备注", "策略4+_50选技术补")] = "空闲仓位用513100补"
    D[("操作方法-备注", "策略5_50选技术不补")] = "空闲仓位不补"
    D[("操作方法-备注", "策略5+_50选技术不补")] = "空闲仓位不补"
    D[("操作方法-备注", "策略6_50选增强技术补")] = "空闲仓位用501225补"
    D[("操作方法-备注", "策略6+_50选增强技术补")] = "空闲仓位用501225补"
    D[("操作方法-备注", "策略7_50选增强技术不补")] = "空闲仓位不补"
    D[("操作方法-备注", "策略7+_50选增强技术不补")] = "空闲仓位不补"
    D[("操作方法-备注", "策略S8_费半过滤补仓")] = "费半MA32缩放;纳指EMA8/13门控补仓;万1.2免五;100股取整"
    D[("操作方法-备注", "100%纳指中等周期")] = "—"
    D[("操作方法-备注", "100%纳指全周期")] = "—"
    D[("操作方法-备注", "策略S8-4_月4熔断")] = "同S8+月内最大回撤≥4%清仓至下月恢复;万1.2免五;100股取整"
    D[("操作方法-备注", "策略S8-6_月6熔断")] = "同S8+月内最大回撤≥6%清仓至下月恢复;万1.2免五;100股取整"
    D[("操作方法-备注", "策略S8-8_月8熔断")] = "同S8+月内最大回撤≥8%清仓至下月恢复;万1.2免五;100股取整"
    return D

OP = _op_dict()
del _op_dict

# ============ 工具函数 ============
def g(st, *keys, default=None):
    for k in keys:
        if k in st and st[k] is not None and not (isinstance(st[k], float) and np.isnan(st[k])):
            return st[k]
    return default

def pct(v):
    if v is None: return "—"
    try:
        if isinstance(v, float) and np.isnan(v): return "—"
    except Exception: pass
    return f"{v*100:.2f}%"

def fnum(v, d=2):
    if v is None: return "—"
    try:
        if isinstance(v, float) and np.isnan(v): return "—"
    except Exception: pass
    return f"{v:,.{d}f}"

def day(s):
    return s if isinstance(s, str) else str(s)

# ============ 资产类别 ============
NASDAQ_CODES = {"513100"}
TECH_CODES = {"501225", "513880", "513310", "513290", "159770", "512480", "515980"}
OIL_CODES = {"160723", "513350", "561760"}
GOLD_CODES = {"518880", "517520", "161226"}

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

# ============ 行顺序（严格按参考文件第一列顺序）============
ROW_LABELS = [
    # --- 最前面两个指标 ---
    "平均年化", "最大回撤",
    # --- 操作方法 ---
    "操作方法-a", "操作方法-b", "操作方法-c", "操作方法-备注",
    # --- 区间 ---
    "区间起点", "区间终点", "共计周期",
    # --- 净值收益 ---
    "期末净值", "累计收益", "CAGR", "年化波动",
    # --- 回撤 ---
    "回撤起点", "回撤终点", "回撤恢复日",
    # --- 风险调整 ---
    "Calmar", "Sharpe", "Sortino",
    # --- 水下 ---
    "最长水下", "期末仍水下",
    # --- 仓位 ---
    "平均仓位", "平均现金", "平均持仓数",
    # --- 交易 ---
    "买入次数", "卖出次数", "累计换手率",
    # --- 日度 ---
    "单日最佳", "单日最差", "日胜率",
    # --- 年度 ---
    "最佳年度", "最差年度", "年度胜率",
    # --- 期末权重-类别 ---
    "期末权重-纳指", "期末权重-科技", "期末权重-原油", "期末权重-黄金", "期末权重-现金",
    # --- 子仓年化 ---
    "a子仓年化", "b子仓年化", "c子仓年化",
    # --- 期末仓位 ---
]
# 追加期末仓位
for nm, _ in POS_ROWS:
    ROW_LABELS.append(f"期末仓位-{nm}")
# 追次日仓位
for nm, _ in POS_ROWS:
    ROW_LABELS.append(f"次日仓位-{nm}")

# ============ 构建单元格值 ============
def build_cell(label, name):
    r = results[name]
    st = r["stats"]
    wdf = r.get("weights")

    # 操作方法
    if label.startswith("操作方法"):
        return OP.get((label, name), "—")

    # 期末权重-类别
    if label.startswith("期末权重-"):
        w = wdf.iloc[-1] if (wdf is not None and len(wdf)) else pd.Series(dtype=float)
        map_codes = {
            "期末权重-纳指": NASDAQ_CODES,
            "期末权重-科技": TECH_CODES,
            "期末权重-原油": OIL_CODES,
            "期末权重-黄金": GOLD_CODES,
        }
        if label == "期末权重-现金":
            return pct(float(w.get("CASH", 0.0)) if "CASH" in w.index else 0.0)
        codes = map_codes.get(label, set())
        s = sum(float(w.get(c, 0.0)) for c in codes if c in w.index and pd.notna(w.get(c)))
        return pct(s)

    # 子仓年化
    if label in ("a子仓年化", "b子仓年化", "c子仓年化"):
        idx = {"a子仓年化": 0, "b子仓年化": 1, "c子仓年化": 2}[label]
        a = SLEEVE[name][idx]
        return ("年化 " + pct(a)) if a is not None else "—"

    # 期末仓位 / 次日仓位
    if label.startswith("期末仓位-") or label.startswith("次日仓位-"):
        nextday = label.startswith("次日仓位-")
        nm = label.split("-", 1)[1]
        code = dict(POS_ROWS).get(nm)
        return getw(name, code, nextday)

    # 下面全是 stats 指标
    if name == "100%纳指全周期":
        if label == "区间起点": return day(g(st, "start_date"))
        if label == "区间终点": return day(g(st, "end_date"))
        if label == "共计周期": return f"{g(st, 'trading_days')} 交易日"
    else:
        if label == "区间起点": return f"{dates[0].date()}"
        if label == "区间终点": return f"{dates[-1].date()}"
        if label == "共计周期": return f"{len(dates)} 交易日"

    if label == "期末净值": return fnum(g(st, "final_capital", "final_nav"))
    if label == "累计收益": return pct(g(st, "cumulative_return"))
    if label == "CAGR": return pct(g(st, "cagr"))
    if label == "平均年化": return pct(g(st, "avg_annual_return"))
    if label == "年化波动": return pct(g(st, "annual_volatility"))
    if label == "最大回撤": return pct(g(st, "max_drawdown"))
    if label == "回撤起点": return day(g(st, "max_drawdown_start"))
    if label == "回撤终点": return day(g(st, "max_drawdown_end"))
    if label == "回撤恢复日": return day(g(st, "max_drawdown_recovery"))
    if label == "Calmar": return fnum(g(st, "calmar"), 3)
    if label == "Sharpe": return fnum(g(st, "sharpe"), 3)
    if label == "Sortino": return fnum(g(st, "sortino"), 3)
    if label == "最长水下": return f"{g(st, 'longest_underwater_days', default=0):.0f} 天"
    if label == "期末仍水下": return f"{g(st, 'end_underwater_days', default=0):.0f} 天"

    if label == "平均仓位":
        if wdf is not None and len(wdf):
            ca = float(wdf["CASH"].mean()) if "CASH" in wdf.columns else 0.0
            return pct(1.0 - ca)
        return pct(g(st, "avg_exposure"))
    if label == "平均现金":
        if wdf is not None and len(wdf):
            ca = float(wdf["CASH"].mean()) if "CASH" in wdf.columns else 0.0
            return pct(ca)
        return pct(g(st, "avg_cash"))
    if label == "平均持仓数":
        if wdf is not None and len(wdf):
            hold = wdf.drop(columns=["CASH"], errors="ignore")
            return fnum(float((hold > 1e-9).sum(axis=1).mean()), 2)
        return fnum(g(st, "avg_holdings"), 2)

    if label == "买入次数": return str(int(g(st, "n_buy", default=0)))
    if label == "卖出次数": return str(int(g(st, "n_sell", default=0)))
    if label == "累计换手率":
        tr = g(st, "turnover_ratio")
        if tr is None and wdf is not None and len(wdf):
            dw = wdf.drop(columns=["CASH"], errors="ignore").diff().abs().sum(axis=1)
            tr = float(0.5 * dw.sum())
        return fnum(tr, 3)
    if label == "单日最佳": return pct(g(st, "best_day"))
    if label == "单日最差": return pct(g(st, "worst_day"))
    if label == "日胜率": return pct(g(st, "positive_day_ratio"))
    if label == "最佳年度":
        by = g(st, "best_year")
        return pct(by) if by is not None and pd.notna(by) else "—"
    if label == "最差年度":
        wy = g(st, "worst_year")
        return pct(wy) if wy is not None and pd.notna(wy) else "—"
    if label == "年度胜率":
        pyr = g(st, "positive_year_ratio")
        return pct(pyr) if pyr is not None and pd.notna(pyr) else "—"

    return "—"

# ============ 拼 Markdown（严格单表，无空行无第二表头）============
lines = []
# 第一行：表头
lines.append("| 字段 | " + " | ".join(NAMES) + " |")
# 第二行：分隔线
lines.append("| -------- | " + " | ".join("---------------------" for _ in NAMES) + " |")
# 数据行（按 ROW_LABELS 顺序）
for label in ROW_LABELS:
    cells = [build_cell(label, name) for name in NAMES]
    lines.append("| " + label + " | " + " | ".join(str(x) for x in cells) + " |")

out = "\n".join(lines)
out_path = Path("results/reports/大表_合并_20261207.md")
out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_text(out, encoding="utf-8")
print(out)
print(f"\n✅ 已保存 {out_path}")

# ============ 对比 ============
s8 = results["策略S8_费半过滤补仓"]["stats"]
s84 = results["策略S8-4_月4熔断"]["stats"]
print("\n" + "="*80)
print("S8 vs S8-4 关键指标对比")
print("="*80)
print(f"{'指标':<16s} {'S8':>12s} {'S8-4':>12s} {'变化':>12s}")
print("-"*52)
print(f"{'平均年化':<16s} {s8['avg_annual_return']*100:>11.2f}% {s84['avg_annual_return']*100:>11.2f}% {(s84['avg_annual_return']-s8['avg_annual_return'])*100:>+11.2f}pp")
print(f"{'CAGR':<16s} {s8['cagr']*100:>11.2f}% {s84['cagr']*100:>11.2f}% {(s84['cagr']-s8['cagr'])*100:>+11.2f}pp")
print(f"{'最大回撤':<16s} {s8['max_drawdown']*100:>11.2f}% {s84['max_drawdown']*100:>11.2f}% {(s84['max_drawdown']-s8['max_drawdown'])*100:>+11.2f}pp")
print(f"{'Sharpe':<16s} {s8['sharpe']:>12.3f} {s84['sharpe']:>12.3f} {s84['sharpe']-s8['sharpe']:>+12.3f}")
print(f"{'Calmar':<16s} {s8['calmar']:>12.3f} {s84['calmar']:>12.3f} {s84['calmar']-s8['calmar']:>+12.3f}")
print(f"{'Sortino':<16s} {s8['sortino']:>12.3f} {s84['sortino']:>12.3f} {s84['sortino']-s8['sortino']:>+12.3f}")
print(f"{'期末净值':<16s} {s8['final_nav']:>12,.0f} {s84['final_nav']:>12,.0f} {s84['final_nav']-s8['final_nav']:>+12,.0f}")

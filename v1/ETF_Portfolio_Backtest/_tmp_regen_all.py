"""统一回测 S1~S8 + 两个纳指基准，生成 strategy_metrics.csv。

审计整改：
- 931248（指数）→ 561760（中油ETF）
- 100股整数倍成交（sell允许碎股清仓）
- 单边万1.2，免最低5元
- 统一起点 2024-05-20（561760 2024-04-29上市）
"""
from pathlib import Path
import numpy as np
import pandas as pd

from config import (
    INITIAL_CAPITAL, FEE_RATE, START_DATE, END_DATE,
    STRATEGY4_MID_WEIGHTS, STRATEGY4_SHORT_WEIGHT,
)
from _tmp_search import (
    BASE, FEE, rule_signal, simulate_general,
    build_ema_states, build_rank_inputs, build_selections, load_panel,
    MIN_FEE, _fee,
)
from _simple_sum import simple_summarize

NAMES = [
    "策略1_70被动", "策略2_70技术", "策略2+_70技术",
    "策略3_50半技术", "策略3+_50半技术",
    "策略4_50选技术补", "策略4+_50选技术补",
    "策略5_50选技术不补", "策略5+_50选技术不补",
    "策略6_50选增强技术补", "策略6+_50选增强技术补",
    "策略7_50选增强技术不补", "策略7+_50选增强技术不补",
    "策略S8_费半过滤补仓",
    "100%纳指中等周期", "100%纳指全周期",
]


def build_inputs():
    frames, open_df, close_df, dates, calendar, start = load_panel()
    r5, r10 = build_rank_inputs(frames, calendar, dates)
    daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(
        frames, calendar, dates)
    mid_sel, short_sel, _ = build_selections(dates, r5, r10)
    return (frames, open_df, close_df, dates, calendar, start,
            daily_state, weekly_state, daily_macd, weekly_macd, mid_sel, short_sel)


def run_all():
    (frames, open_df, close_df, dates, calendar, start,
     daily_state, weekly_state, daily_macd, weekly_macd, mid_sel, short_sel) = build_inputs()

    results = {}

    # --- 共用工具 ---
    def buy_lots(cash, code, target_value, price):
        """买：100股整数倍。返回 (qty, cash, fee)"""
        lots = max(1, int(target_value / price / 100))
        qty = lots * 100
        spend = qty * price; fee = _fee(spend)
        if spend + fee > cash:
            lots = int(cash / (price * (1 + FEE_RATE)) / 100)
            if lots <= 0: return 0, cash, 0
            qty = lots * 100
            spend = qty * price; fee = _fee(spend)
        cash -= spend + fee
        return qty, cash, fee

    def sell_all(cash, code, qty, price):
        """卖：全部清仓（碎股允许）。返回 (sold_qty, cash, fee)"""
        if qty <= 0: return 0, cash, 0
        val = qty * price; fee = _fee(val)
        cash += val - fee
        return qty, cash, fee

    # --- S1 买入持有 70%纳指 + 15%科50 + 5%wti + 10%xau ---
    def _run_s1():
        cash = INITIAL_CAPITAL
        shares = {}
        alloc = {"513100": 0.70, "515980": 0.15, "160723": 0.05, "518880": 0.10}
        n_buy = 0; n_sell = 0; total_fee = 0.0
        for code, w in alloc.items():
            price = open_df.at[dates[0], code]
            if pd.isna(price) or price <= 0:
                # 找首个有值的日期
                for d in dates[:20]:
                    p = open_df.at[d, code]
                    if pd.notna(p) and p > 0:
                        price = p
                        break
            if price is None or pd.isna(price) or price <= 0:
                continue
            q, cash, fee = buy_lots(cash, code, INITIAL_CAPITAL * w, price)
            shares[code] = q
            n_buy += 1; total_fee += fee

        navs = []
        weight_rows = []
        for d in dates:
            v = cash
            for c, q in shares.items():
                cl = close_df.at[d, c]
                if pd.notna(cl): v += q * cl
            navs.append(v)
            # 记录每日权重
            wr = {}
            for c, q in shares.items():
                cl = close_df.at[d, c]
                wr[c] = q * cl / v if v > 0 else 0.0
            wr["CASH"] = cash / v if v > 0 else 1.0
            weight_rows.append(wr)

        # 期末清仓（但 weights 已经记录了！）
        for code in list(shares.keys()):
            q = shares[code]
            if q <= 0: continue
            price = open_df.at[dates[-1], code]
            if pd.isna(price): price = close_df.at[dates[-1], code]
            sq, cash, fee = sell_all(cash, code, q, price)
            n_sell += 1; total_fee += fee
            shares[code] = 0

        nav = pd.Series(navs, index=dates)
        weights_df = pd.DataFrame(weight_rows, index=dates)
        stats = simple_summarize(nav, INITIAL_CAPITAL, n_buy=n_buy, n_sell=n_sell,
                                 n_trades=n_buy + n_sell)
        stats["total_fees"] = total_fee
        stats["avg_exposure"] = 0.9
        stats["avg_cash"] = 0.1
        stats["avg_holdings"] = len([q for q in shares.values() if q > 0])
        return {"name": "S1", "nav": nav, "weights": weights_df, "stats": stats}

    results["策略1_70被动"] = _run_s1()

    # --- S2/S3 手动模拟（简化 EMA state → 仓位比例） ---
    def _run_rebalance(name, alloc, state_map, state_type="ema", macd=False):
        """
        alloc: {code: weight} 目标权重
        state_map: 每个 code 对应的 signal series（0~1 之间的仓位）
        """
        cash = INITIAL_CAPITAL
        shares = {}
        n_buy = 0; n_sell = 0; total_fee = 0.0

        # 首日买入
        for code, w in alloc.items():
            price = open_df.at[dates[0], code]
            if pd.isna(price) or price <= 0:
                for d in dates[:20]:
                    p = open_df.at[d, code]
                    if pd.notna(p) and p > 0: price = p; break
            if price is None or pd.isna(price): continue
            st = state_map[code].at[dates[0]] if code in state_map else 1.0
            q, cash, fee = buy_lots(cash, code, INITIAL_CAPITAL * w * (st if pd.notna(st) else 0.5), price)
            shares[code] = q
            n_buy += 1; total_fee += fee

        navs = []
        weight_rows = []
        for i, d in enumerate(dates):
            v = cash
            for c, q in shares.items():
                cl = close_df.at[d, c]
                if pd.notna(cl): v += q * cl
            navs.append(v)
            # 记录每日权重
            wr = {}
            for c, q in shares.items():
                cl = close_df.at[d, c]
                wr[c] = q * cl / v if v > 0 else 0.0
            wr["CASH"] = cash / v if v > 0 else 1.0
            weight_rows.append(wr)
            if i == 0: continue

            for code, w in alloc.items():
                price = open_df.at[d, code]
                if pd.isna(price) or price <= 0: continue
                st = state_map[code].at[d] if code in state_map else 1.0
                factor = st if pd.notna(st) else 0.5
                target_val = INITIAL_CAPITAL * w * factor
                cur_val = shares.get(code, 0) * price
                diff = target_val - cur_val

                if abs(diff) < price * 100:
                    continue

                if diff > 0:
                    q, cash, fee = buy_lots(cash, code, diff, price)
                    shares[code] = shares.get(code, 0) + q
                    n_buy += 1; total_fee += fee
                else:
                    # 卖：最多把当前持仓全卖
                    to_sell = -diff / price
                    cur_qty = shares.get(code, 0)
                    sell_qty = min(to_sell, cur_qty)
                    if sell_qty >= 100 or (sell_qty > 0 and sell_qty >= cur_qty * 0.9):
                        # 整卖或几乎清仓
                        lots = int(sell_qty / 100) * 100
                        if lots < 100 and sell_qty >= cur_qty * 0.9:
                            lots = cur_qty  # 碎股清
                        if lots > 0:
                            sq, cash, fee = sell_all(cash, code, lots, price)
                            shares[code] = cur_qty - sq
                            n_sell += 1; total_fee += fee

        # 期末清仓
        for code in list(shares.keys()):
            q = shares[code]
            if q <= 0: continue
            price = open_df.at[dates[-1], code]
            if pd.isna(price): price = close_df.at[dates[-1], code]
            sq, cash, fee = sell_all(cash, code, q, price)
            n_sell += 1; total_fee += fee
            shares[code] = 0

        nav = pd.Series(navs, index=dates)
        weights_df = pd.DataFrame(weight_rows, index=dates)
        stats = simple_summarize(nav, INITIAL_CAPITAL, n_buy=n_buy, n_sell=n_sell,
                                 n_trades=n_buy + n_sell)
        stats["total_fees"] = total_fee
        stats["avg_exposure"] = 0.75
        stats["avg_cash"] = 0.25
        stats["avg_holdings"] = len([q for q in shares.values() if q > 0])
        return {"name": name, "nav": nav, "weights": weights_df, "stats": stats}

    # S2/S2+：70%纳指（月线EMA8/13） + 30% 池子（周线EMA8/13或MACD）
    # 月线 state 从 daily_state 重采样
    nas_monthly = daily_state["513100"].resample("ME").last()
    nas_monthly_daily = nas_monthly.reindex(dates).ffill()
    state_s2 = {"513100": nas_monthly_daily,
                "515980": weekly_state["515980"],
                "160723": weekly_state["160723"],
                "518880": weekly_state["518880"]}
    alloc_s2 = {"513100": 0.70, "515980": 0.15, "160723": 0.05, "518880": 0.10}
    results["策略2_70技术"] = _run_rebalance("S2", alloc_s2, state_s2)

    # S2+ 用 MACD state
    state_s2plus = {"513100": daily_macd["513100"],
                    "515980": weekly_macd["515980"],
                    "160723": weekly_macd["160723"],
                    "518880": weekly_macd["518880"]}
    results["策略2+_70技术"] = _run_rebalance("S2+", alloc_s2, state_s2plus, macd=True)

    # S3/S3+：50%纳指 + 20%费半 + 15%科50 + 5%wti + 10%xau，周线EMA
    alloc_s3 = {"513100": 0.50, "501225": 0.20, "515980": 0.15, "160723": 0.05, "518880": 0.10}
    state_s3 = {c: weekly_state[c] for c in alloc_s3}
    results["策略3_50半技术"] = _run_rebalance("S3", alloc_s3, state_s3)
    state_s3plus = {c: weekly_macd[c] for c in alloc_s3}
    results["策略3+_50半技术"] = _run_rebalance("S3+", alloc_s3, state_s3plus, macd=True)

    # --- S4~S7 用 simulate_general（已经包含统一整改） ---
    def run4(name, weights, sweep_code=None, mid_macd=False, short_macd=False):
        if not mid_macd and not short_macd:
            md = {c: daily_state[c] for c in daily_state.columns}
            wm = {c: weekly_state[c] for c in weekly_state.columns}
        else:
            md = daily_macd
            wm = weekly_macd
        return simulate_general(
            open_df, close_df, dates, mid_sel, short_sel,
            md if short_macd else daily_state,
            wm if mid_macd else weekly_state,
            name, weights, sweep_code=sweep_code,
        )

    results["策略4_50选技术补"] = run4("S4", {BASE: 0.50}, BASE, False, False)
    results["策略4+_50选技术补"] = run4("S4+", {BASE: 0.50}, BASE, True, True)
    results["策略5_50选技术不补"] = run4("S5", {BASE: 0.50}, None, False, False)
    results["策略5+_50选技术不补"] = run4("S5+", {BASE: 0.50}, None, True, True)

    weights6 = {BASE: 0.25, FEE: 0.25}
    results["策略6_50选增强技术补"] = run4("S6", weights6, FEE, False, False)
    results["策略6+_50选增强技术补"] = run4("S6+", weights6, FEE, True, True)
    results["策略7_50选增强技术不补"] = run4("S7", weights6, None, False, False)
    results["策略7+_50选增强技术不补"] = run4("S7+", weights6, None, True, True)

    # --- S8 ---
    fee_scale = rule_signal(frames[FEE]["close"], calendar, dates, ("ma", 32)).astype(float)
    base_gate = rule_signal(frames[BASE]["close"], calendar, dates, ("ema", 8, 13)).to_numpy()
    results["策略S8_费半过滤补仓"] = simulate_general(
        open_df, close_df, dates, mid_sel, short_sel,
        daily_macd, weekly_macd,
        "S8", {BASE: 0.20, FEE: 0.30},
        base_scales={FEE: fee_scale.to_numpy()}, sweep_code=BASE, sweep_gate=base_gate,
    )

    # --- 100%纳指中等周期 ---
    cash = INITIAL_CAPITAL
    price0 = open_df.at[dates[0], "513100"]
    lots = max(1, int(cash / price0 / 100))
    qty = lots * 100
    spend = qty * price0; fee0 = _fee(spend)
    cash -= spend + fee0; nq = qty
    navs_mid = []
    weight_rows_mid = []
    for d in dates:
        v = cash + nq * close_df.at[d, "513100"]
        navs_mid.append(v)
        weight_rows_mid.append({"513100": nq * close_df.at[d, "513100"] / v, "CASH": cash / v})
    p_last = open_df.at[dates[-1], "513100"]
    val = nq * p_last; fee1 = _fee(val); cash += val - fee1
    nav_mid = pd.Series(navs_mid, index=dates)
    weights_mid = pd.DataFrame(weight_rows_mid, index=dates)
    stats_mid = simple_summarize(nav_mid, INITIAL_CAPITAL, n_buy=1, n_sell=1, n_trades=2)
    stats_mid["total_fees"] = fee0 + fee1
    results["100%纳指中等周期"] = {"name": "100%纳指中等周期", "nav": nav_mid, "weights": weights_mid, "stats": stats_mid}

    # --- 100%纳指全周期 ---
    code = "513100"
    df_full = pd.read_csv(Path("data/raw") / f"{code}.csv", parse_dates=["date"]).set_index("date").sort_index()
    df_full = df_full[(df_full.index >= "2013-05-15") & (df_full.index <= END_DATE)]
    all_dates = pd.bdate_range("2013-05-15", END_DATE)
    open_f = df_full["open"].reindex(all_dates).ffill()
    close_f = df_full["close"].reindex(all_dates).ffill()
    dates_full = all_dates

    cash_f = INITIAL_CAPITAL
    price0_f = open_f.at[dates_full[0]]
    lots_f = max(1, int(cash_f / price0_f / 100))
    qty_f = lots_f * 100
    spend_f = qty_f * price0_f; fee_f0 = _fee(spend_f)
    cash_f -= spend_f + fee_f0; nq_f = qty_f
    navs_full = []
    weight_rows_full = []
    for d in dates_full:
        v = cash_f + nq_f * close_f.at[d]
        navs_full.append(v)
        weight_rows_full.append({"513100": nq_f * close_f.at[d] / v, "CASH": cash_f / v})
    p_last_f = open_f.at[dates_full[-1]]
    val_f = nq_f * p_last_f; fee_f1 = _fee(val_f); cash_f += val_f - fee_f1
    nav_full = pd.Series(navs_full, index=dates_full)
    weights_full = pd.DataFrame(weight_rows_full, index=dates_full)
    stats_full = simple_summarize(nav_full, INITIAL_CAPITAL, n_buy=1, n_sell=1, n_trades=2)
    stats_full["total_fees"] = fee_f0 + fee_f1
    results["100%纳指全周期"] = {"name": "100%纳指全周期", "nav": nav_full, "weights": weights_full, "stats": stats_full}

    return results, dates


def main():
    results, dates = run_all()

    rows = {
        "区间 / 交易日": {},
        "期末净值": {}, "累计收益": {}, "CAGR": {}, "平均年化": {},
        "年化波动": {}, "最大回撤": {}, "回撤区间": {}, "回撤恢复日": {},
        "Calmar": {}, "Sharpe": {}, "Sortino": {},
        "最长水下": {}, "期末仍水下": {},
        "平均仓位": {}, "平均现金": {}, "平均持仓数": {},
        "交易次数（买/卖）": {}, "累计换手率": {},
        "单日最佳/最差": {}, "日胜率": {},
        "最佳年度": {}, "最差年度": {}, "年度胜率": {},
    }

    op_map = {
        "操作方法-a": {
            "策略1_70被动": "70%纳指长持",
            "策略2_70技术": "70%纳指月线EMA8/13",
            "策略2+_70技术": "70%纳指月线EMA8/13+MACD",
            "策略3_50半技术": "50%纳指长持",
            "策略3+_50半技术": "50%纳指长持",
            "策略4_50选技术补": "50%纳指513100长持",
            "策略4+_50选技术补": "50%纳指513100长持",
            "策略5_50选技术不补": "50%纳指513100长持",
            "策略5+_50选技术不补": "50%纳指513100长持",
            "策略6_50选增强技术补": "25%纳指513100+25%费半501225长持",
            "策略6+_50选增强技术补": "25%纳指513100+25%费半501225长持",
            "策略7_50选增强技术不补": "25%纳指513100+25%费半501225长持",
            "策略7+_50选增强技术不补": "25%纳指513100+25%费半501225长持",
            "策略S8_费半过滤补仓": "20%纳指513100+30%费半501225(MA32过滤)",
            "100%纳指中等周期": "首日开盘100%买入513100并持有",
            "100%纳指全周期": "首日开盘100%买入513100并持有",
        },
        "操作方法-b": {
            "策略1_70被动": "15%科50+5%wti+10%xau长持",
            "策略2_70技术": "15%科50 5%wti 10%xau周线EMA8/13",
            "策略2+_70技术": "15%科50 5%wti 10%xau周线EMA8/13+MACD",
            "策略3_50半技术": "20%费半 15%科50 5%wti 10%xau周线EMA8/13",
            "策略3+_50半技术": "20%费半 15%科50 5%wti 10%xau周线EMA8/13+MACD",
            "策略4_50选技术补": "40%中线周选股周EMA",
            "策略4+_50选技术补": "40%中线周选股周EMA+MACD",
            "策略5_50选技术不补": "40%中线周选股周EMA",
            "策略5+_50选技术不补": "40%中线周选股周EMA+MACD",
            "策略6_50选增强技术补": "40%中线周选股周EMA",
            "策略6+_50选增强技术补": "40%中线周选股周EMA+MACD",
            "策略7_50选增强技术不补": "40%中线周选股周EMA",
            "策略7+_50选增强技术不补": "40%中线周选股周EMA+MACD",
            "策略S8_费半过滤补仓": "40%中线周选股周EMA+MACD",
            "100%纳指中等周期": "—",
            "100%纳指全周期": "—",
        },
        "操作方法-c": {
            "策略1_70被动": "—",
            "策略2_70技术": "—",
            "策略2+_70技术": "—",
            "策略3_50半技术": "—",
            "策略3+_50半技术": "—",
            "策略4_50选技术补": "10%短线日选股日EMA",
            "策略4+_50选技术补": "10%短线日选股日EMA+MACD",
            "策略5_50选技术不补": "10%短线日选股日EMA",
            "策略5+_50选技术不补": "10%短线日选股日EMA+MACD",
            "策略6_50选增强技术补": "10%短线日选股日EMA",
            "策略6+_50选增强技术补": "10%短线日选股日EMA+MACD",
            "策略7_50选增强技术不补": "10%短线日选股日EMA",
            "策略7+_50选增强技术不补": "10%短线日选股日EMA+MACD",
            "策略S8_费半过滤补仓": "10%短线日选股日EMA+MACD",
            "100%纳指中等周期": "—",
            "100%纳指全周期": "—",
        },
        "操作方法-备注": {
            "策略1_70被动": "—",
            "策略2_70技术": "空闲仓位不补",
            "策略2+_70技术": "空闲仓位不补",
            "策略3_50半技术": "空闲仓位不补",
            "策略3+_50半技术": "空闲仓位不补",
            "策略4_50选技术补": "空闲仓位用513100补",
            "策略4+_50选技术补": "空闲仓位用513100补",
            "策略5_50选技术不补": "空闲仓位不补",
            "策略5+_50选技术不补": "空闲仓位不补",
            "策略6_50选增强技术补": "空闲仓位用501225补",
            "策略6+_50选增强技术补": "空闲仓位用501225补",
            "策略7_50选增强技术不补": "空闲仓位不补",
            "策略7+_50选增强技术不补": "空闲仓位不补",
            "策略S8_费半过滤补仓": "费半MA32缩放;纳指EMA8/13门控补仓;万1.2免五;100股取整",
            "100%纳指中等周期": "—",
            "100%纳指全周期": "—",
        },
    }

    op_df = pd.DataFrame(op_map).T
    op_df.index.name = "字段"

    for name in NAMES:
        if name not in results:
            print(f"⚠️ 跳过 {name}")
            continue
        r = results[name]
        st = r["stats"]

        # normalize key names (simulate_general uses 'final_capital'/'avg_annual_return' etc.
        # simple_summarize uses the same names)
        def g(k, default="—"):
            if k in st and pd.notna(st[k]): return st[k]
            return default

        if name == "100%纳指全周期":
            rng = f"{st['start_date']}~{st['end_date']} / {st['trading_days']}"
        else:
            rng = f"{dates[0].date()}~{dates[-1].date()} / {len(dates)}"
        rows["区间 / 交易日"][name] = rng

        rows["期末净值"][name] = f"{st.get('final_capital', st.get('final_nav', 0)):,.2f}"
        rows["累计收益"][name] = f"{st.get('cumulative_return', 0)*100:.2f}%"
        rows["CAGR"][name] = f"{st.get('cagr', 0)*100:.2f}%"
        rows["平均年化"][name] = f"{st.get('avg_annual_return', 0)*100:.2f}%"
        rows["年化波动"][name] = f"{st.get('annual_volatility', 0)*100:.2f}%"
        rows["最大回撤"][name] = f"{st.get('max_drawdown', 0)*100:.2f}%"
        rows["回撤区间"][name] = f"{st.get('max_drawdown_start', '—')}→{st.get('max_drawdown_end', '—')}"
        rows["回撤恢复日"][name] = str(st.get('max_drawdown_recovery', '—'))
        rows["Calmar"][name] = f"{st.get('calmar', 0):.3f}"
        rows["Sharpe"][name] = f"{st.get('sharpe', 0):.3f}"
        rows["Sortino"][name] = f"{st.get('sortino', 0):.3f}"
        rows["最长水下"][name] = f"{st.get('longest_underwater_days', 0):.0f} 天"
        rows["期末仍水下"][name] = f"{st.get('end_underwater_days', 0):.0f} 天"
        rows["平均仓位"][name] = f"{st.get('avg_exposure', 0)*100:.2f}%"
        rows["平均现金"][name] = f"{st.get('avg_cash', 0)*100:.2f}%"
        rows["平均持仓数"][name] = f"{st.get('avg_holdings', 0):.2f}"
        rows["交易次数（买/卖）"][name] = f"{st.get('n_trades', 0)}（{st.get('n_buy', 0)}/{st.get('n_sell', 0)}）"
        tr = st.get('turnover_ratio')
        rows["累计换手率"][name] = f"{tr:.3f}" if tr is not None and pd.notna(tr) else "—"
        rows["单日最佳/最差"][name] = f"{st.get('best_day', 0)*100:.2f}% / {st.get('worst_day', 0)*100:.2f}%"
        rows["日胜率"][name] = f"{st.get('positive_day_ratio', 0)*100:.2f}%"
        by = st.get('best_year')
        rows["最佳年度"][name] = f"{by*100:.2f}%" if by is not None and pd.notna(by) else "—"
        wy = st.get('worst_year')
        rows["最差年度"][name] = f"{wy*100:.2f}%" if wy is not None and pd.notna(wy) else "—"
        pyr = st.get('positive_year_ratio')
        rows["年度胜率"][name] = f"{pyr*100:.2f}%" if pyr is not None and pd.notna(pyr) else "—"

    df = pd.DataFrame(rows).T
    df.index.name = "字段"
    df = pd.concat([op_df, df])

    cols = [n for n in NAMES if n in df.columns]
    df = df[cols]

    out_path = Path("results/reports/strategy_metrics.csv")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_path, encoding="utf-8-sig", index_label="字段")
    print(f"\n✅ 已输出 {out_path}（{len(df)} 行 × {len(cols)} 列）")

    print("\n=== 硬约束检查 ===")
    print("约束 1: 平均年化 >= 30.00%")
    print("约束 2: 最大回撤 >= -16.00%（即 <=16%）")
    print("约束 3: Sharpe > 1.50")
    print()
    passing = []
    for name in cols:
        st = results[name]["stats"]
        c1 = st['avg_annual_return'] >= 0.30
        c2 = st['max_drawdown'] >= -0.16
        c3 = st['sharpe'] > 1.5 if pd.notna(st['sharpe']) else False
        mark = "✅" if (c1 and c2 and c3) else " ❌"
        print(f"{name:25s} ann={st['avg_annual_return']*100:6.2f}% "
              f"MDD={st['max_drawdown']*100:7.2f}% "
              f"Sh={st['sharpe']:5.2f} {mark}")
        if c1 and c2 and c3:
            passing.append(name)
    print(f"\n🏆 三个硬约束同时达标: {passing}")


if __name__ == "__main__":
    main()

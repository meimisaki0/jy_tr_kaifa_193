from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import _tmp_search as ts
from _tmp_search import BASE, FEE, build_ema_states, build_rank_inputs, build_selections, load_panel, rule_signal, simulate_general
from config import INITIAL_CAPITAL
from metrics import SUMMARY_FIELDS

NAMES = {
    '513100': '纳指', '501225': '费半', '513880': '日2', '513310': '韩半',
    '513290': '纳生', '515980': '人', '159770': '机', '512480': '半',
    '160723': 'wti', '513350': 'xop', '931248': '中油', '518880': 'xau',
    '517520': '金股', '161226': 'xag', 'CASH': '现金',
}
SLEEVE_NAMES = {'BASE': '底仓', 'MID': '中线', 'SHORT': '短线', 'SWEEP': '补仓', 'BASE_SCALE': '底仓调仓'}

frames, open_df, close_df, dates, calendar, start = load_panel()
r5, r10 = build_rank_inputs(frames, calendar, dates)
daily_state, weekly_state, daily_macd, weekly_macd = build_ema_states(frames, calendar, dates)
mid_sel, short_sel, _ = build_selections(dates, r5, r10)

fee_scale = rule_signal(frames[FEE]['close'], calendar, dates, ('ma', 32)).astype(float)
base_gate = rule_signal(frames[BASE]['close'], calendar, dates, ('ema', 8, 13))


def run_s8(rate: float):
    old = ts.FEE_RATE
    ts.FEE_RATE = rate
    try:
        return simulate_general(
            open_df, close_df, dates, mid_sel, short_sel, daily_macd, weekly_macd,
            f'S8_fee{rate}', {BASE: 0.20, FEE: 0.30},
            base_scales={FEE: fee_scale.to_numpy()},
            sweep_code=BASE, sweep_gate=base_gate.to_numpy(),
        )
    finally:
        ts.FEE_RATE = old


RATE = 0.00012  # 万1.2，免五
res = run_s8(RATE)
st = res['stats']
tr = res['trades'].copy().reset_index(drop=True)
nav = res['nav']

# ---------- 逐笔现金流 + FIFO 已实现盈亏 ----------
tr['date'] = pd.to_datetime(tr['date'])
tr = tr.sort_values(['date'], kind='stable').reset_index(drop=True)
cash = float(INITIAL_CAPITAL)
lots = defaultdict(deque)
realized = defaultdict(float)
buy_cost = defaultdict(float)
sell_value = defaultdict(float)
cash_after = []
realized_trade = []

for _, row in tr.iterrows():
    key = (row['sleeve'], row['asset'])
    sh = float(row['shares'])
    val = float(row['value'])
    fee = float(row['fee'])
    if row['side'] == 'BUY':
        cash -= val + fee
        lots[key].append([sh, (val + fee) / sh if sh else 0.0])
        buy_cost[key] += val + fee
        pnl = 0.0
    else:
        cash += val - fee
        sell_value[key] += val - fee
        remain = sh
        cost = 0.0
        while remain > 1e-9 and lots[key]:
            lot = lots[key][0]
            take = min(remain, lot[0])
            cost += take * lot[1]
            lot[0] -= take
            remain -= take
            if lot[0] <= 1e-9:
                lots[key].popleft()
        pnl = (val - fee) - cost
        realized[key] += pnl
    cash_after.append(cash)
    realized_trade.append(pnl)

tr['cash_after'] = cash_after
tr['realized_pnl'] = realized_trade
tr['asset_name'] = tr['asset'].map(NAMES).fillna(tr['asset'])
tr['sleeve_name'] = tr['sleeve'].map(SLEEVE_NAMES).fillna(tr['sleeve'])
tr['nav_close'] = tr['date'].map(nav)
tr['weight_after'] = np.nan

# ---------- 期末未实现 ----------
final_close = close_df.loc[dates[-1]]
unrealized = defaultdict(float)
open_lots = defaultdict(float)
for key, q in lots.items():
    sh = sum(x[0] for x in q)
    cost = sum(x[0] * x[1] for x in q)
    open_lots[key] = sh
    if sh > 1e-9:
        unrealized[key] = sh * float(final_close[key[1]]) - cost

# ---------- 标的 / 层级汇总 ----------
asset_rows = []
for code in sorted(set(tr['asset'])):
    keys = [k for k in set(list(realized) + list(unrealized) + list(buy_cost)) if k[1] == code]
    rp = sum(realized[k] for k in keys)
    up = sum(unrealized[k] for k in keys)
    bc = sum(buy_cost[k] for k in keys)
    asset_rows.append({
        '代码': code, '简称': NAMES.get(code, code),
        '买入金额': bc, '已实现盈亏': rp, '未实现盈亏': up,
        '总盈亏': rp + up, '总盈亏/买入金额': (rp + up) / bc if bc else np.nan,
        '期末持股数': sum(open_lots[k] for k in keys),
    })
asset_df = pd.DataFrame(asset_rows).sort_values('总盈亏', ascending=False)

sleeve_rows = []
for sl in ['BASE', 'MID', 'SHORT', 'SWEEP']:
    keys = [k for k in set(list(realized) + list(unrealized) + list(buy_cost)) if k[0] == sl]
    if not keys:
        continue
    rp = sum(realized[k] for k in keys)
    up = sum(unrealized[k] for k in keys)
    bc = sum(buy_cost[k] for k in keys)
    sleeve_rows.append({
        '层级': SLEEVE_NAMES.get(sl, sl),
        '买入金额': bc, '已实现盈亏': rp, '未实现盈亏': up,
        '总盈亏': rp + up, '总盈亏/买入金额': (rp + up) / bc if bc else np.nan,
    })
sleeve_df = pd.DataFrame(sleeve_rows).sort_values('总盈亏', ascending=False)

# ---------- 年度收益 ----------
year_end = nav.resample('YE').last()
prev = year_end.shift(1)
prev.iloc[0] = INITIAL_CAPITAL
yearly = pd.DataFrame({
    '年度': [d.year for d in year_end.index],
    '年度收益': (year_end / prev - 1.0).values,
    '年末净值': year_end.values,
})

# ---------- 费用敏感性 ----------
fee_rows = []
for rate in [0.0, 0.00012, 0.0003, 0.0005, 0.001, 0.002, 0.003]:
    r = run_s8(rate)
    s = r['stats']
    fee_rows.append({
        '单边费率': rate,
        '平均年化': s['avg_annual_return'],
        'CAGR': s['cagr'],
        '最大回撤': s['max_drawdown'],
        'Calmar': s['calmar'],
        'Sharpe': s['sharpe'],
        'Sortino': s['sortino'],
        '交易次数': s['n_trades'],
    })
fee_df = pd.DataFrame(fee_rows)

# ---------- 汇总 ----------
summary_rows = [
    ('区间', f"{st['start_date']} ~ {st['end_date']}"),
    ('费用口径', '万1.2，免五（单边0.012%，无最低佣金）'),
    ('交易日', st['trading_days']),
    ('初始资金', INITIAL_CAPITAL),
    ('期末净值', float(nav.iloc[-1])),
    ('累计收益', float(nav.iloc[-1] / INITIAL_CAPITAL - 1)),
    ('平均年化', st['avg_annual_return']),
    ('CAGR', st['cagr']),
    ('最大回撤', st['max_drawdown']),
    ('Calmar', st['calmar']),
    ('Sharpe', st['sharpe']),
    ('Sortino', st['sortino']),
    ('年化波动', st['annual_volatility']),
    ('交易次数', st['n_trades']),
    ('买入次数', st['n_buy']),
    ('卖出次数', st['n_sell']),
    ('平均仓位', st['avg_exposure']),
    ('平均现金', 1 - st['avg_exposure']),
    ('累计费用', float(tr['fee'].sum())),
    ('已实现盈亏合计', sum(realized.values())),
    ('未实现盈亏合计', sum(unrealized.values())),
    ('盈亏合计', sum(realized.values()) + sum(unrealized.values())),
    ('对账差额', sum(realized.values()) + sum(unrealized.values()) - (float(nav.iloc[-1]) - INITIAL_CAPITAL)),
]
summary_df = pd.DataFrame(summary_rows, columns=['项目', '数值'])

# ---------- 交割单 ----------
ledger_cols = ['date', 'sleeve_name', 'category', 'asset', 'asset_name', 'side', 'price', 'shares', 'value', 'fee', 'cash_after', 'realized_pnl', 'nav_close']
ledger = tr[ledger_cols].copy()
ledger.columns = ['日期', '层级', '类别', '代码', '简称', '方向', '成交价', '成交数量', '成交金额', '费用', '成交后现金', '本笔已实现盈亏', '当日收盘净值']
ledger.insert(0, '序号', range(1, len(ledger) + 1))

# ---------- 写 Excel ----------
out = Path('S8交割单.xlsx')
with pd.ExcelWriter(out, engine='openpyxl') as writer:
    summary_df.to_excel(writer, sheet_name='汇总', index=False)
    yearly.to_excel(writer, sheet_name='年度收益', index=False)
    fee_df.to_excel(writer, sheet_name='费用敏感性', index=False)
    asset_df.to_excel(writer, sheet_name='标的盈亏', index=False)
    sleeve_df.to_excel(writer, sheet_name='层级盈亏', index=False)
    ledger.to_excel(writer, sheet_name='交割单', index=False)
    pd.DataFrame({'日期': nav.index, '净值': nav.values}).to_excel(writer, sheet_name='每日净值', index=False)

    wb = writer.book
    head_fill = PatternFill('solid', fgColor='1F4E78')
    head_font = Font(color='FFFFFF', bold=True)
    for ws in wb.worksheets:
        for cell in ws[1]:
            cell.fill = head_fill
            cell.font = head_font
            cell.alignment = Alignment(horizontal='center', vertical='center')
        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = ws.dimensions
        for col in ws.columns:
            width = max(len(str(c.value)) if c.value is not None else 0 for c in col)
            ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(10, width + 2), 22)
        if ws.title in ('汇总', '年度收益', '费用敏感性', '标的盈亏', '层级盈亏'):
            for row in ws.iter_rows(min_row=2):
                for cell in row:
                    if isinstance(cell.value, float):
                        cell.number_format = '0.00%' if abs(cell.value) < 10 else '#,##0.00'

print(f"rows={len(ledger)}  nav_end={nav.iloc[-1]:.2f}  total_pnl={sum(realized.values())+sum(unrealized.values()):.2f}")
print(summary_df.to_string(index=False))
print('\n年度收益')
print(yearly.to_string(index=False))
print('\n费用敏感性')
print(fee_df.to_string(index=False))
print('\n标的盈亏（前10）')
print(asset_df.head(10).to_string(index=False))
print('\n层级盈亏')
print(sleeve_df.to_string(index=False))
print(f'\n已写入 {out.resolve()}')

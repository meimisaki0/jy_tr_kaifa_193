"""直接读 strategy_metrics.csv 拼 Markdown 大表，输出完整版本。"""
import pandas as pd, re

df = pd.read_csv('results/reports/strategy_metrics.csv').set_index('字段')
cols = list(df.columns)
print(f"列数={len(cols)} 行={len(df.index)}")
print(f"行标签: {list(df.index)}")

def row(label, vals): return '| ' + label + ' | ' + ' | '.join(str(v) for v in vals) + ' |'

lines = []
lines.append('| 字段 | ' + ' | '.join(cols) + ' |')
lines.append('|' + '---|' * (len(cols) + 1))

# 操作方法 rows
for op in ["操作方法-a", "操作方法-b", "操作方法-c", "操作方法-备注"]:
    vals = [df.at[op, c] if op in df.index and c in df.columns else "" for c in cols]
    lines.append(row(op, vals))

# 区间
vals = [str(df.at["区间 / 交易日", c]) for c in cols]
starts, ends, days = [], [], []
for s in vals:
    a, rest = s.split('~')
    e, d = rest.split(' / ')
    starts.append(a.strip()); ends.append(e.strip())
    days.append(d.strip() + ' 个交易日')
lines.append(row('区间起点', starts))
lines.append(row('区间终点', ends))
lines.append(row('共计周期', days))

# numeric rows - 回撤区间拆行
rows_order = [
    ("期末净值", False), ("累计收益", False), ("CAGR", True), ("平均年化", True),
    ("年化波动", False), ("最大回撤", True),
    ("回撤区间", None),  # 特殊处理
    ("回撤恢复日", False),
    ("Calmar", True), ("Sharpe", True), ("Sortino", True),
    ("最长水下", False), ("期末仍水下", False),
    ("平均仓位", False), ("平均现金", False), ("平均持仓数", False),
    ("交易次数（买/卖）", None),  # 特殊处理
    ("累计换手率", False),
    ("单日最佳/最差", None),  # 特殊处理
    ("日胜率", False),
    ("最佳年度", True), ("最差年度", False), ("年度胜率", False),
]

for label, special in rows_order:
    if label not in df.index:
        continue
    vals = [str(df.at[label, c]) for c in cols]

    if label == "回撤区间":
        starts, ends = [], []
        for v in vals:
            if '→' in v:
                a, b = v.split('→', 1)
                starts.append(a.strip()); ends.append(b.strip())
            else:
                starts.append(v); ends.append(v)
        lines.append(row('回撤起点', starts))
        lines.append(row('回撤终点', ends))
    elif label == "交易次数（买/卖）":
        buys, sells = [], []
        for v in vals:
            m = re.search(r'（(\d+)/(\d+)）', v)
            if m:
                buys.append(m.group(1)); sells.append(m.group(2))
            else:
                buys.append(v); sells.append(v)
        lines.append(row('买入次数', buys))
        lines.append(row('卖出次数', sells))
    elif label == "单日最佳/最差":
        bests, worsts = [], []
        for v in vals:
            if ' / ' in v:
                a, b = v.split(' / ', 1)
                bests.append(a.strip()); worsts.append(b.strip())
            else:
                bests.append(v); worsts.append(v)
        lines.append(row('单日最佳', bests))
        lines.append(row('单日最差', worsts))
    else:
        lines.append(row(label, vals))

print('\n'.join(lines[:5]))
print(f'\n共 {len(lines)} 行，输出到 _tmp_final_table.md')
with open('_tmp_final_table.md', 'w', encoding='utf-8') as f:
    f.write('\n'.join(lines))

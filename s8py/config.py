"""ETF_Portfolio_Backtest 全局配置（第一阶段：基准组合，不做参数寻优/择时）。"""
import os

ASSETS = {"NASDAQ": "513100", "TECH": "515000", "ENERGY": "159930", "GOLD": "518880"}

WEIGHTS = {"NASDAQ": 0.70, "TECH": 0.15, "ENERGY": 0.05, "GOLD": 0.10}

START_DATE = "20240520"  # 561760 2024-04-29上市，统一起点
# 期末日期；日常更新用 s8_daily.py 通过 S8_END_DATE 环境变量覆盖
END_DATE = os.environ.get("S8_END_DATE", "20261207")

INITIAL_CAPITAL = 100000

FEE_RATE = 0.00012  # 单边万1.2（免最低5元）

# ===== 第二阶段：三套 EMA 策略 =====
STRATEGY_ASSETS = {"NASDAQ": "513100", "TECH": "588000", "OIL": "160723", "GOLD": "518880"}

STRATEGY_WEIGHTS = {"NASDAQ": 0.70, "TECH": 0.15, "OIL": 0.05, "GOLD": 0.10}

# 策略 3：50% 纳指永久底仓 + 50% 技术仓（技术仓上限）
STRATEGY3_BASE_WEIGHTS = {"NASDAQ": 0.50}
STRATEGY3_TECH_WEIGHTS = {"NASDAQ": 0.20, "TECH": 0.15, "OIL": 0.05, "GOLD": 0.10}

EMA_FAST = 8
EMA_SLOW = 13

# 自定义快速 MACD：DIF=EMA(6)-EMA(13)，DEA=DIF 的 EMA(5)，柱体=2*(DIF-DEA)
MACD_FAST = 6
MACD_SLOW = 13
MACD_SIGNAL = 5

# 回测起点下限；实际起点取四只基金共同可用的首个交易日
STRATEGY_START = "20100101"

# 策略1~4统一回测起点下限（实际起点取策略4全部标的可排名首日）
UNIFIED_START = "20230101"

# ===== 策略 4：50% 纳指底仓 + 40% 中线选技术 + 10% 短线选技术 =====
STRATEGY4_POOLS = {
    "N": ["501225", "513880", "513310", "513290"],
    "K": ["515980", "159770", "512480"],
    "O": ["160723", "513350", "561760"],  # 原931248指数替换为561760中油ETF（2024-04-29上市）
    "A": ["518880", "517520", "161226"],
}
STRATEGY4_BASE_CODE = "513100"
STRATEGY4_BASE_WEIGHT = 0.50
# 策略6/7 的费半长持底仓；501225 同时在 N 池，允许与选股仓位叠加
STRATEGY4_EXTRA_CODES = []
STRATEGY4_ENHANCED_BASE = {"513100": 0.25, "501225": 0.25}
STRATEGY4_ENHANCED_SWEEP = "501225"
STRATEGY4_MID_WEIGHTS = {"N": 0.20, "K": 0.10, "O": 0.05, "A": 0.05}
STRATEGY4_SHORT_WEIGHT = 0.025
# 近5日涨幅与第一名相差不足 1 个百分点时，在这些候选中比较近10日涨幅
STRATEGY4_RANK_TOLERANCE = 0.01

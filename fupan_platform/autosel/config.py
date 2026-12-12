# -*- coding: utf-8 -*-
"""autosel · 参数表。

《每日自动选股流程设计》第十一章的参数集中在这里，调阈值只改这一个文件，
业务代码里不出现魔法数字。
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLATFORM_DIR = HERE.parent
XUANGU_DIR = PLATFORM_DIR / "jrsds_xuangu"
PANEL_DIR = XUANGU_DIR / "panel"
SECTORS_JS = XUANGU_DIR / "sectors.js"
MEMBERS_JSON = XUANGU_DIR / "block_members.json"
RESULTS_DIR = PLATFORM_DIR / "autosel_results"

VERSION = "1.0.0"

# ---------------- 通用 ----------------
HISTORY_DAYS = 250      # 分位数基准窗口（交易日）
WARMUP_DAYS = 12        # 多读几天，用于 3 日方向 / 连续 2 日回升
TIMEOUT_SECONDS = 600   # 全流程 10 分钟硬超时（设计稿异常矩阵）

# ---------------- L0 快照完整性 ----------------
KEY_FIELDS = ["open", "high", "low", "close", "pre_close", "pct_chg", "volume", "amount"]
DATA_MIN_COVERAGE = 0.95    # 关键字段缺失率 > 5% → 中止
COUNT_DEV_MAX = 0.10        # 股票总数偏离前 5 日均值 > 10% → 中止
ZERO_PCT_MAX = 0.90         # 涨跌幅全 0 占比 > 90% → 中止（数据未更新）
LIMIT_SPIKE = 3.0           # 涨停家数偏离前 5 日均值 3 倍 → 降级

# ---------------- L1 情绪温度 ----------------
STATE_ATTACK = 70.0         # ≥70 视为高温
STATE_EBB = 45.0            # <45 视为低温
STATE_DIVERGE_DROP = 15.0   # 3 日降温超过该分值 → 分歧期
CONFIDENCE_EDGE = 5.0       # 距档位边界 <5 分 → 置信度 low
SUB_WEIGHTS = {
    "limit_up": 0.25,       # 涨停家数
    "premium": 0.30,        # 昨涨停溢价（赚钱效应）
    "height": 0.20,         # 连板高度
    "breadth": 0.15,        # 市场广度
    "broken": 0.10,         # 炸板率（反向）
}
MIN_SAMPLE_DAYS = 20        # 分位数最少样本

# ---------------- L2 池清洗 ----------------
MIN_PRICE = 2.0             # 收盘价 < 2 元硬排除
MIN_LIST_DAYS = 60          # 上市不足 60 个交易日（次新）硬排除
MIN_AMOUNT_20D = 1e8        # 20 日均额 < 1 亿软排除（amount 单位：元）
TURNOVER_HOT = 30.0         # 换手率 > 30% 仅扣分
EXCLUDE_BOARDS = False      # 科创/创业默认不排除

# ---------------- L2b 板块前置 ----------------
SECTOR_MIN_MEMBERS = 5      # 板块成分过少视为噪声
SECTOR_MAX_MEMBERS = 500    # 板块过大视为宽基标签，不参与共振
SECTOR_SCORE_ATTACK = 55    # 进攻期板块前置门槛
SECTOR_SCORE_STEADY = 40    # 企稳期板块前置门槛
SECTOR_SCORE_DIVERGE = 30   # 分歧期板块前置门槛

# ---------------- L3/L4 打分与分级 ----------------
SCORE_A = 75.0              # A 级总分门槛
SCORE_B = 60.0              # B 级总分门槛
MIN_DIM_FOR_A = 10.0        # 五维任一 <10 不得评 A
DIM_WEIGHTS = {
    "trend": 0.25,          # 趋势质量
    "volume": 0.20,         # 量能配合
    "position": 0.20,       # 位置优势
    "sector": 0.20,         # 板块共振
    "crowd": 0.15,          # 拥挤度（反向，分越高越不拥挤）
}
BONUS_HIT_3 = 15.0          # 3 条以上公式共振
BONUS_HIT_2 = 8.0           # 2 条公式共振
MAX_GRADE_A = 10            # A 级数量上限
MAX_PER_SECTOR = 3          # 单板块数量上限
MAX_TOTAL = 20              # 名单总数上限

# ---------------- L6 回填校准 ----------------
WINRATE_DEGRADE = 0.45      # 次日胜率低于该值 → 权重降 50%
DEGRADE_WINDOW = 20         # 短窗口（交易日）
PAUSE_WINDOW = 40           # 长窗口，低于阈值则暂停该公式
INVALIDATE_DROP = 0.95      # 较入选价回落 5% 视为失效
LEDGER_KEEP_DAYS = 400      # 台账保留天数
HORIZONS = (1, 2, 3, 4, 5)  # 台账回测周期：T+1 ~ T+5 每个交易日都留痕

# 回测隔离（python -m autosel --backtest --date YYYYMMDD）
# 补跑历史日期属于“事后回测”，不能跟实盘留痕混在一起：
# 否则 calibration() 会拿已知答案去调公式权重/暂停名单。
LEDGER_BACKTEST = RESULTS_DIR / "ledger_backtest.jsonl"
CALIB_BACKTEST = RESULTS_DIR / "calibration_backtest.json"
HISTORY_BACKTEST_DIR = RESULTS_DIR / "history_backtest"

# 公式共振清单：推荐名单里命中「主信号·防过热+加速」/「五项共振选股」的票单独落一份，
# 与「策略选股」页（/xuangu/ 的 PRESETS）同源，方便两边对账。
RESONANCE_DIR = RESULTS_DIR / "resonance"
RESONANCE_NAMES = ("主信号 · 防过热+加速", "五项共振选股")

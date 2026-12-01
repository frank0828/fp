# -*- coding: utf-8 -*-
"""
data_hub 全局配置（唯一配置源）

所有路径、契约常量、数据源分级集中于此，统一使用项目内相对路径。

路径基于本文件位置动态锚定到程序包根目录，
兼容 Windows 与 WSL，禁止在其他模块硬编码绝对路径。

本模块刻意零第三方依赖（仅 pathlib），确保任何环境下都能 import 成功。
"""
from __future__ import annotations

from pathlib import Path
import os

# ============================================================
# 路径锚点（唯一真源）
# ============================================================
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = Path(os.environ.get('FUPAN_DATA_ROOT', str(PROJECT_ROOT.parent / 'data')))
ENV_PATH: Path = Path(os.environ.get('FUPAN_ENV_PATH', str(PROJECT_ROOT / '.env')))

# 各类数据根目录（与现有磁盘结构一致）
STOCK_DATA_ROOT: Path = DATA_DIR / "stock_data"        # 个股 K 线：{code}_{name}/{周期}/
INDEX_DATA_ROOT: Path = DATA_DIR / "index_data"        # 指数
CONCEPT_DATA_ROOT: Path = DATA_DIR / "concept_data_new"  # 概念板块
THS_INDUSTRY_ROOT: Path = DATA_DIR / "ths_industry_data"  # 同花顺行业
INDUSTRY_ROOT: Path = DATA_DIR / "industry_data"       # 行业（申万等）
MIN1_ROOT: Path = DATA_DIR / "1min"   # ⚠️ 外部历史数据（用户手动下载，data_hub 只读不采集）
MIN5_ROOT: Path = DATA_DIR / "5min"   # ⚠️ 外部历史数据（用户手动下载，data_hub 只读不采集）
# 说明：分钟采集按统一契约落盘于
#   stock_data/{code}_{name}/{period}min/{prefix}{code}.csv（见 storage.paths.minute_csv），
#   而非上面的扁平目录（那是用户手动下载的历史快照，无脚本生成，不纳入采集）。

# ============================================================
# 周期 → 文件夹名映射（按统一周期契约）
# ============================================================
# 分钟文件夹名实证修正：分钟周期目录统一使用 f"{period}min"
# （如 5min），文件名为 {prefix}{code}.csv（如 sz000001.csv），与日/周/月线（中文夹+{code}_{period}.csv）不同。
PERIOD_FOLDER_MAP = {
    "daily": "日线",
    "weekly": "周线",
    "monthly": "月线",
    "1": "1min",
    "5": "5min",
    "15": "15min",
    "30": "30min",
    "60": "60min",
}

# 分钟类周期集合（用于时间戳格式判断）
MINUTE_PERIODS = ("1", "5", "15", "30", "60")

# ============================================================
# 分钟 CSV 中文列契约（标准分钟字段转换）
# ============================================================
# 分钟线用中文列名 + 日期/时间分列，与日/周/月线（英文 timestamps 单列）不同
MINUTE_CN_COLS = ["日期", "时间", "开盘", "最高", "最低", "收盘", "成交量", "成交额"]
MINUTE_DATE_FMT = "%Y-%m-%d"
MINUTE_TIME_FMT = "%H:%M"
# 中文列 -> 标准英文列（OHLCV+amount）
MINUTE_CN_TO_EN = {
    "开盘": "open", "最高": "high", "最低": "low",
    "收盘": "close", "成交量": "volume", "成交额": "amount",
}

# ============================================================
# 文件命名契约
# ============================================================
FEATURES_SUFFIX = "_daily_features.parquet"        # {code}_daily_features.parquet
DAILY_INDICATORS_SUFFIX = "_daily_indicators.csv"  # {code}_daily_indicators.csv

# ============================================================
# 复权口径（规则 bfq.md：一律不复权）
# ============================================================
# '' = 不复权（默认）；仅在调用方显式请求时才用 'qfq'（前复权）/ 'hfq'（后复权）
DEFAULT_ADJUST = ""

# ============================================================
# CSV 契约
# ============================================================
CSV_ENCODING = "utf-8-sig"                          # 与 update_daily_bulk / build_features 一致
DATE_COL_CANDIDATES = ("timestamps", "trade_date", "date")  # 日期列探测顺序
OHLCV_COLS = ["open", "high", "low", "close", "volume"]     # 特征计算输入（不含 amount）
DAILY_KEEP_COLS = ["open", "high", "low", "close", "volume", "amount"]  # 下游 load_daily 契约
DAILY_TIMESTAMP_FMT = "%Y-%m-%d"                    # 日/周/月线
MINUTE_TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S"          # 分钟线

# ============================================================
# parquet 契约（与特征计算契约一致）
# ============================================================
PARQUET_ENGINE = "pyarrow"
PARQUET_COMPRESSION = "snappy"
PARQUET_INDEX_NAME = "date"

# ============================================================
# 数据源分级（决策：6 源全保留 + 明确分级）
# ============================================================
SOURCE_TIER_PRIMARY = "primary"    # 主源
SOURCE_TIER_BACKUP = "backup"      # 备源（主源失败时容错降级）
SOURCE_TIER_SPECIAL = "special"    # 特殊用途（港美股，A 股链不启用）

# 数据源注册表：name -> dict(tier, needs_token, desc)
SOURCE_REGISTRY = {
    "tushare": {
        "tier": SOURCE_TIER_PRIMARY,
        "needs_token": True,
        "desc": "日/周/月线、指数、申万行业、概念（高质量，需 token）",
    },
    "akshare": {
        "tier": SOURCE_TIER_PRIMARY,
        "needs_token": False,
        "desc": "板块/概念/热点/股票名称/行业成分（免费无 token）",
    },
    "mootdx": {
        "tier": SOURCE_TIER_PRIMARY,
        "needs_token": False,
        "desc": "分钟线、实时行情（通达信 TCP）",
    },
    "adata": {
        "tier": SOURCE_TIER_BACKUP,
        "needs_token": False,
        "desc": "备源：日线；分钟仅当日分时",
    },
    "baostock": {
        "tier": SOURCE_TIER_BACKUP,
        "needs_token": False,
        "desc": "备源：日/周/月/5 分钟",
    },
    "yfinance": {
        "tier": SOURCE_TIER_SPECIAL,
        "needs_token": False,
        "desc": "特殊：港股/美股（A 股不启用）",
    },
}

# 个股 K 线多源降级优先级（采用多周期取数优先级：akshare→adata→tushare→baostock→yfinance）
# 说明：批量按日更新走 tushare pro.daily(trade_date=) 单请求更高效，由 collector 直接指定。
KLINE_SOURCE_PRIORITY = ["akshare", "adata", "tushare", "baostock", "yfinance"]

# 分钟 K 线降级优先级：仅 mootdx（其内部已含腾讯财经 HTTP 兜底，两者成交量均=手/原样）。
# ★刻意不纳入 akshare/adata/baostock：它们将分钟成交量归一为股（×100），而磁盘分钟
#   历史约定为手（mootdx/腾讯原样），混用会造成 100× 单位不一致；且分钟采集
#   本就只用 mootdx→腾讯，故完全实现该行为。
MINUTE_SOURCE_PRIORITY = ["mootdx"]

# Tushare token 的环境变量 / .env 键名
TUSHARE_TOKEN_KEY = "TUSHARE_TOKEN"

# ============================================================
# 指数配置（实现 download_index_data.INDEX_CONFIG，7 个指数）
# ============================================================
# ts_code -> {name, short_name}；落盘目录 {short_name}_{name}，文件 {short_name}_{period}.csv
INDEX_CONFIG = {
    "000001.SH": {"name": "上证指数", "short_name": "000001"},
    "000300.SH": {"name": "沪深300", "short_name": "000300"},
    "000852.SH": {"name": "中证1000", "short_name": "000852"},
    "000905.SH": {"name": "中证500", "short_name": "000905"},
    "399001.SZ": {"name": "深证成指", "short_name": "399001"},
    "399006.SZ": {"name": "创业板指", "short_name": "399006"},
    "000985.CSI": {"name": "中证全指", "short_name": "zzqz"},
}
# 指数 K 线磁盘列序（实现 download_index_data 的 columns；注意与个股日线 15 列不同）
INDEX_KLINE_COLS = [
    "timestamps", "open", "high", "low", "close",
    "pre_close", "change", "pct_chg", "volume", "amount",
]
# 指数全量下载默认起点（实现 download_index_data：start_date='20100101'）
INDEX_DEFAULT_START = "20100101"

# ============================================================
# 概念板块（实现 batch_download_all_concepts + get_hot_concepts）
# ============================================================
# 同花顺指数类型映射（pro.ths_index 的 type 参数 -> 中文 index_type 列）
# N=概念 I=行业 S=风格 R=地区 TH=城市指数（只取 703xxx，其余同花顺特色指数不纳入）
THS_INDEX_TYPE_MAP = {"N": "概念指数", "I": "行业指数", "S": "风格指数",
                      "R": "地区指数", "TH": "城市指数"}
# 概念 K 线全量下载默认起点（实现 batch_download_all_concepts：start_date='20200101'）
CONCEPT_DEFAULT_START = "20200101"
# 概念 K 线磁盘列序（trade_time 而非 timestamps，与个股/指数不同）
# 前 7 列为下游契约必需列；后 5 列为 tushare ths_daily 原生字段，无法由前 7 列安全反推
# （pre_close 用于除权识别与真实涨跌幅，跨除权日无法用前一行 close 代替）。
CONCEPT_KLINE_COLS = ["trade_time", "open", "high", "low", "close", "volume", "amount",
                      "pre_close", "avg_price", "change", "pct_change", "turnover_rate"]
# 精选热门概念列表（实现 get_hot_concepts.HOT_CONCEPTS，38 个，adata 取成分股）
HOT_CONCEPTS = [
    "中国AI 50", "人形机器人", "低空经济", "光伏概念", "新能源车",
    "5G", "华为手机", "智谱AI", "多模态AI", "AI PC", "AI手机",
    "医疗器械概念", "机器人概念", "沪股通", "深股通",
    "央企国企改革", "粤港澳大湾区", "无人机", "汽车电子",
    "白酒概念", "黄金概念", "军工信息化", "光刻机",
    "芯片概念", "锂电池", "储能", "氢能源", "风电", "核电",
    "数字经济", "云计算", "大数据", "区块链", "网络安全",
    "工业母机", "高端装备", "新材料", "生物医药",
]

# 热门概念成分股快照落盘根
HOT_CONCEPT_ROOT: Path = DATA_DIR / "concept_data"

# ============================================================
# 行业（申万 SW + 同花顺 THS，实现 4 脚本）
# ============================================================
# 申万 K 线/成分落盘子目录（industry_data/sw_industry/）
SW_INDUSTRY_SUBDIR = "sw_industry"
# 申万行业列表输入文件（由上游数据准备，data_hub 只读；update_sw_* 依赖它）
SW_INDUSTRY_LIST_FILE = "sw_industry_list.csv"
# 申万 K 线全量下载默认起点（实现 update_sw_industry_kline：start_date='20200101'）
SW_DEFAULT_START = "20200101"
# 申万 K 线磁盘列序（trade_date 为 zfill(8) 字符串，非 datetime）
SW_KLINE_COLS = ["trade_date", "close", "amount"]
# 申万成分三级长表列序（实现 update_sw_constituents.build_all_level）
SW_CONSTITUENT_COLS = [
    "level", "index_code", "industry_name", "con_code", "con_name", "in_date", "out_date",
]
# tushare 限速（实现 update_sw_* 的 time.sleep(0.4)，每分钟≤150 次）
TUSHARE_RATE_SLEEP = 0.4

# ============================================================
# 每日指标（实现 collect_daily_indicators：pro.daily_basic 18 列）
# ============================================================
# 磁盘列序 == pro.daily_basic fields 顺序（实证 000001_daily_indicators.csv 表头）；
# trade_date 为 YYYYMMDD 原样字符串（非 datetime），dv_ttm 可空。
DAILY_INDICATOR_COLS = [
    "ts_code", "trade_date", "close", "turnover_rate", "turnover_rate_f",
    "volume_ratio", "pe", "pe_ttm", "pb", "ps", "ps_ttm", "dv_ratio",
    "dv_ttm", "total_share", "float_share", "free_share", "total_mv", "circ_mv",
]
# pro.daily_basic 取数字段（逗号拼接，与 DAILY_INDICATOR_COLS 同序）
DAILY_BASIC_FIELDS = ",".join(DAILY_INDICATOR_COLS)

# ============================================================
# 分红送股（实现 download_dividend_data：pro.dividend 13 字段）
# ============================================================
# 磁盘列序 == pro.dividend fields 顺序；ann_date/end_date/record_date/ex_date/pay_date/
# imp_ann_date 均为 YYYYMMDD 原样字符串（非 datetime），div_proc 为中文状态（预案/实施/…）。
DIVIDEND_COLS = [
    "ts_code", "end_date", "ann_date", "div_proc", "stk_div", "stk_bo_rate",
    "stk_co_rate", "cash_div", "cash_div_tax", "record_date", "ex_date",
    "pay_date", "imp_ann_date",
]
# pro.dividend 取数字段（逗号拼接，与 DIVIDEND_COLS 同序）
DIVIDEND_FIELDS = ",".join(DIVIDEND_COLS)
# 分红 CSV 文件名（存于个股目录根部：stock_data/{code}_{name}/dividend.csv，非周期子目录）
DIVIDEND_CSV_NAME = "dividend.csv"
# 全量下载默认回溯年数（近 10 年）
DIVIDEND_DEFAULT_YEARS = 10

# ============================================================
# 全量建库编排（bootstrap 冷启动）
# ============================================================
# 个股日/周/月线全历史下载起点（实现 _auto/_tushare：start_date='20100101'，不复权）
BOOTSTRAP_STOCK_START = "20100101"

# ============================================================
# 实时（实时日线合成与分钟采集）
# ============================================================
# 实时合成日线输出子目录（位于每个个股目录下，不污染原 日线/）
REALTIME_OUT_SUBDIR = "日线_实时"
# 合成所用分钟周期（读 1min 聚合今日 bar）
REALTIME_PERIOD = "1"
# 实时日线合成刷新间隔（秒）
REALTIME_REFRESH_SEC = 15
# 实时分钟轮询间隔（分钟轮询周期配置：5min→60s，1min→15s）
REALTIME_MIN_INTERVALS = {"5": 60, "1": 15}
# 默认实时股票目录（为空时需由调用方显式指定代码）
REALTIME_DEFAULT_STOCKS = {}
# 历史日线取用列（合成时拼接历史序列）
REALTIME_HIST_COLS = ["timestamps", "open", "high", "low", "close", "volume", "amount"]
# ★实时合成日线输出列（25 列）——独立于 features parquet 契约：
#   实时指标列名（MACD/KDJ_K/RSI_6/BOLL_UPPER/MA_5）刻意不同于 features base
#   （DIF/DEA/MACD/K/D/J/RSI6/BOLL_UB/MA5），因输出目标为 日线_实时/*_daily_rt.csv
#   而非 *_daily_features.parquet，二者互不影响，须匹配实时合成日线 OUTPUT_COLUMNS。
REALTIME_OUTPUT_COLS = [
    "timestamps", "open", "high", "low", "close", "volume", "amount",
    "MACD", "MACD_Signal", "MACD_Hist",
    "KDJ_K", "KDJ_D", "KDJ_J",
    "RSI_6", "RSI_12", "RSI_24",
    "BOLL_UPPER", "BOLL_MID", "BOLL_LOWER",
    "MA_5", "MA_10", "MA_20", "MA_60",
    "update_time", "is_intraday",
]
# 实时合成日线浮点写盘格式（实时合成日线写盘：float_format='%.4f'）
REALTIME_FLOAT_FMT = "%.4f"

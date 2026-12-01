# -*- coding: utf-8 -*-
"""
指标计算层。

  indicators  base 28 列（通达信口径，实现基础特征计算）
  extended    8 列独有扩展（ADX/DI/Slope/Width/Pct/OBV_*）
  builder     编排 base+extended，落盘 parquet，提供 build_one/build_all/load_features
  weekly      周期策略指标：周线 32 + 月线 34（计算周期指标，写回周/月线 CSV）
  index_weekly 指数周线指标：MA10/30/50/100+MA30_Slope（计算指数指标，写回指数周线 CSV）
  market_env  市场环境标注：沪深300/中证500 MA10>MA30 牛熊 4 态（市场环境标注，写回个股周线）
  enhancer    日线数据增强
"""
from __future__ import annotations

from .indicators import (
    compute_base_features,
    FEATURE_COLS,
    RAW_COLS,
)
from .extended import compute_extended_features, EXTENDED_COLS
from .builder import (
    compute_features,
    build_one,
    build_all,
    load_features,
    OUTPUT_COLS,
    BASE_OUTPUT_COLS,
    DATA_ROOT,
)
from .weekly import (
    compute_weekly_indicators,
    compute_monthly_indicators,
    build_period_one,
    build_weekly_one,
    build_monthly_one,
    WEEKLY_INDICATOR_COLS,
    WEEKLY_OUTPUT_COLS,
    MONTHLY_INDICATOR_COLS,
    MONTHLY_OUTPUT_COLS,
)
from .index_weekly import (
    compute_index_indicators,
    build_index_one,
    build_all as build_index_all,
    INDEX_MA_PERIODS,
    INDEX_INDICATOR_COLS,
)
from .market_env import (
    load_market_env,
    annotate_one as annotate_market_env_one,
    annotate_all as annotate_market_env_all,
    MARKET_ENV_COL,
)

__all__ = [
    "compute_base_features",
    "compute_extended_features",
    "compute_features",
    "build_one",
    "build_all",
    "load_features",
    "FEATURE_COLS",
    "RAW_COLS",
    "EXTENDED_COLS",
    "OUTPUT_COLS",
    "BASE_OUTPUT_COLS",
    "DATA_ROOT",
    "compute_weekly_indicators",
    "compute_monthly_indicators",
    "build_period_one",
    "build_weekly_one",
    "build_monthly_one",
    "WEEKLY_INDICATOR_COLS",
    "WEEKLY_OUTPUT_COLS",
    "MONTHLY_INDICATOR_COLS",
    "MONTHLY_OUTPUT_COLS",
    "compute_index_indicators",
    "build_index_one",
    "build_index_all",
    "INDEX_MA_PERIODS",
    "INDEX_INDICATOR_COLS",
    "load_market_env",
    "annotate_market_env_one",
    "annotate_market_env_all",
    "MARKET_ENV_COL",
]

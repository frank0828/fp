# -*- coding: utf-8 -*-
"""
存储层：路径解析 + CSV/parquet 读写契约。

对外暴露常用函数，内部实现分散在 paths / csv_io / parquet_io 三个模块。
"""
from __future__ import annotations

from . import paths, csv_io, parquet_io
from .paths import (
    normalize_code,
    stock_folder,
    period_dir,
    kline_csv,
    market_prefix,
    minute_dir,
    minute_csv,
    daily_csv,
    features_parquet,
    daily_indicators_csv,
    iter_stock_folders,
    find_folder_by_code,
    split_folder_name,
    resolve_daily_csv,
    index_dir,
    index_csv,
    concept_list_csv,
    concept_kline_csv,
    concept_constituents_csv,
    concept_constituents_dir,
    sw_industry_dir,
    sw_industry_list_csv,
    sw_kline_csv,
    sw_constituents_csv,
)
from .csv_io import (
    detect_date_col,
    read_kline_csv,
    load_ohlcv,
    load_daily_with_amount,
    write_kline_csv,
    write_raw_csv,
    timestamp_format_for,
    write_minute_csv,
    read_minute_csv,
    append_minute_csv,
)
from .parquet_io import (
    write_features,
    read_features,
    is_fresh,
)

__all__ = [
    "paths",
    "csv_io",
    "parquet_io",
    # paths
    "normalize_code",
    "stock_folder",
    "period_dir",
    "kline_csv",
    "market_prefix",
    "minute_dir",
    "minute_csv",
    "daily_csv",
    "features_parquet",
    "daily_indicators_csv",
    "iter_stock_folders",
    "find_folder_by_code",
    "split_folder_name",
    "resolve_daily_csv",
    "index_dir",
    "index_csv",
    "concept_list_csv",
    "concept_kline_csv",
    "concept_constituents_csv",
    "concept_constituents_dir",
    "sw_industry_dir",
    "sw_industry_list_csv",
    "sw_kline_csv",
    "sw_constituents_csv",
    # csv_io
    "detect_date_col",
    "read_kline_csv",
    "load_ohlcv",
    "load_daily_with_amount",
    "write_kline_csv",
    "write_raw_csv",
    "timestamp_format_for",
    "write_minute_csv",
    "read_minute_csv",
    "append_minute_csv",
    # parquet_io
    "write_features",
    "read_features",
    "is_fresh",
]

# -*- coding: utf-8 -*-
"""
数据源层：统一 .env + 分级封装 + 容错降级链。

模块：
  env            统一 .env 读取
  base           标准契约 + 代码转换 + 清洗 + 优先级降级链 + 可用性汇总
  akshare_src    主源：K 线全周期 + 列表 + 名称
  tushare_src    主源：日/周/月线（需 token）
  mootdx_src     主源：分钟线（通达信 TCP + 腾讯兜底）
  adata_src      备源：日/周/月 + 分钟当日
  baostock_src   备源：日/周/月 + 5/15/30/60 分钟
  yfinance_src   特殊：港美股日线

各具体源模块**懒加载**（base._load_src 动态导入），故此处不在顶层 import，
避免某第三方库未安装时影响整层。统一入口用 base.fetch_kline（降级链）。
"""
from __future__ import annotations

from . import env
from .env import parse_env, get_env, get_tushare_token
from . import base
from .base import (
    fetch_kline,
    check_availability,
    normalize_kline,
    norm_code,
    to_ts_code,
    to_bs_code,
    to_yf_code,
    tencent_prefix,
    mootdx_market,
    fmt_date,
    FetchResult,
    KLINE_STD_COLS,
    DAILY_PERIODS,
    ALL_PERIODS,
)

__all__ = [
    "env", "base",
    "parse_env", "get_env", "get_tushare_token",
    "fetch_kline", "check_availability", "normalize_kline",
    "norm_code", "to_ts_code", "to_bs_code", "to_yf_code",
    "tencent_prefix", "mootdx_market", "fmt_date",
    "FetchResult", "KLINE_STD_COLS", "DAILY_PERIODS", "ALL_PERIODS",
]

# -*- coding: utf-8 -*-
"""
采集层：按数据类别组织，单向依赖 sources（取数）→ storage（落盘）。

  base          采集公共基础（CollectResult / merge_kline / resolve_name）
  stock_kline   个股日/周/月线（合并 6 脚本）
  minute_kline  1/5min 分钟线（合并 2 脚本，P4c）
  index_data    指数（P4d）
  concept       概念列表/成分/K线/热点（P4d）
  industry      行业申万/同花顺（P4d）
  daily_indicators 每日指标（P4e）
  dividend      分红送股（pro.dividend 13 字段，实现 download_dividend_data）
  realtime      实时日线合成/分钟（P4e）
"""
from __future__ import annotations

from . import base
from .base import CollectResult, read_existing, last_date, merge_kline, resolve_name
from . import stock_kline
from .stock_kline import (
    collect_one,
    collect_all,
    collect_daily_bulk,
    enrich_daily_all,
    DAILY_COLS,
)
from . import minute_kline
from . import index_data
from . import concept
from . import industry
from . import daily_indicators
from . import dividend
from . import realtime

__all__ = [
    "base",
    "CollectResult",
    "read_existing",
    "last_date",
    "merge_kline",
    "resolve_name",
    "stock_kline",
    "collect_one",
    "collect_all",
    "collect_daily_bulk",
    "enrich_daily_all",
    "DAILY_COLS",
    "minute_kline",
    "index_data",
    "concept",
    "industry",
    "daily_indicators",
    "dividend",
    "realtime",
]

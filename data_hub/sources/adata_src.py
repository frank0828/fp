# -*- coding: utf-8 -*-
"""
adata 数据源（备源，免费无 token）。

能力（P3）：日/周/月线（get_market，k_type=1/2/3）+ 分钟（get_market_min，仅当日分时）。
单位契约：adata volume=股、amount=元（不换算，与日线磁盘现状一致）。
分钟无 OHLC 时用 close 填充（AData 分钟字段处理，保证下游清洗不过滤）。
"""
from __future__ import annotations

from typing import List, Optional

import pandas as pd

from .base import DAILY_PERIODS, MINUTE_PERIODS, norm_code, fmt_date

NAME = "adata"
TIER = "backup"
NEEDS_TOKEN = False

_adata = None

_KTYPE = {"daily": 1, "weekly": 2, "monthly": 3}


def _import():
    global _adata
    if _adata is None:
        import adata
        _adata = adata
    return _adata


def is_available() -> bool:
    try:
        _import()
        return True
    except Exception:
        return False


def availability_note() -> str:
    return "" if is_available() else "adata 未安装（pip install adata）"


def supports(period: str) -> bool:
    return period in DAILY_PERIODS or period in MINUTE_PERIODS


def fetch_kline(
    code,
    period: str = "daily",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = "",
) -> Optional[pd.DataFrame]:
    code = norm_code(code)
    if period in MINUTE_PERIODS:
        return _fetch_minute(code)
    if period in DAILY_PERIODS:
        return _fetch_daily(code, period, start_date, end_date)
    return None


def _fetch_daily(code, period, start_date, end_date) -> Optional[pd.DataFrame]:
    adata = _import()
    k_type = _KTYPE.get(period, 1)
    start = fmt_date(start_date, sep=True)
    end = fmt_date(end_date, sep=True)
    kwargs = {"stock_code": code, "k_type": k_type}
    if start:
        kwargs["start_date"] = start
    if end:
        kwargs["end_date"] = end
    df = adata.stock.market.get_market(**kwargs)
    if df is None or df.empty:
        return None
    df = df.rename(columns={"trade_date": "timestamps"})
    return df


def _fetch_minute(code) -> Optional[pd.DataFrame]:
    """分钟：仅当日分时（无 OHLC，用 close 填充）"""
    adata = _import()
    df = adata.stock.market.get_market_min(stock_code=code)
    if df is None or df.empty:
        return None
    df = df.rename(columns={"trade_time": "timestamps", "price": "close"})
    df["timestamps"] = pd.to_datetime(df["timestamps"])
    df["open"] = df["close"]
    df["high"] = df["close"]
    df["low"] = df["close"]
    cols = ["timestamps", "open", "high", "low", "close", "volume"]
    if "amount" in df.columns:
        cols.append("amount")
    return df[cols]


def stock_list() -> List[str]:
    """全市场代码（adata.stock.info.all_code）"""
    adata = _import()
    df = adata.stock.info.all_code()
    if df is None or df.empty:
        return []
    col_map = {c.lower(): c for c in df.columns}
    code_col = None
    for cand in ["code", "stock_code", "证券代码", "股票代码"]:
        if cand in col_map:
            code_col = col_map[cand]
            break
    if not code_col:
        return []
    return sorted({norm_code(x) for x in df[code_col].astype(str).tolist()})


# ============================================================
# 概念热点取数（P4d，实现 get_hot_concepts）
# ============================================================
def concept_constituent_ths(name):
    """同花顺概念成分股（adata.stock.info.concept_constituent_ths）。返回原始 df。

    用于热门概念成分股采集（get_hot_concepts 唯一数据源）。"""
    adata = _import()
    return adata.stock.info.concept_constituent_ths(name=name)

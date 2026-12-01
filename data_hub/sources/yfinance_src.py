# -*- coding: utf-8 -*-
"""
yfinance 数据源（特殊用途：港股/美股；A 股降级链末端，仅日线）。

能力（P3）：日线 K 线（Ticker.history）。
复权：默认不复权 auto_adjust=False（遵 bfq.md）；adjust='qfq' 时 auto_adjust=True。
单位契约：yfinance volume=股（不换算）；无成交额，amount 由 normalize_kline 补 0。
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

import pandas as pd

from .base import norm_code, to_yf_code, fmt_date

NAME = "yfinance"
TIER = "special"
NEEDS_TOKEN = False

_yf = None


def _import():
    global _yf
    if _yf is None:
        import yfinance as yf
        _yf = yf
    return _yf


def is_available() -> bool:
    try:
        _import()
        return True
    except Exception:
        return False


def availability_note() -> str:
    return "" if is_available() else "yfinance 未安装（pip install yfinance）"


def supports(period: str) -> bool:
    return period == "daily"


def fetch_kline(
    code,
    period: str = "daily",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = "",
) -> Optional[pd.DataFrame]:
    if period != "daily":
        return None
    return fetch_by_symbol(to_yf_code(code), start_date, end_date, adjust)


def fetch_by_symbol(
    symbol: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = "",
) -> Optional[pd.DataFrame]:
    """按 yfinance 原生 symbol 取日线（港美股用，如 '0700.HK' / 'AAPL'）"""
    yf = _import()
    start = fmt_date(start_date, sep=True) or "1990-01-01"
    end = fmt_date(end_date, sep=True) or datetime.now().strftime("%Y-%m-%d")
    auto_adjust = (adjust == "qfq")
    ticker = yf.Ticker(symbol)
    df = ticker.history(start=start, end=end, auto_adjust=auto_adjust)
    if df is None or df.empty:
        return None
    df = df.reset_index()
    rename = {"Date": "timestamps", "Datetime": "timestamps", "Open": "open",
              "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
    df = df.rename(columns=rename)
    df["amount"] = 0.0
    return df[["timestamps", "open", "high", "low", "close", "volume", "amount"]]

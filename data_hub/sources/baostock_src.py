# -*- coding: utf-8 -*-
"""
baostock 数据源（备源，免费无 token，需 login/logout）。

能力（P3）：日/周/月线 + 5/15/30/60 分钟（baostock 不支持 1 分钟）。
单位契约：baostock volume=股、amount=元（不换算，与日线磁盘现状一致）。
复权：adjustflag 3=不复权（默认，bfq.md）/ 2=前复权 / 1=后复权。
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

import pandas as pd

from .base import norm_code, to_bs_code, fmt_date

NAME = "baostock"
TIER = "backup"
NEEDS_TOKEN = False

_bs = None

_FREQ = {"daily": "d", "weekly": "w", "monthly": "m", "5": "5", "15": "15", "30": "30", "60": "60"}
_ADJFLAG = {"qfq": "2", "hfq": "1", "": "3"}
_FIELDS = "date,code,open,high,low,close,volume,amount,turn"


def _import():
    global _bs
    if _bs is None:
        import baostock as bs
        _bs = bs
    return _bs


def is_available() -> bool:
    try:
        _import()
        return True
    except Exception:
        return False


def availability_note() -> str:
    return "" if is_available() else "baostock 未安装（pip install baostock）"


def supports(period: str) -> bool:
    return period in _FREQ


def fetch_kline(
    code,
    period: str = "daily",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = "",
) -> Optional[pd.DataFrame]:
    frequency = _FREQ.get(period)
    if frequency is None:
        return None
    bs = _import()
    bs_code = to_bs_code(code)
    start = fmt_date(start_date, sep=True) or "1990-01-01"
    end = fmt_date(end_date, sep=True) or datetime.now().strftime("%Y-%m-%d")
    adjustflag = _ADJFLAG.get(adjust or "", "3")

    lg = bs.login()
    if lg.error_code != "0":
        return None
    try:
        rs = bs.query_history_k_data_plus(
            bs_code, _FIELDS, start_date=start, end_date=end,
            frequency=frequency, adjustflag=adjustflag,
        )
        rows = []
        while (rs.error_code == "0") and rs.next():
            rows.append(rs.get_row_data())
        fields = rs.fields
    finally:
        try:
            bs.logout()
        except Exception:
            pass

    if not rows:
        return None
    df = pd.DataFrame(rows, columns=fields)
    df = df.rename(columns={"date": "timestamps", "turn": "turnover"})
    df["timestamps"] = pd.to_datetime(df["timestamps"])
    return df

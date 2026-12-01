# -*- coding: utf-8 -*-
"""
mootdx 数据源（主源，通达信 TCP，无需 token/注册）。

能力（P3）：分钟 K 线（1/5/15/30/60），mootdx 主用 + 腾讯财经 HTTP 兜底。
mootdx 每次最多返回 800 根（5min≈17 交易日，1min≈3-4 交易日）。
复权：不复权（mootdx 默认 / 腾讯原始，遵 bfq.md）。

单位契约（分钟文件约定）：成交量沿用分钟采集约定
  行为（vol 原样不换算）。磁盘分钟成交量单位=手（非日线的股），成交额=元
  （实测：31780 手 ×100 × 42.68 元 ≈ 1.35 亿 = 成交额），与日线口径不同，属历史约定。
实时行情（盘中轮询）能力在 P4 realtime collector 需要时补充。
"""
from __future__ import annotations

import time
from typing import Optional

import pandas as pd

from .base import MINUTE_PERIODS, norm_code, mootdx_market, tencent_prefix
from ..periods import validate_minute

NAME = "mootdx"
TIER = "primary"
NEEDS_TOKEN = False

_Quotes = None

# mootdx K 线周期映射（frequency=category）
_CATEGORY = {"1": "KLINE_1MIN", "5": "KLINE_5MIN", "15": "KLINE_15MIN",
             "30": "KLINE_30MIN", "60": "KLINE_1HOUR"}
# 腾讯 K 线周期映射
_TX_PERIOD = {"1": "m1", "5": "m5", "15": "m15", "30": "m30", "60": "m60"}


def _import():
    global _Quotes
    if _Quotes is None:
        from mootdx.quotes import Quotes
        _Quotes = Quotes
    return _Quotes


def is_available() -> bool:
    try:
        _import()
        return True
    except Exception:
        return False


def availability_note() -> str:
    return "" if is_available() else "mootdx 未安装（pip install mootdx）"


def supports(period: str) -> bool:
    return period in MINUTE_PERIODS


def fetch_kline(
    code,
    period: str = "5",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = "",
) -> Optional[pd.DataFrame]:
    """分钟 K 线：mootdx 主用，失败/空则腾讯兜底（显式记录，不静默）"""
    if adjust:
        raise ValueError("原始分钟行情仅允许不复权")
    code = norm_code(code)
    df = _fetch_mootdx(code, period)
    if df is not None and not df.empty:
        df.attrs.update(source="mootdx", attempts=[("mootdx", "ok")])
        return df
    print(f"  \u26a0\ufe0f [mootdx] {code} {period}min 失败/空，兜底腾讯财经 HTTP")
    df = _fetch_tencent(code, period)
    if df is None:
        df = pd.DataFrame()
    df.attrs.update(source="tencent", attempts=[("mootdx", "failed_or_empty"),
                                               ("tencent", "ok" if len(df) else "failed_or_empty")])
    return df


def fetch_recent(code, period: str = "5", offset: int = 10) -> Optional[pd.DataFrame]:
    """拉最近 offset 根 bar（标准英文列 timestamps/open/high/low/close/volume/amount）。

    供实时分钟轮询/回补使用（实时分钟近期数据获取 的取数部分）；
    与 fetch_kline 不同：不走腾讯兑底、offset 可小（轮询只需最近几根）。
    不可达/空返回 None（实时轮询不静默兑底，由调用方决定重试）。
    """
    return _fetch_mootdx(norm_code(code), period, offset=offset, max_retries=1)


def _fetch_mootdx(code, period, offset: int = 800, max_retries: int = 3) -> Optional[pd.DataFrame]:
    constant = _CATEGORY.get(str(period))
    if constant is None:
        return None
    try:
        from mootdx import consts
        category = getattr(consts, constant)
        Quotes = _import()
    except Exception:
        return None
    for attempt in range(max_retries):
        try:
            client = Quotes.factory(market="std")
            from mootdx.utils import get_stock_market, to_data
            market = mootdx_market(code)
            if get_stock_market(code) != market:
                # 使用相同 TCP 接口，仅纠正已安装库未覆盖的市场映射。
                records = client.client.get_security_bars(category, market, code, 0, min(offset, 800))
                df = to_data(records, symbol=code, client=client)
            else:
                df = client.bars(symbol=code, frequency=category, offset=offset)
            if df is not None and not df.empty:
                out = _std_from_mootdx(df)
                return validate_minute(out, period)
        except Exception:
            pass
        if attempt < max_retries - 1:
            time.sleep((attempt + 1) * 2)
    return None


def _std_from_mootdx(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    """mootdx bars -> 标准列（timestamps/open/high/low/close/volume/amount）"""
    if df.index.name == "datetime" or "datetime" in str(df.index.names):
        dt_series = df.index.to_series().reset_index(drop=True)
    elif "datetime" in df.columns:
        dt_series = df["datetime"].reset_index(drop=True)
    else:
        return None
    df = df.reset_index(drop=True)
    out = pd.DataFrame({
        "timestamps": pd.to_datetime(dt_series),
        "open": df["open"], "high": df["high"], "low": df["low"], "close": df["close"],
        "volume": df["vol"], "amount": df.get("amount", float("nan")),
    })
    return out


def _fetch_tencent(code, period) -> Optional[pd.DataFrame]:
    """腾讯财经 HTTP 分钟 K 线兜底（web.ifzq.gtimg.cn，不复权）"""
    tx_period = _TX_PERIOD.get(period)
    if not tx_period:
        return None
    try:
        import requests
    except Exception:
        return None
    symbol = f"{tencent_prefix(code)}{norm_code(code)}"
    url = f"https://web.ifzq.gtimg.cn/appstock/app/kline/mkline?param={symbol},{tx_period},,800"
    try:
        resp = requests.get(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }, timeout=15, verify=False)
        resp.raise_for_status()
        data = resp.json()
        kline = data.get("data", {}).get(symbol, {})
        bars = kline.get(tx_period, [])
        if not bars:
            for _, v in kline.items():
                if isinstance(v, list) and len(v) > 10:
                    bars = v
                    break
        if not bars:
            return None
        rows = []
        for bar in bars:
            if len(bar) < 6:
                continue
            d = str(bar[0])
            rows.append({
                "timestamps": f"{d[:4]}-{d[4:6]}-{d[6:8]} {d[8:10]}:{d[10:12]}",
                "open": float(bar[1]), "close": float(bar[2]), "high": float(bar[3]),
                "low": float(bar[4]), "volume": float(bar[5]), "amount": float("nan"),
            })
        return validate_minute(pd.DataFrame(rows), period) if rows else None
    except Exception:
        return None

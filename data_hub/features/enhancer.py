# -*- coding: utf-8 -*-
"""
日线数据增强：在 OHLCV(+amount) 基础上派生策略所需字段。

在日线 CSV 的 OHLCV(+amount) 基础上派生下游战法所需字段，全部可由
OHLCV + pre_close 直接计算，不依赖任何外部数据：

  tushare 原生日字段（缺失时由 close 派生，保证 15 列契约齐全）：
    - pre_close   昨收
    - change      涨跌额 = close - pre_close
    - pct_chg     涨跌幅(%) = change / pre_close * 100

  增强字段（日线增强模块 五列）：
    - vol_ratio_5    量比 = volume / MA(volume,5).shift(1)
    - amt_ratio_20   金额比 = amount / MA(amount,20).shift(1)
    - is_limit_up    涨停标记（按板块差异化阈值）
    - is_limit_down  跌停标记
    - is_ex_dividend 除权日标记（|open/pre_close-1| 超本板块涨跌停幅度）

日线 15 列契约（与数据文件契约一致）：
    timestamps,open,high,low,close,volume,amount,
    pre_close,change,pct_chg,
    is_limit_up,is_limit_down,is_ex_dividend,vol_ratio_5,amt_ratio_20
"""
from __future__ import annotations

from typing import List

import numpy as np
import pandas as pd

# tushare 原生日字段（pro.daily 直接返回；降级链源缺失时派生）
DAILY_RAW_EXTRA_COLS: List[str] = ["pre_close", "change", "pct_chg"]
# 日线增强模块 增强五列（顺序与磁盘一致）
ENHANCE_COLS: List[str] = [
    "is_limit_up", "is_limit_down", "is_ex_dividend", "vol_ratio_5", "amt_ratio_20",
]
# 日线在 7 基础列之后追加的全部列（顺序即磁盘列序）
DAILY_ENRICH_COLS: List[str] = DAILY_RAW_EXTRA_COLS + ENHANCE_COLS


def limit_threshold(code: str) -> float:
    """按股票代码返回日涨跌停百分比（绝对值），实现 日线增强模块.limit_threshold。

      - 创业板 300/301、科创板 688/689 → 0.20
      - 北交所 43/83/87/88/92、8 开头 → 0.30
      - 其余 A 股主板 → 0.10
    不区分 ST（宁宽勿紧，统一用主板 0.10）。
    """
    code = str(code).zfill(6)
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("43", "83", "87", "88", "92", "8")):
        return 0.30
    return 0.10


def ensure_daily_fields(df: pd.DataFrame) -> pd.DataFrame:
    """补齐 pre_close / change / pct_chg（tushare 原生优先，仅对缺失行由 close 派生）。

    逐行填充（而非整列覆盖），以保留 tushare 原生 pre_close —— 除权日的
    pre_close 与 close.shift(1) 不同，是 is_ex_dividend 判定的关键，不能被覆盖。
      - pre_close 缺失行 → close.shift(1)；首行若缺 → close（与磁盘首日 pre_close=close 一致）
      - change  缺失行 → close - pre_close
      - pct_chg 缺失行 → change / pre_close * 100（百分比，与 tushare 口径一致）
    """
    df = df.copy()
    close = pd.to_numeric(df["close"], errors="coerce")
    if "pre_close" not in df.columns:
        df["pre_close"] = np.nan
    pc = pd.to_numeric(df["pre_close"], errors="coerce")
    shifted = close.shift(1)
    fill = pc.where(pc.notna() & (pc != 0), shifted)
    if len(fill) > 0 and pd.isna(fill.iloc[0]):
        fill.iloc[0] = close.iloc[0]
    df["pre_close"] = fill

    if "change" not in df.columns:
        df["change"] = np.nan
    chg = pd.to_numeric(df["change"], errors="coerce")
    df["change"] = chg.where(chg.notna(), close - df["pre_close"])

    if "pct_chg" not in df.columns:
        df["pct_chg"] = np.nan
    pct = pd.to_numeric(df["pct_chg"], errors="coerce")
    pc_nz = df["pre_close"].replace(0, np.nan)
    df["pct_chg"] = pct.where(pct.notna(), (df["change"] / pc_nz) * 100)
    return df


def enhance(df: pd.DataFrame, code: str) -> pd.DataFrame:
    """计算增强五列（实现 StrategyDataEnhancer.enhance）。

    输入需含 timestamps（或 trade_date）+ OHLCV(+amount)。会先按时间排序，
    再 _ensure_pre_close → _calc_limit_flags → _calc_volume_features。
    """
    if df is None or df.empty:
        return df
    df = df.copy()
    sort_col = "timestamps" if "timestamps" in df.columns else "trade_date"
    df = df.sort_values(sort_col).reset_index(drop=True)
    df = _ensure_pre_close(df)
    df = _calc_limit_flags(df, code)
    df = _calc_volume_features(df)
    return df


# ---------- 内部计算 ----------
def _ensure_pre_close(df: pd.DataFrame) -> pd.DataFrame:
    if "pre_close" not in df.columns or df["pre_close"].isna().all():
        df["pre_close"] = df["close"].shift(1)
    return df


def _calc_limit_flags(df: pd.DataFrame, code: str) -> pd.DataFrame:
    """涨跌停 + 除权日标记"""
    thr = limit_threshold(code)
    pc = df["pre_close"].replace(0, np.nan)
    pct = (df["close"] - pc) / pc
    df["is_limit_up"] = pct >= thr * 0.995
    df["is_limit_down"] = pct <= -thr * 0.995
    open_gap = (df["open"] - pc) / pc
    df["is_ex_dividend"] = open_gap.abs() > thr * 1.01
    # 首日不判定
    df.loc[df.index[0], ["is_limit_up", "is_limit_down", "is_ex_dividend"]] = False
    return df


def _calc_volume_features(df: pd.DataFrame) -> pd.DataFrame:
    """量比与金额比"""
    vol_ma5 = df["volume"].shift(1).rolling(5, min_periods=1).mean()
    df["vol_ratio_5"] = np.where(vol_ma5 > 0, df["volume"] / vol_ma5, np.nan)
    if "amount" in df.columns:
        amt_ma20 = df["amount"].shift(1).rolling(20, min_periods=1).mean()
        df["amt_ratio_20"] = np.where(amt_ma20 > 0, df["amount"] / amt_ma20, np.nan)
    else:
        df["amt_ratio_20"] = np.nan
    return df


def enrich_daily(df: pd.DataFrame, code: str) -> pd.DataFrame:
    """日线一站式富化：补齐 pre_close/change/pct_chg + 增强五列（幂等）。

    幂等：若 15 列增强字段都已存在且无 NaN，则原样返回（实现
    日线增强模块.process_single_stock 的跳过逻辑）。
    """
    if df is None or df.empty:
        return df
    need = DAILY_RAW_EXTRA_COLS + ENHANCE_COLS
    if all(c in df.columns for c in need) and not df[ENHANCE_COLS].isna().any().any():
        return df
    df = ensure_daily_fields(df)
    df = enhance(df, code)
    return df

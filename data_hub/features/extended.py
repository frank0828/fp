# -*- coding: utf-8 -*-
"""
扩展指标（8 列，仅补 统一指标模块 的独有指标）。

口径统一原则（关键）：凡与 base 有同名量的扩展指标，一律复用 base 已算出的值派生，
统一指标算法，避免 “同名不同算法”的隐患（如其 ATR 用 Wilder、base 用简单均值）。

  BB_Width     = (BOLL_UB - BOLL_LB) / BOLL_MB * 100      [复用 base BOLL]
  MA30_Slope   = MA30.pct_change(10) * 100                [复用 base MA30]
  ATR14_Pct    = ATR14 / close * 100                       [复用 base ATR14（简单均值口径）]
  PLUS_DI14    ┐
  MINUS_DI14   ├ ADX 体系（Wilder），base 无，独立计算
  ADX14        ┘
  OBV_MA30     = OBV.rolling(30).mean()                     [复用 base OBV]
  OBV_Slope10  = OBV.diff(10)                               [复用 base OBV]

调用前提：传入的 df 必须已含 base 列（由 compute_base_features 产出）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# 8 个扩展列（追加在 base 28 列之后）
EXTENDED_COLS = [
    'BB_Width',
    'MA30_Slope',
    'ATR14_Pct',
    'PLUS_DI14', 'MINUS_DI14', 'ADX14',
    'OBV_MA30', 'OBV_Slope10',
]


def _adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14):
    """ADX 趋势强度体系（含 +DI / -DI），Wilder 平滑。采用 ADX 标准计算。

    ADX >= 25 通常视为趋势有效，可用于剔除震荡市。
    """
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    plus_dm = pd.Series(plus_dm, index=high.index)
    minus_dm = pd.Series(minus_dm, index=high.index)

    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)

    alpha = 1.0 / period
    atr_w = tr.ewm(alpha=alpha, adjust=False).mean()
    plus_di = 100 * plus_dm.ewm(alpha=alpha, adjust=False).mean() / atr_w.replace(0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False).mean() / atr_w.replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx = dx.ewm(alpha=alpha, adjust=False).mean()
    return plus_di, minus_di, adx


def compute_extended_features(df: pd.DataFrame) -> pd.DataFrame:
    """在已含 base 列的 df 上就地补齐 8 个扩展列并返回（统一 float32）。

    缺失依赖列时跳过对应扩展列（容错），不抛异常。
    """
    out = df  # 就地修改（调用方已 copy）
    close = out['close']

    # BB_Width：复用 base BOLL_UB / BOLL_MB / BOLL_LB
    if {'BOLL_UB', 'BOLL_MB', 'BOLL_LB'}.issubset(out.columns):
        out['BB_Width'] = (out['BOLL_UB'] - out['BOLL_LB']) / out['BOLL_MB'].replace(0, np.nan) * 100

    # MA30_Slope：复用 base MA30
    if 'MA30' in out.columns:
        out['MA30_Slope'] = out['MA30'].pct_change(periods=10) * 100

    # ATR14_Pct：复用 base ATR14（简单均值口径）
    if 'ATR14' in out.columns:
        out['ATR14_Pct'] = out['ATR14'] / close.replace(0, np.nan) * 100

    # ADX 体系：base 无，独立计算
    plus_di, minus_di, adx = _adx(out['high'], out['low'], close, 14)
    out['PLUS_DI14'] = plus_di
    out['MINUS_DI14'] = minus_di
    out['ADX14'] = adx

    # OBV_MA30 / OBV_Slope10：复用 base OBV
    if 'OBV' in out.columns:
        out['OBV_MA30'] = out['OBV'].rolling(window=30, min_periods=1).mean()
        out['OBV_Slope10'] = out['OBV'].diff(10)

    # 统一 float32
    for c in EXTENDED_COLS:
        if c in out.columns:
            out[c] = out[c].astype('float32')
    return out

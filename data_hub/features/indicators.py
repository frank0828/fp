# -*- coding: utf-8 -*-
"""
base 技术指标算法（通达信口径，28 列）。

统一实现 MACD、RSI、KDJ、BOLL、ATR、CCI、OBV、ROC 等指标：
  - MACD 柱 = (DIF - DEA) * 2
  - RSI 用 Wilder 平滑（ewm alpha=1/n）
  - KDJ(9,3,3)、BOLL(20,2)、ATR(14, 简单均值)、CCI(14)、OBV、ROC(10)

只负责“算”，不负责“存”（落盘在 builder.py + storage 层）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# ===========================================================
# 基础算子
# ===========================================================

def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def _ma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=1).mean()


def _std(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=1).std(ddof=0)


def _macd(close: pd.Series, fast: int, slow: int, signal: int):
    dif = _ema(close, fast) - _ema(close, slow)
    dea = _ema(dif, signal)
    macd = (dif - dea) * 2
    return dif, dea, macd


def _kdj(high: pd.Series, low: pd.Series, close: pd.Series,
         n: int = 9, m1: int = 3, m2: int = 3):
    low_n = low.rolling(n, min_periods=1).min()
    high_n = high.rolling(n, min_periods=1).max()
    rsv = (close - low_n) / (high_n - low_n).replace(0, np.nan) * 100
    rsv = rsv.fillna(50)
    k = rsv.ewm(alpha=1 / m1, adjust=False).mean()
    d = k.ewm(alpha=1 / m2, adjust=False).mean()
    j = 3 * k - 2 * d
    return k, d, j


def _rsi(close: pd.Series, n: int) -> pd.Series:
    delta = close.diff()
    up = delta.clip(lower=0)
    dn = (-delta).clip(lower=0)
    avg_up = up.ewm(alpha=1 / n, adjust=False).mean()
    avg_dn = dn.ewm(alpha=1 / n, adjust=False).mean()
    rs = avg_up / avg_dn.replace(0, np.nan)
    rsi = 100 - 100 / (1 + rs)
    return rsi.fillna(50)


def _boll(close: pd.Series, n: int = 20, k: float = 2.0):
    mb = _ma(close, n)
    std = _std(close, n)
    return mb + k * std, mb, mb - k * std


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int) -> pd.Series:
    pc = close.shift(1)
    tr = pd.concat([
        (high - low).abs(),
        (high - pc).abs(),
        (low - pc).abs(),
    ], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=1).mean()


def _cci(high: pd.Series, low: pd.Series, close: pd.Series, n: int) -> pd.Series:
    tp = (high + low + close) / 3
    ma_tp = _ma(tp, n)
    md = (tp - ma_tp).abs().rolling(n, min_periods=1).mean()
    return (tp - ma_tp) / (0.015 * md.replace(0, np.nan))


def _obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    sign = np.sign(close.diff().fillna(0))
    return (sign * volume).cumsum()


def _roc(close: pd.Series, n: int) -> pd.Series:
    return (close - close.shift(n)) / close.shift(n) * 100


# ===========================================================
# 列清单（与特征计算契约一致）
# ===========================================================

# 28 个 base 特征列（写入 parquet 的非原始列）
FEATURE_COLS = [
    'DIF', 'DEA', 'MACD',
    'DIF_W', 'DEA_W', 'MACD_W',
    'MA5', 'MA10', 'MA20', 'MA30', 'MA60', 'MA100', 'MA120', 'MA200',
    'K', 'D', 'J',
    'BOLL_UB', 'BOLL_MB', 'BOLL_LB',
    'RSI6', 'RSI12', 'RSI14', 'RSI24',
    'ATR14', 'CCI14', 'OBV', 'ROC10',
]

# 5 个原始 OHLCV 列（注意：不含 amount，与旧契约一致）
RAW_COLS = ['open', 'high', 'low', 'close', 'volume']


# ===========================================================
# base 特征计算
# ===========================================================

def compute_base_features(df_raw: pd.DataFrame) -> pd.DataFrame:
    """输入 DatetimeIndex 的 OHLCV 帧，就地补齐 28 个 base 特征列并返回。

    与基础特征计算一致：
    保留原始 OHLCV，特征列统一转 float32（压缩 parquet 体积）。
    """
    df = df_raw.sort_index().copy()
    close = df['close']
    high = df['high']
    low = df['low']
    volume = df['volume']

    # MACD 两组
    df['DIF'], df['DEA'], df['MACD'] = _macd(close, 12, 26, 9)
    df['DIF_W'], df['DEA_W'], df['MACD_W'] = _macd(close, 13, 34, 9)

    # MA 常用组
    for n in (5, 10, 20, 30, 60, 100, 120, 200):
        df[f'MA{n}'] = _ma(close, n)

    # KDJ
    df['K'], df['D'], df['J'] = _kdj(high, low, close, 9, 3, 3)

    # BOLL
    df['BOLL_UB'], df['BOLL_MB'], df['BOLL_LB'] = _boll(close, 20, 2.0)

    # RSI 多周期
    for n in (6, 12, 14, 24):
        df[f'RSI{n}'] = _rsi(close, n)

    # ATR / CCI / OBV / ROC
    df['ATR14'] = _atr(high, low, close, 14)
    df['CCI14'] = _cci(high, low, close, 14)
    df['OBV'] = _obv(close, volume)
    df['ROC10'] = _roc(close, 10)

    # 浮点压缩
    for c in FEATURE_COLS:
        if c in df.columns:
            df[c] = df[c].astype('float32')
    return df

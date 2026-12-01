# -*- coding: utf-8 -*-
"""
周期策略指标层：周线（32 指标）+ 月线（34 指标）。

与写日线 parquet 的 base 特征不同，本模块将周线、月线指标直接写回对应 CSV。
周线与月线分别采用单遍计算；月线按两遍口径覆盖最终结果。
  第一遍：MA60/MA200 用 min_periods=1；MACD_Hist=(DIF-DEA)*2；
                     并产出 Vol_Low_50Pct/Vol_Change_Pct/MA60_85/MA60_180/
                     BB_Width_80Pct/Is_BW_Hot/Is_High_Bubble/Cross_Middle_Down/
                     Vol_High_200Pct 等「独有列」。
  第二遍（unified）：MA60/MA200 改用 min_periods=period（覆盖）；
                     ti.calculate_macd 追加 MACD/MACD_Signal 并把 MACD_Hist
                     覆盖为 (DIF-DEA)（单倍）；Relative_MA200/MA60_Slope/
                     MA200_Slope 基于新 MA 重算（覆盖）。
                     ※ 不触碰第一遍的独有列 → MA60_85/MA60_180 仍基于
                       min_periods=1 的旧 MA60（磁盘实证 MA60_180=39.735）。

列名/列序与磁盘一致（周线 MA10 在末尾、月线 MACD/MACD_Signal 在末尾，
均为历史追加产物，本模块显式按磁盘列序重排）。只负责「算」，落盘由 build_* 调
storage 层完成。
"""
from __future__ import annotations

import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from ..config import DATA_DIR, STOCK_DATA_ROOT
from ..storage import paths as P
from ..storage import csv_io

# ===========================================================
# 列契约（与磁盘 000001_weekly.csv / 000001_monthly.csv 表头一致）
# ===========================================================

PERIOD_BASE_COLS = ["timestamps", "open", "high", "low", "close", "volume", "amount"]

# 周线 32 指标（磁盘列序，MA10 末尾）
WEEKLY_INDICATOR_COLS = [
    "MA30", "MA100", "MA200", "MA30_Slope",
    "MA_Spread", "MA_Spread_Pct", "MA_Spread_Momentum", "MA_Spread_Accel",
    "MACD_DIF", "MACD_DEA", "MACD_Hist",
    "BB_Middle", "BB_Upper", "BB_Lower", "BB_Width",
    "MAVOL13", "BB_Width_20Pct", "Is_Warning",
    "Volume_Ratio", "Volume_Ratio_13", "Price_Change_Pct", "Is_Positive",
    "Amplitude", "Body_Ratio", "Upper_Shadow_Ratio", "Lower_Shadow_Ratio",
    "Is_Volume_Surge", "Is_Volume_Surge_13",
    "max_high_26w", "max_gain_26w", "pullback_from_high_26w",
    "MA10",
]
WEEKLY_OUTPUT_COLS = PERIOD_BASE_COLS + WEEKLY_INDICATOR_COLS

# 月线 34 指标（磁盘列序，MACD/MACD_Signal 末尾）
MONTHLY_INDICATOR_COLS = [
    "MA60", "MA200", "MACD_DIF", "MACD_DEA", "MACD_Hist",
    "BB_Middle", "BB_Upper", "BB_Lower", "BB_Width",
    "MAVOL5", "MAVOL20", "BB_Width_20Pct", "Is_BW_Ice",
    "Is_Deep_Break", "Touch_Lower", "Cross_Middle_Up", "Touch_Upper",
    "Relative_MA200", "Vol_3Y_Avg", "Vol_Ratio_3Y", "Vol_Low_50Pct",
    "Vol_Change_Pct", "MA60_Slope", "MA200_Slope", "Shrink_3M",
    "MA60_85", "MA60_180", "BB_Width_80Pct", "Is_BW_Hot", "Is_High_Bubble",
    "Cross_Middle_Down", "Vol_High_200Pct", "MACD", "MACD_Signal",
]
MONTHLY_OUTPUT_COLS = PERIOD_BASE_COLS + MONTHLY_INDICATOR_COLS


# ===========================================================
# 公共算子
# ===========================================================

def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def _pct_change(s: pd.Series, periods: int = 1) -> pd.Series:
    """计算 pct_change（保留其默认 fill_method='pad' 行为），仅屏蔽弃用告警。

    其他计算实现直接调用 Series.pct_change()，其默认填充行为在当前
    pandas 触发 FutureWarning；为与磁盘逐格一致，此处不改变计算语义，只抑制告警。
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        return s.pct_change(periods=periods)


def _prep(df: pd.DataFrame) -> pd.DataFrame:
    """标准化输入：转 datetime、按 timestamps 排序、重置索引、OHLCV 转 float。"""
    out = df.copy()
    if "timestamps" in out.columns:
        out["timestamps"] = pd.to_datetime(out["timestamps"], errors="coerce")
        out = out.sort_values("timestamps").reset_index(drop=True)
    for c in ("open", "high", "low", "close", "volume"):
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")
    return out


# ===========================================================
# 周线指标（实现 WeeklyIndicatorCalculator，单遍）
# ===========================================================

def _w_ma(df: pd.DataFrame, periods, min_periods=1) -> None:
    for p in periods:
        df[f"MA{p}"] = df["close"].rolling(window=p, min_periods=min_periods).mean()


def _w_ma30_slope(df: pd.DataFrame) -> None:
    if len(df) < 4:
        df["MA30_Slope"] = np.nan
        return
    if "MA30" not in df.columns:
        df["MA30"] = df["close"].rolling(window=30, min_periods=1).mean()
    slopes = []
    ma30 = df["MA30"]
    for i in range(len(df)):
        if i < 3:
            slopes.append(np.nan)
        else:
            cur = ma30.iloc[i]
            prev3 = ma30.iloc[i - 3:i].mean()
            slopes.append(bool(cur > prev3) if pd.notna(cur) and pd.notna(prev3) else np.nan)
    df["MA30_Slope"] = slopes


def _w_ma_spread(df: pd.DataFrame) -> None:
    if "MA30" not in df.columns or "MA100" not in df.columns:
        for c in ("MA_Spread", "MA_Spread_Pct", "MA_Spread_Momentum", "MA_Spread_Accel"):
            df[c] = np.nan
        return
    df["MA_Spread"] = df["MA30"] - df["MA100"]
    df["MA_Spread_Pct"] = np.where(df["MA100"] > 0, (df["MA_Spread"] / df["MA100"]) * 100, np.nan)
    df["MA_Spread_Momentum"] = df["MA_Spread"].diff()
    df["MA_Spread_Accel"] = df["MA_Spread_Momentum"].diff()


def _w_macd(df: pd.DataFrame, fast=13, slow=34, signal=9) -> None:
    dif = _ema(df["close"], fast) - _ema(df["close"], slow)
    df["MACD_DIF"] = dif
    df["MACD_DEA"] = _ema(dif, signal)
    df["MACD_Hist"] = 2 * (df["MACD_DIF"] - df["MACD_DEA"])


def _w_bollinger(df: pd.DataFrame, period=30, k=2.0) -> None:
    df["BB_Middle"] = df["close"].rolling(window=period).mean()
    std = df["close"].rolling(window=period).std()
    df["BB_Upper"] = df["BB_Middle"] + (k * std)
    df["BB_Lower"] = df["BB_Middle"] - (k * std)
    df["BB_Width"] = ((df["BB_Upper"] - df["BB_Lower"]) / df["BB_Middle"]) * 100


def _w_warning(df: pd.DataFrame, window=52, percentile=20) -> None:
    df["BB_Width_20Pct"] = df["BB_Width"].rolling(
        window=window, min_periods=window).quantile(percentile / 100)
    df["Is_Warning"] = df["BB_Width"] <= df["BB_Width_20Pct"]


def _w_volume_price(df: pd.DataFrame) -> None:
    vol = df["volume"]
    n = len(df)
    vr5, vr13 = [], []
    for i in range(n):
        if i < 5:
            vr5.append(np.nan)
        else:
            prev = vol.iloc[i - 5:i].mean()
            vr5.append(vol.iloc[i] / prev if prev > 0 else np.nan)
        if i < 13:
            vr13.append(np.nan)
        else:
            prev = vol.iloc[i - 13:i].mean()
            vr13.append(vol.iloc[i] / prev if prev > 0 else np.nan)
    df["Volume_Ratio"] = vr5
    df["Volume_Ratio_13"] = vr13
    df["Price_Change_Pct"] = ((df["close"] - df["open"]) / df["open"]) * 100
    df["Is_Positive"] = df["close"] > df["open"]
    df["Amplitude"] = ((df["high"] - df["low"]) / df["open"]) * 100
    range_hl = df["high"] - df["low"]
    body = (df["close"] - df["open"]).abs()
    df["Body_Ratio"] = np.where(range_hl > 0, (body / range_hl) * 100, np.nan)
    upper_shadow = df["high"] - df[["open", "close"]].max(axis=1)
    df["Upper_Shadow_Ratio"] = np.where(range_hl > 0, (upper_shadow / range_hl) * 100, np.nan)
    lower_shadow = df[["open", "close"]].min(axis=1) - df["low"]
    df["Lower_Shadow_Ratio"] = np.where(range_hl > 0, (lower_shadow / range_hl) * 100, np.nan)
    df["Is_Volume_Surge"] = df["Volume_Ratio"] > 1.5
    df["Is_Volume_Surge_13"] = df["Volume_Ratio_13"] > 1.5


def _w_26w_max_gain(df: pd.DataFrame) -> None:
    n = len(df)
    max_high = np.full(n, np.nan)
    max_gain = np.full(n, np.nan)
    pullback = np.full(n, np.nan)
    high = df["high"].to_numpy()
    close = df["close"].to_numpy()
    for i in range(n):
        start = max(0, i - 25)
        win_high = high[start:i + 1]
        win_close0 = close[start]
        if len(win_high) == 0:
            continue
        mh = np.nanmax(win_high)
        max_high[i] = mh
        if pd.notna(win_close0) and win_close0 > 0:
            max_gain[i] = ((mh - win_close0) / win_close0) * 100
        if pd.notna(mh) and pd.notna(close[i]) and mh > 0:
            pullback[i] = ((close[i] - mh) / mh) * 100
    df["max_high_26w"] = max_high
    df["max_gain_26w"] = max_gain
    df["pullback_from_high_26w"] = pullback


def _w_volume_ma(df: pd.DataFrame, period=13) -> None:
    df[f"MAVOL{period}"] = df["volume"].rolling(window=period, min_periods=1).mean()


class WeeklyIndicatorCalculator:
    """公开计算接口包装；算法复用本 Module，不加载旧代码。"""

    def __init__(self, base_dir=DATA_DIR):
        self.base_dir = base_dir
        self.success_count = self.fail_count = self.skip_count = 0
        self.failed_stocks = []

    def calculate_ma(self, df, periods=(10, 30, 100, 200)):
        _w_ma(df, periods)
        return df

    def calculate_ma30_slope(self, df):
        _w_ma30_slope(df)
        return df

    def calculate_ma_spread_and_distance(self, df):
        _w_ma_spread(df)
        return df

    def calculate_macd(self, df, fast=13, slow=34, signal=9):
        _w_macd(df, fast, slow, signal)
        return df

    def calculate_bollinger_bands(self, df, period=30, std_multiplier=2.0):
        _w_bollinger(df, period, std_multiplier)
        return df

    def calculate_volume_ma(self, df, period=13):
        _w_volume_ma(df, period)
        return df

    def calculate_warning_signal(self, df, window=52, percentile=20):
        _w_warning(df, window, percentile)
        return df

    def calculate_volume_price_indicators(self, df):
        missing = [c for c in ("open", "high", "low", "close", "volume") if c not in df]
        if missing:
            print(f"警告: 缺少必要列 {missing}，跳过量价指标计算")
            return df
        _w_volume_price(df)
        return df

    def calculate_26w_max_gain(self, df):
        if "timestamps" in df:
            df = df.sort_values("timestamps").reset_index(drop=True)
        _w_26w_max_gain(df)
        return df

    def process_single_stock(self, file_path):
        try:
            with csv_io.transaction(file_path):
                df = csv_io.read_kline_csv(file_path, parse_date=False)
                if "close" not in df or "volume" not in df:
                    return False, "缺少必要列(close/volume)"
                if "timestamps" in df:
                    df["timestamps"] = pd.to_datetime(df["timestamps"], errors="raise")
                for calculate in (self.calculate_ma, self.calculate_ma30_slope,
                                  self.calculate_ma_spread_and_distance, self.calculate_macd,
                                  self.calculate_bollinger_bands, self.calculate_volume_ma,
                                  self.calculate_warning_signal, self.calculate_volume_price_indicators,
                                  self.calculate_26w_max_gain):
                    df = calculate(df)
                csv_io.write_kline_csv(df, file_path, period="weekly")
            return True, "成功"
        except Exception as exc:
            return False, type(exc).__name__

    def batch_process_all_stocks(self):
        files = self._find_weekly_files()
        if not files:
            print("未找到周线数据文件")
            return
        for file_path in files:
            ok, message = self.process_single_stock(file_path)
            if ok:
                self.success_count += 1
            else:
                self.fail_count += 1
                self.failed_stocks.append(f"{self._extract_stock_code(file_path)}: {message}")
        self._print_summary(len(files))

    def _find_weekly_files(self):
        base = Path(self.base_dir)
        files = sorted((base / "stock_data").glob("*/周线/*_weekly.csv"))
        return [str(p) for p in (files or sorted(base.glob("*_weekly.csv")))]

    def _extract_stock_code(self, file_path):
        return Path(file_path).name.replace("_weekly.csv", "").split("_")[0]

    def _print_summary(self, total):
        print(f"周线处理：目标 {total}，成功 {self.success_count}，失败 {self.fail_count}")
        for failure in self.failed_stocks[:10]:
            print(failure)


def compute_weekly_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """输入含 base7（timestamps+OHLCV+amount）的周线帧，返回按磁盘列序补齐 32 指标的帧。"""
    out = _prep(df)
    _w_ma(out, [10, 30, 100, 200])          # min_periods=1
    _w_ma30_slope(out)
    _w_ma_spread(out)
    _w_macd(out, 13, 34, 9)
    _w_bollinger(out, 30, 2.0)
    _w_volume_ma(out, 13)
    _w_warning(out, 52, 20)
    _w_volume_price(out)
    _w_26w_max_gain(out)
    cols = [c for c in WEEKLY_OUTPUT_COLS if c in out.columns]
    cols += [c for c in df.columns if c not in cols]
    return out[cols]


# ===========================================================
# 月线指标（两遍计算）
# ===========================================================

def _m_pass_base(df: pd.DataFrame) -> None:
    """第一遍：基础月线指标。"""
    # 1. MA（min_periods=1）
    for p in (60, 200):
        df[f"MA{p}"] = df["close"].rolling(window=p, min_periods=1).mean()
    # 2. MACD(12,26,9)，Hist=(DIF-DEA)*2
    dif = _ema(df["close"], 12) - _ema(df["close"], 26)
    df["MACD_DIF"] = dif
    df["MACD_DEA"] = _ema(dif, 9)
    df["MACD_Hist"] = (df["MACD_DIF"] - df["MACD_DEA"]) * 2
    # 3. 布林带(20,2)
    df["BB_Middle"] = df["close"].rolling(window=20).mean()
    std = df["close"].rolling(window=20).std()
    df["BB_Upper"] = df["BB_Middle"] + 2.0 * std
    df["BB_Lower"] = df["BB_Middle"] - 2.0 * std
    df["BB_Width"] = ((df["BB_Upper"] - df["BB_Lower"]) / df["BB_Middle"]) * 100
    # 4. 成交量均线
    for p in (5, 20):
        df[f"MAVOL{p}"] = df["volume"].rolling(window=p, min_periods=1).mean()
    # 5. 带宽分位数 + 冰点
    df["BB_Width_20Pct"] = df["BB_Width"].rolling(window=20, min_periods=20).quantile(0.2)
    df["Is_BW_Ice"] = df["BB_Width"] <= df["BB_Width_20Pct"]
    # 6. 布林带信号
    df["Is_Deep_Break"] = df["close"] < df["BB_Lower"]
    df["Touch_Lower"] = (df["low"] <= df["BB_Lower"]) & (df["close"] > df["BB_Lower"])
    prev_close = df["close"].shift(1)
    prev_mid = df["BB_Middle"].shift(1)
    df["Cross_Middle_Up"] = (prev_close < prev_mid) & (df["close"] > df["BB_Middle"])
    df["Touch_Upper"] = df["high"] >= df["BB_Upper"]
    # 7. 相对 MA200
    df["Relative_MA200"] = np.where(
        df["MA200"] > 0, ((df["close"] - df["MA200"]) / df["MA200"]) * 100, np.nan)
    # 8. 成交量指标
    df["Vol_3Y_Avg"] = df["volume"].rolling(window=36, min_periods=1).mean()
    df["Vol_Ratio_3Y"] = np.where(
        df["Vol_3Y_Avg"] > 0, df["volume"] / df["Vol_3Y_Avg"], np.nan)
    vol_50 = df["volume"].rolling(window=36, min_periods=1).quantile(0.5)
    df["Vol_Low_50Pct"] = df["volume"] < vol_50
    df["Vol_Change_Pct"] = _pct_change(df["volume"]) * 100
    # 9. MA 斜率
    df["MA60_Slope"] = _pct_change(df["MA60"], 3) * 100
    df["MA200_Slope"] = _pct_change(df["MA200"], 3) * 100
    # 10. 缩窄信号
    bb_avg_3m = df["BB_Width"].shift(1).rolling(window=3, min_periods=3).mean()
    df["Shrink_3M"] = df["BB_Width"] < bb_avg_3m
    # 11. 额外布林带指标（基于本遍 min_periods=1 的 MA60）
    df["MA60_85"] = df["MA60"].rolling(window=20, min_periods=20).quantile(0.85)
    df["MA60_180"] = df["MA60"] * 1.8
    df["BB_Width_80Pct"] = df["BB_Width"].rolling(window=20, min_periods=20).quantile(0.8)
    df["Is_BW_Hot"] = df["BB_Width"] >= df["BB_Width_80Pct"]
    df["Is_High_Bubble"] = df["close"] > df["MA60_180"]
    df["Cross_Middle_Down"] = (prev_close > prev_mid) & (df["close"] < df["BB_Middle"])
    df["Vol_High_200Pct"] = df["volume"] > (df["MAVOL20"] * 2)


def _m_pass_unified(df: pd.DataFrame) -> None:
    """第二遍：统一月线指标（覆盖 MA/MACD_Hist/斜率，追加 MACD）。

    仅覆盖本遍重算的列；第一遍独有列（Vol_Low_50Pct/Vol_Change_Pct/MA60_85/
    MA60_180/BB_Width_80Pct/Is_BW_Hot/Is_High_Bubble/Cross_Middle_Down/
    Vol_High_200Pct）保持不变。
    """
    # MA（min_periods=period，覆盖）
    for p in (60, 200):
        df[f"MA{p}"] = df["close"].rolling(window=p, min_periods=p).mean()
    # TechnicalIndicators.calculate_macd：MACD/MACD_Signal/MACD_Hist(单倍，覆盖)
    df["MACD"] = _ema(df["close"], 12) - _ema(df["close"], 26)
    df["MACD_Signal"] = _ema(df["MACD"], 9)
    df["MACD_Hist"] = df["MACD"] - df["MACD_Signal"]
    # 布林带（同式重算）
    df["BB_Middle"] = df["close"].rolling(window=20).mean()
    std = df["close"].rolling(window=20).std()
    df["BB_Upper"] = df["BB_Middle"] + 2.0 * std
    df["BB_Lower"] = df["BB_Middle"] - 2.0 * std
    df["BB_Width"] = ((df["BB_Upper"] - df["BB_Lower"]) / df["BB_Middle"]) * 100
    # 成交量均线
    for p in (5, 20):
        df[f"MAVOL{p}"] = df["volume"].rolling(window=p, min_periods=1).mean()
    # 带宽分位数 + 冰点
    df["BB_Width_20Pct"] = df["BB_Width"].rolling(window=20, min_periods=20).quantile(0.2)
    df["Is_BW_Ice"] = df["BB_Width"] <= df["BB_Width_20Pct"]
    # 布林带信号
    df["Is_Deep_Break"] = df["close"] < df["BB_Lower"]
    df["Touch_Lower"] = (df["low"] <= df["BB_Lower"]) & (df["close"] > df["BB_Lower"])
    prev_close = df["close"].shift(1)
    prev_mid = df["BB_Middle"].shift(1)
    df["Cross_Middle_Up"] = (prev_close < prev_mid) & (df["close"] > df["BB_Middle"])
    df["Touch_Upper"] = df["high"] >= df["BB_Upper"]
    # 相对 MA200（基于新 MA200，覆盖）
    df["Relative_MA200"] = np.where(
        df["MA200"] > 0, ((df["close"] - df["MA200"]) / df["MA200"]) * 100, np.nan)
    # 成交量指标
    df["Vol_3Y_Avg"] = df["volume"].rolling(window=36, min_periods=1).mean()
    df["Vol_Ratio_3Y"] = np.where(
        df["Vol_3Y_Avg"] > 0, df["volume"] / df["Vol_3Y_Avg"], np.nan)
    # MA 斜率（基于新 MA，覆盖）
    df["MA60_Slope"] = _pct_change(df["MA60"], 3) * 100
    df["MA200_Slope"] = _pct_change(df["MA200"], 3) * 100
    # 缩窄信号
    bb_avg_3m = df["BB_Width"].shift(1).rolling(window=3, min_periods=3).mean()
    df["Shrink_3M"] = df["BB_Width"] < bb_avg_3m


def compute_monthly_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """输入含 base7 的月线帧，两遍计算后按磁盘列序补齐 34 指标。"""
    out = _prep(df)
    _m_pass_base(out)
    _m_pass_unified(out)
    cols = [c for c in MONTHLY_OUTPUT_COLS if c in out.columns]
    cols += [c for c in df.columns if c not in cols]
    return out[cols]


# ===========================================================
# 落盘编排（读 CSV → 计算 → 写回，计算周期指标 process_single_stock）
# ===========================================================

_COMPUTE = {
    "weekly": compute_weekly_indicators,
    "monthly": compute_monthly_indicators,
}


def build_period_one(code: str, name: Optional[str] = None, period: str = "weekly",
                     root: Path = STOCK_DATA_ROOT) -> dict:
    """单股某周期（weekly|monthly）指标计算并写回原 CSV。

    返回 {'code','period','ok','skip','rows'[,'err']}。CSV 不存在时 skip。
    """
    period = str(period).lower()
    if period not in _COMPUTE:
        return {"code": code, "period": period, "ok": False, "skip": False,
                "rows": 0, "err": f"unsupported_period:{period}"}
    folder = P.find_folder_by_code(code, root=root)
    if folder is None:
        return {"code": code, "period": period, "ok": False, "skip": True,
                "rows": 0, "err": "no_folder"}
    csv_path = P.kline_csv(code, name or folder.name.split("_", 1)[-1], period, root)
    if not Path(csv_path).exists():
        return {"code": code, "period": period, "ok": False, "skip": True,
                "rows": 0, "err": "no_csv"}
    try:
        with csv_io.transaction(csv_path):
            df = csv_io.read_kline_csv(csv_path, parse_date=False)
            if "close" not in df.columns or "volume" not in df.columns:
                return {"code": code, "period": period, "ok": False, "skip": False,
                        "rows": 0, "err": "missing_close_volume"}
            out = _COMPUTE[period](df)
            csv_io.write_kline_csv(out, csv_path, period=period, date_col="timestamps")
        return {"code": code, "period": period, "ok": True, "skip": False, "rows": len(out)}
    except Exception as e:  # noqa: BLE001
        return {"code": code, "period": period, "ok": False, "skip": False,
                "rows": 0, "err": str(e)[:200]}


def build_weekly_one(code: str, name: Optional[str] = None,
                     root: Path = STOCK_DATA_ROOT) -> dict:
    return build_period_one(code, name, "weekly", root)


def build_monthly_one(code: str, name: Optional[str] = None,
                      root: Path = STOCK_DATA_ROOT) -> dict:
    return build_period_one(code, name, "monthly", root)


def _build_period_worker(args):
    """单股周期指标重建（多进程 worker）：与串行调用同一 build_period_one，保证 bit 一致。"""
    code, period, root_str = args
    return build_period_one(code, None, period, Path(root_str))


def build_all(period: str = "weekly", root: Path = STOCK_DATA_ROOT,
              limit: Optional[int] = None, verbose: bool = True,
              workers: int = 8) -> dict:
    """遍历 data/stock_data 下全部股票，重建 weekly|monthly 指标。

    workers>1 时用 ProcessPoolExecutor 多进程并行 build_period_one（纯本地 CPU，不碰配额）；
    每股读写独立 CSV，落盘与串行 bit 一致（同一 build_period_one）；ok/skip/fail 为顺序无关
    求和，与串行一致。workers<=1 退回串行（逐位保留原行为）。
    """
    period = str(period).lower()
    if period not in _COMPUTE:
        raise ValueError(f"unsupported period: {period}")
    folders = [folder for _, _, folder in P.iter_stock_folders(root)]
    if limit:
        folders = folders[:limit]
    total = len(folders)
    codes = [P.normalize_code(folder.name.split("_")[0]) for folder in folders]
    ok = skip = fail = 0
    errors = []

    def _tally(r):
        nonlocal ok, skip, fail
        if r.get("skip"):
            skip += 1
        elif r.get("ok"):
            ok += 1
        else:
            fail += 1
            if len(errors) < 20:
                errors.append((r.get("code"), r.get("err")))

    if workers and workers > 1 and total > 1:
        tasks = [(c, period, str(root)) for c in codes]
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_build_period_worker, t) for t in tasks]
            for i, fut in enumerate(as_completed(futures), 1):
                _tally(fut.result())
                if verbose and (i % 200 == 0 or i == total):
                    print(f"  [{i}/{total}] 成功 {ok}  跳过 {skip}  失败 {fail}")
    else:
        for i, code in enumerate(codes, 1):
            _tally(build_period_one(code, None, period, root))
            if verbose and (i % 200 == 0 or i == total):
                print(f"  [{i}/{total}] 成功 {ok}  跳过 {skip}  失败 {fail}")
    return {"total": total, "ok": ok, "skip": skip, "fail": fail, "errors": errors}

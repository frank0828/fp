# -*- coding: utf-8 -*-
"""
实时采集与日线合成。

两块能力（均只在盘中生效，非交易时段/依赖不可达时优雅退出）：
  A. 实时日线合成（synth_one / synth_many）
     读本地 1min CSV → 聚合今日 OHLCV → 拼历史日线 → 算指标 → 输出当日一行
     路径 data/stock_data/{code}_{name}/日线_实时/{prefix}{code}_daily_rt.csv（25 列，%.4f）
     ★离线可测：仅依赖本地 1min + 日线 CSV，无需联网。
  B. 实时分钟轮询（minute_poll_once / run_realtime_minute）
     mootdx 轮询检测新完成 bar → 追加到 {period}min/{prefix}{code}.csv（复用 minute_kline 契约）
     ★依赖 mootdx（通达信 TCP），本环境不可达时优雅 SKIP，仅做离线结构测试。

复权：不复权（bfq.md）。指标列名独立于 features base（见 config.REALTIME_OUTPUT_COLS 注释）。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from ..config import (
    STOCK_DATA_ROOT,
    CSV_ENCODING,
    REALTIME_OUT_SUBDIR,
    REALTIME_PERIOD,
    REALTIME_REFRESH_SEC,
    REALTIME_MIN_INTERVALS,
    REALTIME_DEFAULT_STOCKS,
    REALTIME_HIST_COLS,
    REALTIME_OUTPUT_COLS,
    REALTIME_FLOAT_FMT,
)
from ..storage import paths, csv_io
from . import base as cbase
from .base import CollectResult


# ============================================================
# 交易时段判断（实时采集与日线合成）
# ============================================================
def is_trading_time(now: Optional[datetime] = None) -> bool:
    """是否在交易时段（9:25-11:31, 12:59-15:01，工作日）。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    t = now.hour * 100 + now.minute
    return (925 <= t <= 1131) or (1259 <= t <= 1501)


def is_after_close(now: Optional[datetime] = None) -> bool:
    """是否已过收盘（周末恒 True；工作日 15:05 后 True）。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return True
    return (now.hour * 100 + now.minute) > 1505


# ============================================================
# A. 实时日线合成
# ============================================================
def _load_history_daily(code6, name, root) -> Optional[pd.DataFrame]:
    """读历史日线（REALTIME_HIST_COLS）：timestamps→%Y-%m-%d 字符串，数值化，去 close 缺失行。"""
    path = paths.daily_csv(code6, name, root)
    if not Path(path).exists():
        return None
    try:
        df = csv_io.read_kline_csv(path, parse_date=True)
    except Exception:
        return None
    if df is None or df.empty or "timestamps" not in df.columns:
        return None
    cols = [c for c in REALTIME_HIST_COLS if c in df.columns]
    df = df[cols].copy()
    df["timestamps"] = pd.to_datetime(df["timestamps"], errors="coerce").dt.strftime("%Y-%m-%d")
    for c in ("open", "high", "low", "close", "volume", "amount"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["close"]).reset_index(drop=True)
    return df if not df.empty else None


def _load_today_minute(code6, name, root, today_str, auto_latest: bool = False):
    """读今日 1min（中文列 CSV → 标准列），返回 (df, actual_date) 或 (None, None)。

    auto_latest=True：指定日期无数据时 fallback 到 CSV 最近一天（测试/离线用）。
    """
    path = paths.minute_csv(code6, name, REALTIME_PERIOD, root)
    if not Path(path).exists():
        return None, None
    try:
        df = csv_io.read_minute_csv(path)
    except Exception:
        return None, None
    if df is None or df.empty or "timestamps" not in df.columns:
        return None, None
    df = df.copy()
    df["timestamps"] = pd.to_datetime(df["timestamps"], errors="coerce")
    df = df.dropna(subset=["timestamps"]).reset_index(drop=True)
    if df.empty:
        return None, None
    df["_d"] = df["timestamps"].dt.strftime("%Y-%m-%d")

    actual = today_str
    sub = df[df["_d"] == today_str]
    if sub.empty:
        if not auto_latest:
            return None, None
        actual = df["_d"].max()
        sub = df[df["_d"] == actual]
        if sub.empty:
            return None, None
    for c in ("open", "high", "low", "close", "volume", "amount"):
        if c in sub.columns:
            sub[c] = pd.to_numeric(sub[c], errors="coerce")
    sub = sub.dropna(subset=["close"]).reset_index(drop=True)
    if sub.empty:
        return None, None
    return sub, actual


def _synthesize_today_bar(min_df: pd.DataFrame, actual_date: str) -> Optional[dict]:
    """把今日全部 1min bar 聚合成一行日线 OHLCV（含 _last_minute 元信息）。"""
    if min_df is None or min_df.empty:
        return None
    last_ts = pd.to_datetime(min_df["timestamps"]).iloc[-1]
    amount = float(min_df["amount"].sum()) if "amount" in min_df.columns else 0.0
    return {
        "timestamps": actual_date,
        "open": float(min_df["open"].iloc[0]),
        "high": float(min_df["high"].max()),
        "low": float(min_df["low"].min()),
        "close": float(min_df["close"].iloc[-1]),
        "volume": float(min_df["volume"].sum()),
        "amount": amount,
        "_last_minute": last_ts.strftime("%Y-%m-%d %H:%M"),
    }


def calc_rt_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """实时指标（MACD/KDJ/RSI/BOLL/MA），实时指标计算。

    ★列名独立于 features base（MACD/KDJ_K/RSI_6/BOLL_UPPER/MA_5），仅用于 日线_实时 输出。
    输入 df 须含 open/high/low/close（时间升序）；就地添加指标列并返回。
    """
    close = df["close"]
    high = df["high"]
    low = df["low"]

    # MACD (12, 26, 9)
    ema_fast = close.ewm(span=12, adjust=False).mean()
    ema_slow = close.ewm(span=26, adjust=False).mean()
    df["MACD"] = ema_fast - ema_slow
    df["MACD_Signal"] = df["MACD"].ewm(span=9, adjust=False).mean()
    df["MACD_Hist"] = df["MACD"] - df["MACD_Signal"]

    # KDJ (9, 3, 3)
    n = 9
    low_n = low.rolling(window=n, min_periods=1).min()
    high_n = high.rolling(window=n, min_periods=1).max()
    rng = (high_n - low_n).replace(0, np.nan)
    rsv = ((close - low_n) / rng * 100).fillna(50)
    df["KDJ_K"] = rsv.ewm(com=2, adjust=False).mean()
    df["KDJ_D"] = df["KDJ_K"].ewm(com=2, adjust=False).mean()
    df["KDJ_J"] = 3 * df["KDJ_K"] - 2 * df["KDJ_D"]

    # RSI (6, 12, 24)
    delta = close.diff()
    gain_raw = delta.where(delta > 0, 0)
    loss_raw = (-delta).where(delta < 0, 0)
    for period in (6, 12, 24):
        gain = gain_raw.rolling(window=period, min_periods=1).mean()
        loss = loss_raw.rolling(window=period, min_periods=1).mean()
        rs = gain / loss.replace(0, np.nan)
        df[f"RSI_{period}"] = 100 - (100 / (1 + rs))

    # BOLL (20, 2)
    df["BOLL_MID"] = close.rolling(window=20, min_periods=1).mean()
    boll_std = close.rolling(window=20, min_periods=1).std().fillna(0)
    df["BOLL_UPPER"] = df["BOLL_MID"] + 2 * boll_std
    df["BOLL_LOWER"] = df["BOLL_MID"] - 2 * boll_std

    # MA (5, 10, 20, 60)
    for period in (5, 10, 20, 60):
        df[f"MA_{period}"] = close.rolling(window=period, min_periods=1).mean()

    return df


def synth_one(
    code,
    name: Optional[str] = None,
    root=STOCK_DATA_ROOT,
    today_str: Optional[str] = None,
    intraday: Optional[bool] = None,
    auto_latest: bool = False,
    hist: Optional[pd.DataFrame] = None,
    verbose: bool = True,
) -> CollectResult:
    """单只股票一轮实时日线合成 → 写 日线_实时/{prefix}{code}_daily_rt.csv（25 列，%.4f）。

    :param intraday: None=按 is_trading_time() 自动判定；写 is_intraday 列
    :param auto_latest: True 时今日无 1min 数据则 fallback 到最近一天（测试/离线）
    :param hist: 预加载的历史日线缓存（批量时复用，避免重复读盘）
    """
    code6 = paths.normalize_code(code)
    if name is None:
        name = cbase.resolve_name(code6, root, use_source=False)
    r = CollectResult(code=code6, name=name, period="realtime_synth")
    out_path = paths.realtime_synth_csv(code6, name, root)
    r.csv_path = str(out_path)
    today_str = today_str or datetime.now().strftime("%Y-%m-%d")
    intraday = is_trading_time() if intraday is None else intraday

    if hist is None:
        hist = _load_history_daily(code6, name, root)
    if hist is None or hist.empty:
        r.ok = False
        r.message = "无历史日线"
        if verbose:
            print(f"  \u26a0\ufe0f [{code6} synth] {r.message}")
        return r

    min_df, actual_date = _load_today_minute(code6, name, root, today_str, auto_latest)
    if min_df is None or min_df.empty:
        r.ok = False
        r.message = "无今日1min数据"
        if verbose and auto_latest:
            print(f"  \u26a0\ufe0f [{code6} synth] {r.message}")
        return r

    bar = _synthesize_today_bar(min_df, actual_date)
    if bar is None:
        r.ok = False
        r.message = "聚合失败"
        return r
    last_minute = bar.pop("_last_minute")

    # 拼历史 + 今日（历史末尾若已是当日则替换，避免重复）
    full = hist.iloc[:-1].copy() if hist["timestamps"].iloc[-1] == actual_date else hist.copy()
    full = pd.concat([full, pd.DataFrame([bar])], ignore_index=True)
    full = calc_rt_indicators(full)

    last = full.iloc[-1].to_dict()
    last["update_time"] = last_minute
    last["is_intraday"] = intraday
    out_df = pd.DataFrame([last])[REALTIME_OUTPUT_COLS]
    csv_io.write_raw_csv(out_df, out_path, float_format=REALTIME_FLOAT_FMT)

    r.ok = True
    r.rows_after = 1
    r.added = 1
    r.message = (f"close={last['close']:.2f} MACD={last['MACD']:.4f} "
                 f"K={last['KDJ_K']:.1f} D={last['KDJ_D']:.1f} @{last_minute}")
    if verbose:
        print(f"  \U0001f4ca [{code6} synth] {r.message}")
    return r


def synth_many(
    codes: Optional[List[str]] = None,
    root=STOCK_DATA_ROOT,
    today_str: Optional[str] = None,
    intraday: Optional[bool] = None,
    auto_latest: bool = False,
    verbose: bool = True,
) -> dict:
    """多只股票一轮合成（默认 REALTIME_DEFAULT_STOCKS）。返回 {total, success, fail, results}。

    启动时一次性加载历史日线缓存（实现 init_history_cache），批量复用。
    """
    stocks = _resolve_stocks(codes, root)
    today_str = today_str or datetime.now().strftime("%Y-%m-%d")
    hist_cache: Dict[str, pd.DataFrame] = {}
    for code6, name in stocks.items():
        h = _load_history_daily(code6, name, root)
        if h is not None:
            hist_cache[code6] = h
    results: List[CollectResult] = []
    for code6, name in stocks.items():
        results.append(synth_one(code6, name, root, today_str, intraday,
                                 auto_latest, hist_cache.get(code6), verbose))
    success = sum(1 for x in results if x.ok)
    if verbose:
        print(f"\u5b9e\u65f6\u65e5\u7ebf\u5408\u6210\uff1a\u6210\u529f {success}/{len(results)}")
    return {"total": len(results), "success": success, "fail": len(results) - success, "results": results}


def _resolve_stocks(codes: Optional[List[str]], root) -> Dict[str, str]:
    """把 6 位代码列表解析为 {code: 目录名}；空则用默认名单（实现 resolve_stocks/find_stock_dir）。"""
    if not codes:
        return dict(REALTIME_DEFAULT_STOCKS)
    out: Dict[str, str] = {}
    for c in codes:
        code6 = paths.normalize_code(c)
        folder = paths.find_folder_by_code(code6, root)
        if folder is not None:
            out[code6] = folder.name
        elif code6 in REALTIME_DEFAULT_STOCKS:
            out[code6] = REALTIME_DEFAULT_STOCKS[code6]
    return out


# ============================================================
# B. 实时分钟轮询（mootdx，实时分钟采集）
# ============================================================
def _recent_bars(code6, period: str, offset: int = 10) -> Optional[pd.DataFrame]:
    """拉最近 offset 根 bar（标准英文列）。mootdx 不可达/空返回 None。"""
    try:
        from ..sources import mootdx_src
        if not mootdx_src.is_available():
            return None
        return mootdx_src.fetch_recent(code6, period, offset=offset)
    except Exception:
        return None


def minute_check_append(code6, name, period: str, root, verbose: bool = True) -> int:
    """检查单只单周期是否有新完成 bar，有则追加（实现 check_and_append）。返回新增根数。

    排除当前未完成 bar：若最后一根 bar 起始时间 + period 分钟 > now，则丢弃最后一根。
    """
    period = str(period)
    csv_path = paths.minute_csv(code6, name, period, root)
    from . import minute_kline
    last_dt, _n = minute_kline._read_existing_minute(csv_path)

    std = _recent_bars(code6, period, offset=10)
    if std is None or std.empty:
        return 0
    std = std.copy()
    std["timestamps"] = pd.to_datetime(std["timestamps"], errors="coerce")
    std = std.dropna(subset=["timestamps"]).sort_values("timestamps").reset_index(drop=True)
    if std.empty:
        return 0

    # 排除最后一根未完成 bar（bar 起始 + 周期分钟 > 当前时间）
    now = pd.Timestamp.now()
    if std["timestamps"].iloc[-1] + pd.Timedelta(minutes=int(period)) > now:
        std = std.iloc[:-1]
    if std.empty:
        return 0

    if last_dt is not None:
        std = std[std["timestamps"] > last_dt]
    if std.empty:
        return 0

    csv_io.append_minute_csv(std, csv_path)
    count = len(std)
    if verbose:
        latest = std["timestamps"].iloc[-1].strftime("%Y-%m-%d %H:%M")
        print(f"  \U0001f4ca [{code6}-{period}min] +{count}\u6839  \u6700\u65b0: {latest}")
    return count


def minute_backfill(stocks: Dict[str, str], periods: List[str], root, verbose: bool = True) -> int:
    """启动时回溯补齐缺口：拉 800 根填补本地与当前时间的空缺（实现 backfill_gaps）。"""
    if verbose:
        print("\n--- \u56de\u6eaf\u8865\u9f50\u7f3a\u53e3 ---")
    total = 0
    for code6, name in stocks.items():
        for period in periods:
            csv_path = paths.minute_csv(code6, name, period, root)
            from . import minute_kline
            last_dt, _n = minute_kline._read_existing_minute(csv_path)
            std = _recent_bars(code6, period, offset=800)
            if std is None or std.empty:
                if verbose:
                    print(f"  \u26a0\ufe0f [{code6}-{period}min] \u56de\u6eaf\u62c9\u53d6\u5931\u8d25")
                continue
            std = std.copy()
            std["timestamps"] = pd.to_datetime(std["timestamps"], errors="coerce")
            std = std.dropna(subset=["timestamps"]).sort_values("timestamps").reset_index(drop=True)
            if last_dt is not None:
                std = std[std["timestamps"] > last_dt]
            if std.empty:
                if verbose:
                    print(f"  \u2705 [{code6}-{period}min] \u65e0\u7f3a\u53e3")
                continue
            csv_io.append_minute_csv(std, csv_path)
            total += len(std)
            if verbose:
                first = std["timestamps"].iloc[0].strftime("%Y-%m-%d %H:%M")
                latest = std["timestamps"].iloc[-1].strftime("%Y-%m-%d %H:%M")
                print(f"  \U0001f4e5 [{code6}-{period}min] \u56de\u6eaf\u8865\u9f50 {len(std)} \u6839 [{first} \u2192 {latest}]")
            time.sleep(0.3)
    if verbose:
        print(f"--- \u56de\u6eaf\u5b8c\u6210\uff0c\u5171\u8865\u9f50 {total} \u6839 ---\n")
    return total


def minute_poll_once(stocks: Dict[str, str], periods: List[str], root, verbose: bool = True) -> int:
    """执行一轮实时分钟采集（实现 run_once）。返回本轮新增总根数。"""
    total = 0
    for code6, name in stocks.items():
        for period in periods:
            total += minute_check_append(code6, name, period, root, verbose)
    return total


def run_realtime_minute(
    codes: Optional[List[str]] = None,
    periods: Optional[List[str]] = None,
    root=STOCK_DATA_ROOT,
    test_mode: bool = False,
    verbose: bool = True,
) -> int:
    """实时分钟采集主循环（实时分钟采集.main）。

    test_mode=True：回溯补齐 + 执行一轮即退出（不等交易时段）；
    否则循环等待交易时段轮询，收盘后执行最后一轮退出。返回累计新增根数。
    """
    stocks = _resolve_stocks(codes, root)
    if not stocks:
        if verbose:
            print("\u274c \u65e0\u53ef\u91c7\u96c6\u80a1\u7968")
        return 0
    periods = [str(p) for p in (periods or list(REALTIME_MIN_INTERVALS.keys()))]
    min_interval = min(REALTIME_MIN_INTERVALS.get(p, 15) for p in periods)
    if verbose:
        print(f"  \u80a1\u7968: {list(stocks.keys())} | \u5468\u671f: {periods} | \u8f6e\u8be2\u95f4\u9694: {min_interval}s")

    total = minute_backfill(stocks, periods, root, verbose)
    if test_mode:
        total += minute_poll_once(stocks, periods, root, verbose)
        return total

    rounds = 0
    while True:
        now = datetime.now()
        if is_after_close(now):
            if verbose:
                print(f"\n[{now:%H:%M:%S}] \u5df2\u6536\u76d8\uff0c\u6267\u884c\u6700\u540e\u4e00\u8f6e...")
            total += minute_poll_once(stocks, periods, root, verbose)
            break
        if not is_trading_time(now):
            time.sleep(10)
            continue
        rounds += 1
        n = minute_poll_once(stocks, periods, root, verbose)
        total += n
        if n == 0 and verbose and rounds % 20 == 0:
            print(f"  \U0001f493 [{now:%H:%M:%S}] \u8fd0\u884c\u4e2d... \u65e0\u65b0 bar")
        time.sleep(min_interval)
    return total


def run_realtime_synth(
    codes: Optional[List[str]] = None,
    root=STOCK_DATA_ROOT,
    interval: int = REALTIME_REFRESH_SEC,
    test_mode: bool = False,
    once: bool = False,
    verbose: bool = True,
) -> int:
    """实时日线合成主循环（实时日线合成）。

    test_mode/once=True：执行一轮即退出（test_mode 下 auto_latest 允许 fallback 最近一天）；
    否则循环等待交易时段刷新，收盘后固化今日 bar（is_intraday=False）退出。返回累计成功轮次。
    """
    stocks = _resolve_stocks(codes, root)
    if not stocks:
        if verbose:
            print("\u274c \u65e0\u53ef\u5904\u7406\u80a1\u7968")
        return 0
    interval = max(5, int(interval))
    hist_cache: Dict[str, pd.DataFrame] = {}
    for code6, name in stocks.items():
        h = _load_history_daily(code6, name, root)
        if h is not None:
            hist_cache[code6] = h
    if not hist_cache:
        if verbose:
            print("\u274c \u6ca1\u6709\u4efb\u4f55\u80a1\u7968\u6709\u5386\u53f2\u65e5\u7ebf\uff0c\u65e0\u6cd5\u5408\u6210")
        return 0

    def _one_round(auto_latest: bool, intraday: Optional[bool]) -> int:
        today = datetime.now().strftime("%Y-%m-%d")
        ok = 0
        for code6, name in stocks.items():
            res = synth_one(code6, name, root, today, intraday, auto_latest,
                            hist_cache.get(code6), verbose)
            ok += 1 if res.ok else 0
        return ok

    if test_mode or once:
        n = _one_round(test_mode, is_trading_time())
        if verbose:
            print(f"\n\u2705 \u5b8c\u6210\uff1a{n}/{len(stocks)} \u53ea\u6210\u529f\u8f93\u51fa")
        return n

    total_ok = 0
    rounds = 0
    finalized = False
    while True:
        now = datetime.now()
        if is_after_close(now):
            if not finalized:
                if verbose:
                    print(f"\n[{now:%H:%M:%S}] \u5df2\u6536\u76d8\uff0c\u56fa\u5316\u4eca\u65e5 bar...")
                _one_round(False, False)
                finalized = True
            break
        if not is_trading_time(now):
            time.sleep(10)
            continue
        rounds += 1
        n = _one_round(False, True)
        total_ok += n
        if n == 0 and verbose and rounds % 20 == 0:
            print(f"  \U0001f493 [{now:%H:%M:%S}] \u7b2c {rounds} \u8f6e\uff0c\u65e0\u66f4\u65b0")
        time.sleep(interval)
    return total_ok

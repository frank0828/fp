# -*- coding: utf-8 -*-
"""
每日指标采集（实现 collect_daily_indicators.py，pro.daily_basic 18 列）。

职责（单向依赖：sources 取数 → collectors 整型/合并 → storage 落盘）：
  - collect_one   单只股票每日指标（增量：读现有 trade_date max → 次日续采）
  - collect_all   遍历磁盘全部股票目录（支持并发，实现旧 ThreadPoolExecutor）

契约（与每日指标文件 一致）：
  路径 data/stock_data/{code}_{name}/日线/{code}_daily_indicators.csv
  列序 DAILY_INDICATOR_COLS（18 列：ts_code,trade_date,close,turnover_rate,...,circ_mv）
  trade_date 为 YYYYMMDD 原样字符串（非 datetime）；utf-8-sig；升序去重 keep=last
  增量起点：现有指标文件 trade_date max + 1 天；无指标文件则取日线最早日期
  增量终点：最近交易日（tushare_src.get_latest_trade_date，跳周末 + pro.daily 验证）
"""
from __future__ import annotations

import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from pathlib import Path
from threading import Lock
from typing import List, Optional, Tuple

import pandas as pd

from ..config import STOCK_DATA_ROOT, DAILY_INDICATOR_COLS, CSV_ENCODING
from ..storage import paths, csv_io
from . import base as cbase
from .base import CollectResult

# 每日指标以 trade_date（YYYYMMDD 字符串）为去重键，而非 K 线的 timestamps datetime
_DATE_KEY = "trade_date"


def _read_existing(csv_path) -> Optional[pd.DataFrame]:
    """读现有每日指标 CSV（trade_date 强制字符串，避免 dtype 推断丢前导/精度）。"""
    p = Path(csv_path)
    if not p.exists():
        return None
    try:
        df = pd.read_csv(p, encoding=CSV_ENCODING, dtype={_DATE_KEY: str})
    except Exception:
        return None
    return df if df is not None and not df.empty else None


def _shape(raw: pd.DataFrame) -> pd.DataFrame:
    """整型为磁盘契约：选 18 列（存在的）+ trade_date 转字符串 + 升序。"""
    cols = [c for c in DAILY_INDICATOR_COLS if c in raw.columns]
    out = raw[cols].copy()
    out[_DATE_KEY] = out[_DATE_KEY].astype(str)
    return out.sort_values(_DATE_KEY).reset_index(drop=True)


def _merge(existing: Optional[pd.DataFrame], new: pd.DataFrame) -> pd.DataFrame:
    """合并新旧指标：按 trade_date 去重（keep=last，新覆盖旧），升序（实现 save_indicators）。"""
    new = new.copy()
    new[_DATE_KEY] = new[_DATE_KEY].astype(str)
    if existing is None or existing.empty:
        out = new
    else:
        ex = existing.copy()
        ex[_DATE_KEY] = ex[_DATE_KEY].astype(str)
        # pandas 2.x：与含全 NaN 列（如不分红股的 dv_ratio）的帧 concat 会报 FutureWarning，
        # 仅提示未来 dtype 判定变化，写出 CSV 值不变；定点静默该告警避免刷屏（不改行为）。
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            out = pd.concat([ex, new], ignore_index=True)
    out = out.drop_duplicates(subset=[_DATE_KEY], keep="last")
    return out.sort_values(_DATE_KEY).reset_index(drop=True)


def _resolve_range(code6, name, root, latest_trade_date: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """确定采集起止日期（YYYYMMDD），实现 collect_daily_indicators.get_date_range。

    - 有现有指标文件：start = trade_date max + 1 天
    - 无指标文件：start = 日线 CSV 最早日期
    - end = 最近交易日（latest_trade_date 未传则实时查 tushare）
    无法确定返回 (None, None)。
    """
    if latest_trade_date is None:
        from ..sources import tushare_src
        latest_trade_date = tushare_src.get_latest_trade_date()

    ind_path = paths.daily_indicators_csv(code6, name, root)
    existing = _read_existing(ind_path)
    if existing is not None and _DATE_KEY in existing.columns:
        try:
            last = str(existing[_DATE_KEY].astype(str).max())
            start = (pd.to_datetime(last, format="%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")
            return start, latest_trade_date
        except Exception:
            pass

    daily_path = paths.daily_csv(code6, name, root)
    if daily_path.exists():
        try:
            df = csv_io.read_kline_csv(daily_path, parse_date=True)
            if "_date" in df.columns:
                d = pd.to_datetime(df["_date"], errors="coerce").dropna()
                if not d.empty:
                    return d.min().strftime("%Y%m%d"), latest_trade_date
        except Exception:
            pass
    return None, None


def collect_one(
    code,
    name: Optional[str] = None,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    latest_trade_date: Optional[str] = None,
) -> CollectResult:
    """采集单只股票每日指标并落盘（增量默认开启）。

    :param latest_trade_date: 预先查好的最近交易日（批量时复用，避免每股重复查日历）
    """
    code6 = paths.normalize_code(code)
    if name is None:
        name = cbase.resolve_name(code6, root, use_source=True)
    r = CollectResult(code=code6, name=name, period="daily_indicators", source="tushare")
    csv_path = paths.daily_indicators_csv(code6, name, root)
    r.csv_path = str(csv_path)

    existing = _read_existing(csv_path)
    r.rows_before = 0 if existing is None else len(existing)

    start, end = _resolve_range(code6, name, root, latest_trade_date)
    if not start or not end:
        r.rows_after = r.rows_before
        r.ok = False
        r.message = "无法确定日期范围（缺日线/指标文件）"
        if verbose:
            print(f"  \u26a0\ufe0f [{code6} indicators] {r.message}")
        return r
    if start > end:
        r.rows_after = r.rows_before
        r.ok = True
        r.message = "数据已是最新，无需更新"
        if verbose:
            print(f"  \u2705 [{code6} indicators] {r.message}")
        return r

    try:
        from ..sources import tushare_src
        raw = tushare_src.fetch_daily_basic(code6, start, end)
    except Exception as e:
        r.rows_after = r.rows_before
        r.ok = False
        r.message = f"取数失败: {str(e)[:80]}"
        if verbose:
            print(f"  \u274c [{code6} indicators] {r.message}")
        return r

    if raw is None or raw.empty:
        r.rows_after = r.rows_before
        r.ok = False
        r.message = "未获取到数据"
        if verbose:
            print(f"  \u2139\ufe0f [{code6} indicators] {r.message}（{start}~{end}）")
        return r

    df_new = _shape(raw)
    merged = _merge(existing, df_new)
    csv_io.write_raw_csv(merged, csv_path)
    r.rows_after = len(merged)
    r.added = max(0, r.rows_after - r.rows_before)
    r.updated = len(df_new) - r.added if len(df_new) >= r.added else 0
    r.ok = True
    r.message = f"新增 {r.added} → 共 {r.rows_after} 条"
    if verbose:
        print(f"  \u2705 [{code6} {name} indicators] {r.message}（{start}~{end}）")
    return r


def collect_all(
    limit: Optional[int] = None,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    delay: float = 0.1,
    workers: int = 8,
) -> dict:
    """遍历磁盘全部股票目录采集每日指标（实现 collect_all_stocks，支持并发）。

    :param workers: >1 启用 ThreadPoolExecutor 并发；<=1 串行
    :return: {total, success, fail, results}
    """
    folders = list(paths.iter_stock_folders(root))
    if limit:
        folders = folders[:limit]
    total = len(folders)

    # 最近交易日只查一次，全体复用（避免每股重复请求日历）
    try:
        from ..sources import tushare_src
        latest = tushare_src.get_latest_trade_date()
    except Exception as e:
        if verbose:
            print(f"\u26a0\ufe0f 获取最近交易日失败，改用当日：{str(e)[:60]}")
        latest = None

    if verbose:
        print(f"\u5f00\u59cb\u6279\u91cf\u6536\u96c6\u6bcf\u65e5\u6307\u6807\uff1a{total} \u53ea | \u5e76\u53d1 {workers} | \u6700\u8fd1\u4ea4\u6613\u65e5 {latest}")

    results: List[CollectResult] = []
    lock = Lock()
    done = [0]

    def _task(code, name):
        if delay > 0:
            time.sleep(delay)
        try:
            res = collect_one(code, name, verbose=False, root=root, latest_trade_date=latest)
        except Exception as e:
            res = CollectResult(code=code, name=name, period="daily_indicators",
                                ok=False, message=f"线程异常: {str(e)[:60]}")
        with lock:
            done[0] += 1
            if verbose and (done[0] % 100 == 0 or done[0] == total):
                print(f"  \u8fdb\u5ea6 {done[0]}/{total}")
        return res

    if workers and workers > 1 and total > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_task, c, n) for c, n, _f in folders]
            for f in as_completed(futures):
                results.append(f.result())
    else:
        for c, n, _f in folders:
            results.append(_task(c, n))

    success = sum(1 for x in results if x.ok)
    fail = total - success
    if verbose:
        print(f"\u6bcf\u65e5\u6307\u6807\u91c7\u96c6\u5b8c\u6210\uff1a\u6210\u529f {success} / \u5931\u8d25 {fail} / \u603b\u8ba1 {total}")
    return {"total": total, "success": success, "fail": fail, "results": results}

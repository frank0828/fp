# -*- coding: utf-8 -*-
"""
分钟 K 线采集（1/5min）。

分钟文件契约：
  路径  data/stock_data/{code}_{name}/{period}min/{prefix}{code}.csv（如 5min/sz000001.csv）
  列    日期,时间,开盘,最高,最低,收盘,成交量,成交额
        （日期 %Y-%m-%d、时间 %H:%M；成交量=手/mootdx 原样不换算、成交额=元）
  编码  首次全量 utf-8-sig；增量追加纯 utf-8（避免文件中插入多余 BOM）

数据源：mootdx 主用（内部腾讯 HTTP 兜底），降级链见 config.MINUTE_SOURCE_PRIORITY。
增量：只追加比本地最后时间更晚的 bar（不重写既有历史）。
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd

from .. import sources
from ..config import STOCK_DATA_ROOT, MINUTE_SOURCE_PRIORITY, MINUTE_PERIODS
from ..storage import paths, csv_io
from ..storage.atomic import transaction
from ..periods import validate_minute
from . import base as cbase
from .base import CollectResult


def _read_existing_minute(csv_path) -> Tuple[Optional[pd.Timestamp], int]:
    """读现有分钟 CSV -> (最后时间, 行数)。文件不存在/空返回 (None, 0)。"""
    p = Path(csv_path)
    if not p.exists():
        return None, 0
    df = csv_io.read_minute_csv(p)
    if df is None or df.empty or "timestamps" not in df.columns:
        raise ValueError("已有分钟文件为空或缺少时间列")
    s = pd.to_datetime(df["timestamps"], errors="coerce").dropna()
    return (s.max() if not s.empty else None), len(df)


def collect_one(
    code,
    name: Optional[str] = None,
    period: str = "5",
    incremental: bool = True,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
) -> CollectResult:
    """采集单只股票某分钟周期并落盘（默认增量追加）。

    :param period: "1"/"5"/"15"/"30"/"60"
    :param incremental: True=仅追加比本地最后时间更晚的 bar；False=全量覆盖写入
    """
    period = str(period)
    if period not in MINUTE_PERIODS:
        raise ValueError(f"\u4e0d\u652f\u6301\u7684\u5206\u949f\u5468\u671f: {period}\uff08\u53ef\u9009 {MINUTE_PERIODS}\uff09")
    code6 = paths.normalize_code(code)
    if name is None:
        name = cbase.resolve_name(code6, root, use_source=True)
    r = CollectResult(code=code6, name=name, period=f"{period}min")
    csv_path = paths.minute_csv(code6, name, period, root)
    r.csv_path = str(csv_path)

    with transaction(csv_path):
        existing = csv_io.read_minute_csv(csv_path) if csv_path.exists() else None
        if existing is not None:
            validate_minute(existing, period)
        r.rows_before = r.rows_after = len(existing) if existing is not None else 0
        res = sources.fetch_kline(
            code6, period, None, None, "",
            priority=MINUTE_SOURCE_PRIORITY, verbose=verbose,
        )
        r.source, r.downgraded, r.attempts = res.source, res.downgraded, res.attempts
        r.quality = dict(res.quality)
        if not res.ok or res.df is None or res.df.empty:
            r.status, r.error_type, r.message = "failed", "EmptyResponse", "取数为空，原因未确认"
            return r
        new = res.df.copy()
        if "amount" not in new:
            new["amount"] = float("nan")
        new["timestamps"] = pd.to_datetime(new["timestamps"], errors="raise")
        new = new.sort_values("timestamps").reset_index(drop=True)
        validate_minute(new, period)
        if existing is not None:
            last = existing["timestamps"].iloc[-1]
            first = new["timestamps"].iloc[0]
            expected = last + pd.Timedelta(minutes=int(period))
            if last.hour == 11 and last.minute == 30:
                expected = last.normalize() + pd.Timedelta(hours=13, minutes=int(period))
            if first > last and first != expected:
                r.status, r.error_type = "blocked", "UnreachableWindow"
                r.quality.update(gap_reason="unknown", local_end=str(last), returned_start=str(first))
                r.message = "供应商窗口未覆盖本地衔接区间，缺口原因未确认，不发布拼接结果"
                return r
            if new["timestamps"].iloc[-1] < last:
                r.status, r.error_type, r.message = "failed", "StaleResponse", "供应商窗口早于本地末条"
                return r
        # 两种模式均复核供应商完整重叠窗口，不用有限窗口替换全部本地历史。
        merged, r.added, r.updated = cbase.merge_kline(existing, new)
        merged.attrs["last_write"] = {"source": res.source, "attempts": res.attempts,
                                      "start": str(new.timestamps.min()), "end": str(new.timestamps.max())}
        if r.added or r.updated:
            csv_io.write_minute_csv(merged, csv_path)
        r.rows_after = len(merged)
        r.ok = True
        r.status = "success" if r.added or r.updated else "no_new_data"
        if merged["amount"].isna().any():
            r.status, r.ok = "partial", False
            r.quality["missing_fields"] = ["amount"]
        r.message = f"新增 {r.added} 行，修订 {r.updated} 行"
        if verbose:
            print(f"  [{code6} {name} {period}min] {r.message} [源:{r.source}]")
        return r


def collect_many(
    codes: List[str],
    periods: Optional[List[str]] = None,
    incremental: bool = True,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
) -> List[CollectResult]:
    """批量采集多只股票的多个分钟周期（批量股票与周期采集）"""
    periods = periods or ["5", "1"]
    results: List[CollectResult] = []
    for code in codes:
        for period in periods:
            results.append(cbase.collect_safely(collect_one, code, None, period, incremental, verbose, root))
    return results


def collect_existing(
    periods: Optional[List[str]] = None,
    incremental: bool = True,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
) -> List[CollectResult]:
    """遍历磁盘上已建有分钟目录的股票，增量更新（不新增未建档股票）。"""
    periods = periods or ["5", "1"]
    results: List[CollectResult] = []
    root = Path(root)
    for code, name, folder in paths.iter_stock_folders(root):
        have = [p for p in periods if paths.minute_dir(code, name, p, root).exists()]
        for period in have:
            results.append(cbase.collect_safely(collect_one, code, name, period, incremental, verbose, root))
    return results

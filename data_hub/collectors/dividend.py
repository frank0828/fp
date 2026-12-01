# -*- coding: utf-8 -*-
"""
分红送股采集（分红字段契约，pro.dividend 13 字段）。

职责（单向依赖：sources 取数 → collectors 整型/合并 → storage 落盘）：
  - collect_one   单只股票分红（默认全历史覆写；incremental=True 时按 ann_date 增量合并）
  - collect_all   遍历磁盘全部股票目录（近 DIVIDEND_DEFAULT_YEARS 年，支持并发）
  - update_all    增量更新（仅已有 dividend.csv 的股票；本地全空则回退全量下载）
  - query         查询单只分红历史 + 统计（累计每股分红/记录数/已实施数）

契约（与分红数据契约一致）：
  路径 data/stock_data/{code}_{name}/dividend.csv（源脚本存纯 code 目录，data_hub 统一为
       {code}_{name}；实证磁盘无历史 dividend.csv，路径切换无损）
  列序 DIVIDEND_COLS（13 列）；ann_date/end_date 等为 YYYYMMDD 原样字符串（非 datetime）
  去重键 [ts_code, ann_date, end_date]（keep=first）；排序 ts_code 升 + ann_date 降（新在前）
  utf-8-sig；增量起点 = 现有 dividend.csv 的 max(ann_date)，仅保留 ann_date 更大的新记录

说明：日期/代码列强制转字符串（NaN→空串），避免 read_csv 把 ex_date 等含空列推断为 float
  而产生 "20240101.0" 损坏（源脚本 update 路径的潜在 bug，此处修正但不改变有效值）。
"""
from __future__ import annotations

import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import List, Optional

import pandas as pd

from ..config import (
    STOCK_DATA_ROOT,
    DIVIDEND_COLS,
    DIVIDEND_DEFAULT_YEARS,
    CSV_ENCODING,
)
from ..storage import paths, csv_io
from ..sources.base import to_ts_code
from . import base as cbase
from .base import CollectResult

# 日期/代码列：读现有 CSV 与整型新数据时强制字符串，保留 YYYYMMDD 原样（防 float 损坏）
_DIV_STR_COLS = [
    "ts_code", "end_date", "ann_date", "div_proc",
    "record_date", "ex_date", "pay_date", "imp_ann_date",
]
# 去重键（实现源脚本 drop_duplicates(subset=['ts_code','ann_date','end_date'])）
_DEDUP_KEYS = ["ts_code", "ann_date", "end_date"]


def _to_str_series(s: pd.Series) -> pd.Series:
    """日期/代码列转字符串：NaN→空串，浮点尾 ".0" 去除（20240101.0 -> 20240101）。"""
    return s.apply(lambda x: "" if pd.isna(x) else str(x).split(".")[0])


def _read_existing(csv_path) -> Optional[pd.DataFrame]:
    """读现有分红 CSV（日期/代码列强制字符串，避免 dtype 推断损坏 YYYYMMDD）。"""
    p = Path(csv_path)
    if not p.exists():
        return None
    try:
        dtype = {c: str for c in _DIV_STR_COLS}
        df = pd.read_csv(p, encoding=CSV_ENCODING, dtype=dtype)
    except Exception:
        return None
    if df is None or df.empty:
        return None
    for c in _DIV_STR_COLS:
        if c in df.columns:
            df[c] = df[c].fillna("").astype(str)
    return df


def _shape(raw: pd.DataFrame) -> pd.DataFrame:
    """整型为磁盘契约：选 13 列 + 日期列转字符串 + 丢空 ann_date + 去重 + 排序（ann_date 降）。"""
    cols = [c for c in DIVIDEND_COLS if c in raw.columns]
    out = raw[cols].copy()
    for c in _DIV_STR_COLS:
        if c in out.columns:
            out[c] = _to_str_series(out[c])
    # 计算规则：丢弃 ann_date 为空的记录
    if "ann_date" in out.columns:
        out = out[out["ann_date"].astype(str).str.strip() != ""]
    if out.empty:
        return out.reset_index(drop=True)
    out = out.drop_duplicates(subset=[k for k in _DEDUP_KEYS if k in out.columns], keep="first")
    # 排序：ts_code 升 + ann_date 降（实现 sort_values(['ts_code','ann_date'], ascending=[True,False])）
    sort_cols = [c for c in ["ts_code", "ann_date"] if c in out.columns]
    if sort_cols:
        out = out.sort_values(sort_cols, ascending=[True, False][: len(sort_cols)])
    return out.reset_index(drop=True)


def _filter_range(df: pd.DataFrame, start_date: Optional[str], end_date: Optional[str]) -> pd.DataFrame:
    """按 ann_date 字符串区间过滤（YYYYMMDD 字典序即时序，实现源脚本全量模式）。"""
    out = df
    if "ann_date" not in out.columns:
        return out
    a = out["ann_date"].astype(str)
    if start_date:
        out = out[a >= str(start_date)]
        a = out["ann_date"].astype(str)
    if end_date:
        out = out[a <= str(end_date)]
    return out.reset_index(drop=True)


def _max_ann_date(df: Optional[pd.DataFrame]) -> Optional[str]:
    """现有分红数据的最大 ann_date（YYYYMMDD 字符串），无则 None。"""
    if df is None or df.empty or "ann_date" not in df.columns:
        return None
    s = df["ann_date"].astype(str).str.strip()
    s = s[s != ""]
    return s.max() if not s.empty else None


def _merge(existing: Optional[pd.DataFrame], new: pd.DataFrame) -> pd.DataFrame:
    """合并新旧分红：concat → 去重（keep=first）→ 排序 ann_date 降（保存分红）。"""
    if existing is None or existing.empty:
        out = new
    else:
        # pandas 2.x：与含全 NaN 数值列的帧 concat 会报 FutureWarning，值不变，定点静默避免刷屏。
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            out = pd.concat([existing, new], ignore_index=True)
    out = out.drop_duplicates(subset=[k for k in _DEDUP_KEYS if k in out.columns], keep="first")
    if "ann_date" in out.columns:
        out = out.sort_values("ann_date", ascending=False)
    return out.reset_index(drop=True)


def collect_one(
    code,
    name: Optional[str] = None,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    incremental: bool = False,
) -> CollectResult:
    """采集单只股票分红并落盘。

    :param start_date/end_date: ann_date 过滤区间（YYYYMMDD）；缺省不过滤（全历史）
    :param incremental: True=与现有 dividend.csv 合并（仅新增 ann_date>现有最大）；False=覆写
    """
    code6 = paths.normalize_code(code)
    if name is None:
        name = cbase.resolve_name(code6, root, use_source=True)
    ts_code = to_ts_code(code6)
    r = CollectResult(code=code6, name=name, period="dividend", source="tushare")
    csv_path = paths.dividend_csv(code6, name, root)
    r.csv_path = str(csv_path)

    existing = _read_existing(csv_path)
    r.rows_before = 0 if existing is None else len(existing)

    try:
        from ..sources import tushare_src
        raw = tushare_src.fetch_dividend(ts_code)
    except Exception as e:
        r.rows_after = r.rows_before
        r.ok = False
        r.message = f"取数失败: {str(e)[:80]}"
        if verbose:
            print(f"  \u274c [{code6} dividend] {r.message}")
        return r

    if raw is None or raw.empty:
        r.rows_after = r.rows_before
        r.ok = True
        r.message = "无分红数据"
        if verbose:
            print(f"  \u2139\ufe0f [{code6} {name} dividend] {r.message}")
        return r

    df_new = _shape(raw)
    df_new = _filter_range(df_new, start_date, end_date)

    if incremental:
        latest = _max_ann_date(existing)
        if latest is not None and "ann_date" in df_new.columns:
            df_new = df_new[df_new["ann_date"].astype(str) > latest].reset_index(drop=True)
        if df_new.empty:
            r.rows_after = r.rows_before
            r.ok = True
            r.message = "无新增分红记录"
            if verbose:
                print(f"  \u2705 [{code6} {name} dividend] {r.message}")
            return r
        merged = _merge(existing, df_new)
    else:
        # 覆写模式：过滤后为空则不写（保留既有文件，实现源脚本"空组不落盘"）
        if df_new.empty:
            r.rows_after = r.rows_before
            r.ok = True
            r.message = "区间内无分红记录"
            if verbose:
                print(f"  \u2139\ufe0f [{code6} {name} dividend] {r.message}")
            return r
        merged = df_new

    csv_io.write_raw_csv(merged, csv_path)
    r.rows_after = len(merged)
    r.added = max(0, r.rows_after - r.rows_before)
    r.ok = True
    r.message = f"新增 {r.added} → 共 {r.rows_after} 条"
    if verbose:
        print(f"  \u2705 [{code6} {name} dividend] {r.message}")
    return r


def _default_start_date(years: int = DIVIDEND_DEFAULT_YEARS) -> str:
    """全量下载默认起点：(今年 - years)*10000 + 101（实现源脚本近 10 年）。"""
    return str((datetime.now().year - years) * 10000 + 101)


def collect_all(
    limit: Optional[int] = None,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    delay: float = 0.3,
    workers: int = 4,
    years: int = DIVIDEND_DEFAULT_YEARS,
) -> dict:
    """遍历磁盘全部股票目录采集分红（近 years 年，覆写；实现全量下载，支持并发）。

    :return: {total, success, fail, results}
    """
    folders = list(paths.iter_stock_folders(root))
    if limit:
        folders = folders[:limit]
    total = len(folders)
    start_date = _default_start_date(years)
    end_date = datetime.now().strftime("%Y%m%d")

    if verbose:
        print(f"\u5f00\u59cb\u6279\u91cf\u91c7\u96c6\u5206\u7ea2\uff1a{total} \u53ea | \u5e76\u53d1 {workers} | \u533a\u95f4 {start_date}~{end_date}")

    results: List[CollectResult] = []
    lock = Lock()
    done = [0]

    def _task(code, name):
        if delay > 0:
            time.sleep(delay)
        try:
            res = collect_one(code, name, verbose=False, root=root,
                              start_date=start_date, end_date=end_date, incremental=False)
        except Exception as e:
            res = CollectResult(code=code, name=name, period="dividend",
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
        print(f"\u5206\u7ea2\u91c7\u96c6\u5b8c\u6210\uff1a\u6210\u529f {success} / \u5931\u8d25 {fail} / \u603b\u8ba1 {total}")
    return {"total": total, "success": success, "fail": fail, "results": results}


def update_all(
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    delay: float = 0.3,
    workers: int = 4,
) -> dict:
    """增量更新分红（保存分红）：仅更新已有 dividend.csv 的股票。

    本地无任何分红数据时回退到 collect_all 全量下载（近 10 年）。
    """
    folders = list(paths.iter_stock_folders(root))
    targets = []
    overall_latest: Optional[str] = None
    for code, name, _f in folders:
        p = paths.dividend_csv(code, name, root)
        if p.exists():
            latest = _max_ann_date(_read_existing(p))
            if latest:
                targets.append((code, name))
                if overall_latest is None or latest > overall_latest:
                    overall_latest = latest

    if not targets:
        if verbose:
            print("\u672c\u5730\u65e0\u5206\u7ea2\u6570\u636e\uff0c\u6267\u884c\u5168\u91cf\u4e0b\u8f7d\uff08\u8fd1 10 \u5e74\uff09...")
        return collect_all(verbose=verbose, root=root, delay=delay, workers=workers)

    total = len(targets)
    if verbose:
        print(f"\u589e\u91cf\u66f4\u65b0\u5206\u7ea2\uff1a{total} \u53ea\u5df2\u6709\u8bb0\u5f55 | \u672c\u5730\u6700\u65b0\u516c\u544a\u65e5 {overall_latest} | \u5e76\u53d1 {workers}")

    results: List[CollectResult] = []
    lock = Lock()
    done = [0]

    def _task(code, name):
        if delay > 0:
            time.sleep(delay)
        try:
            res = collect_one(code, name, verbose=False, root=root, incremental=True)
        except Exception as e:
            res = CollectResult(code=code, name=name, period="dividend",
                                ok=False, message=f"线程异常: {str(e)[:60]}")
        with lock:
            done[0] += 1
            if verbose and (done[0] % 100 == 0 or done[0] == total):
                print(f"  \u8fdb\u5ea6 {done[0]}/{total}")
        return res

    if workers and workers > 1 and total > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_task, c, n) for c, n in targets]
            for f in as_completed(futures):
                results.append(f.result())
    else:
        for c, n in targets:
            results.append(_task(c, n))

    success = sum(1 for x in results if x.ok)
    updated = sum(1 for x in results if x.added > 0)
    if verbose:
        print(f"\u589e\u91cf\u66f4\u65b0\u5b8c\u6210\uff1a\u6709\u65b0\u589e {updated} \u53ea / \u6210\u529f {success} / \u603b\u8ba1 {total}")
    return {"total": total, "success": success, "fail": total - success, "results": results}


def query(code, verbose: bool = True) -> Optional[pd.DataFrame]:
    """查询单只股票分红历史 + 统计（实现 query_stock_dividend）。"""
    code6 = paths.normalize_code(code)
    folder = paths.find_folder_by_code(code6, STOCK_DATA_ROOT)
    name = cbase.resolve_name(code6, STOCK_DATA_ROOT, use_source=False)
    csv_path = paths.dividend_csv(code6, name, STOCK_DATA_ROOT) if folder is None else folder / "dividend.csv"

    if not Path(csv_path).exists():
        if verbose:
            print(f"\n\u672a\u627e\u5230 {code6} \u7684\u5206\u7ea2\u6570\u636e\uff08{csv_path}\uff09\uff0c\u8bf7\u5148\u4e0b\u8f7d")
        return None

    df = _read_existing(csv_path)
    if df is None or df.empty:
        if verbose:
            print(f"\n{code6} \u7684\u5206\u7ea2\u6570\u636e\u4e3a\u7a7a")
        return df

    if verbose:
        print(f"\n{code6} \u5206\u7ea2\u5386\u53f2\uff08\u5171 {len(df)} \u6761\uff09:")
        print("=" * 80)
        print(df.to_string(index=False))
        print("=" * 80)
        total_records = len(df)
        impl_records = int((df["div_proc"].astype(str) == "\u5b9e\u65bd").sum()) if "div_proc" in df.columns else 0
        total_cash = pd.to_numeric(df.get("cash_div"), errors="coerce").fillna(0).sum() if "cash_div" in df.columns else 0.0
        print("\n\u7edf\u8ba1\u4fe1\u606f:")
        print(f"  \u603b\u8bb0\u5f55\u6570: {total_records}")
        print(f"  \u5df2\u5b9e\u65bd: {impl_records}")
        print(f"  \u7d2f\u8ba1\u6bcf\u80a1\u5206\u7ea2(\u7a0e\u524d): {total_cash:.4f} \u5143")
        print(f"  \u6570\u636e\u6587\u4ef6: {csv_path}")
    return df

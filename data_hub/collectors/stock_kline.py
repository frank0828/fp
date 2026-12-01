# -*- coding: utf-8 -*-
"""
个股 K 线采集（日/周/月），支持日线、周线和月线。

职责（单向依赖：sources 取数 → collectors 整型 → storage 落盘）：
  - collect_one        单只股票某周期（增量/全量）；日线保 tushare 原生全字段，失败走降级链
  - collect_daily_bulk 按交易日批量更新全市场日线（pro.daily 单请求，按交易日批量
                       但改进：保留 pre_close/change/pct_chg，写满 15 列契约前 10 列）
  - collect_all        遍历磁盘全部股票某周期
  - enrich_daily_all   日线增强批处理（日线增强批处理，补 5 富化列）

契约：
  路径 data/stock_data/{code}_{name}/{日线|周线|月线}/{code}_{period}.csv
  日线 15 列：base7 + pre_close/change/pct_chg + is_limit_up/is_limit_down/is_ex_dividend/vol_ratio_5/amt_ratio_20
  周/月线：collector 只写 base7；其指标列由 features/weekly.py 追加（不在本层）
"""
from __future__ import annotations

import contextlib
import os
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import List, Optional

import pandas as pd

from .. import listing, sources
from ..config import STOCK_DATA_ROOT, DEFAULT_ADJUST, BOOTSTRAP_STOCK_START
from ..features import enhancer
from ..storage import paths, csv_io
from ..storage.progress import DateProgress
from . import base as cbase
from .base import CollectResult

# 日线 15 列契约顺序（与数据文件契约一致）
DAILY_COLS = [
    "timestamps", "open", "high", "low", "close", "volume", "amount",
    "pre_close", "change", "pct_chg",
    "is_limit_up", "is_limit_down", "is_ex_dividend", "vol_ratio_5", "amt_ratio_20",
]


def _order_daily(df: pd.DataFrame) -> pd.DataFrame:
    """强制日线列序符合 15 列契约（额外列排后，保证下游按列序/列名取值一致）"""
    cols = [c for c in DAILY_COLS if c in df.columns]
    extra = [c for c in df.columns if c not in cols]
    return df[cols + extra]


def _default_start() -> str:
    """无历史数据时默认回溯起点（默认近 365 天）"""
    return (datetime.now() - timedelta(days=365)).strftime("%Y%m%d")


def _fetch_new(code, period, start_date, end_date, adjust, verbose, priority=None):
    """取新数据：日线优先 tushare 原生全字段（保 pre_close），其余/失败走 sources 降级链。
    返回 (df, source, downgraded, attempts)。
    """
    if period == "daily":
        try:
            from ..sources import tushare_src
            if tushare_src.is_available():
                full = tushare_src.fetch_daily_full(code, start_date, end_date, adjust)
                if full is not None and not full.empty:
                    return full, "tushare", False, [("tushare", "ok")]
        except Exception as e:
            if verbose:
                print(f"  ⚠️ [{code} daily] tushare 原生取数失败，沿用既有备用链：{type(e).__name__}")
    res = sources.fetch_kline(code, period, start_date, end_date, adjust,
                              priority=priority, verbose=verbose)
    return res.df, res.source, res.downgraded, res.attempts


def collect_one(
    code,
    name: Optional[str] = None,
    period: str = "daily",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = DEFAULT_ADJUST,
    incremental: bool = True,
    enrich: bool = True,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    priority=None,
) -> CollectResult:
    """采集单只股票某周期 K 线并落盘（增量默认开启）。

    :param incremental: 日线只补新增及已记录的缺失日期；周/月从末行所在周期起点重叠复核
    :param enrich: 仅对 daily 生效，落盘前补齐 15 列契约（pre_close/change/pct_chg + 5 富化列）
    :param priority: 降级链源优先级（None=全局默认）；周/月线全历史回补宜 tushare 优先，
        akshare 周/月线含未完结当期 bar，会被周期严格校验拒收
    """
    if adjust not in ("", None):
        raise ValueError("原始股票行情只允许不复权")
    if period not in ("daily", "weekly", "monthly"):
        raise ValueError("股票周期必须为 daily/weekly/monthly")
    code6 = paths.normalize_code(code)
    if name is None:
        name = cbase.resolve_name(code6, root, use_source=True)
    csv_path = paths.kline_csv(code6, name, period, root)
    with csv_io.transaction(csv_path):
        return _collect_one_locked(code6, name, period, start_date, end_date,
                                   adjust, incremental, enrich, verbose, root, priority)


def _collect_one_locked(code6, name, period, start_date, end_date, adjust,
                        incremental, enrich, verbose, root, priority=None):
    r = CollectResult(code=code6, name=name, period=period)
    csv_path = paths.kline_csv(code6, name, period, root)
    r.csv_path = str(csv_path)

    existing = cbase.read_existing(csv_path)
    r.rows_before = 0 if existing is None else len(existing)

    r.rows_after = r.rows_before
    dates = None
    tracker = None
    auto_start = start_date is None and incremental
    if end_date is None:
        end_date = datetime.now().strftime("%Y%m%d")
    if start_date is None:
        ld = cbase.last_date(existing)
        if incremental and period == "daily":
            from ..trading_calendar import incremental_daily_dates, CalendarUnavailable
            tracker = DateProgress(Path(root).parent, "stock_daily", code6)
            previous = set(tracker.pending())
            present = set() if not previous or existing is None else set(existing.timestamps.dt.strftime("%Y%m%d"))
            if previous & present:
                tracker.complete(previous & present)
            try:
                dates = incremental_daily_dates(ld, end_date, data_root=Path(root).parent,
                                                pending_dates=previous - present)
            except CalendarUnavailable as exc:
                r.status, r.error_type, r.message = "blocked", type(exc).__name__, str(exc)
                return r
            if not dates:
                r.ok, r.status = True, "no_new_data"
                return r
            start_date, end_date = dates[0], dates[-1]
        elif incremental and ld is not None:
            frequency = "W-FRI" if period == "weekly" else "M"
            start_date = ld.to_period(frequency).start_time.strftime("%Y%m%d")
        else:
            start_date = _default_start()
    if period == "daily" and dates is None:
        from ..trading_calendar import open_dates, CalendarUnavailable
        try:
            dates = open_dates(start_date, end_date, data_root=Path(root).parent)
        except CalendarUnavailable as exc:
            r.status, r.error_type, r.message = "blocked", type(exc).__name__, str(exc)
            return r
    if period in ("weekly", "monthly"):
        from ..trading_calendar import CalendarUnavailable
        try:
            dates = _completed_period_dates(start_date, end_date, period, root)
        except CalendarUnavailable as exc:
            r.status, r.error_type, r.message = "blocked", type(exc).__name__, str(exc)
            return r
    if dates is not None:
        tracker = DateProgress(Path(root).parent, f"stock_{period}", code6)
        if auto_start and period != "daily":
            earlier = [d for d in tracker.pending() if d <= end_date]
            if earlier:
                from ..trading_calendar import open_dates
                start_date = min([start_date, *earlier])
                dates = (open_dates(start_date, end_date, data_root=Path(root).parent) if period == "daily"
                         else _completed_period_dates(start_date, end_date, period, root))
        if not dates:
            r.ok, r.status = True, "no_new_data"
            return r
        tracker.begin(dates)
    r.quality.update(request_start=start_date, request_end=end_date)

    df_new, src, downgraded, attempts = _fetch_new(code6, period, start_date, end_date, adjust, verbose, priority)
    r.source, r.downgraded, r.attempts = src, downgraded, attempts
    if period == "daily" and auto_start and df_new is not None and not df_new.empty:
        df_new = df_new[pd.to_datetime(df_new["timestamps"]).dt.strftime("%Y%m%d").isin(dates)].copy()

    if df_new is None or len(df_new) == 0:
        r.rows_after = r.rows_before
        r.ok = False
        r.status, r.error_type = "failed", "EmptyResponse"
        r.message = "取数为空，原因未确认"
        if verbose:
            trail = " -> ".join(f"{s}[{t}]" for s, t in attempts)
            print(f"  \u2139\ufe0f [{code6} {period}] {r.message}\uff08\u8f68\u8ff9\uff1a{trail}\uff09")
        return r

    if period in ("weekly", "monthly"):
        try:
            _validate_period_fields(df_new)
        except ValueError as exc:
            r.status, r.error_type, r.message = "failed", "InvalidPeriodFields", str(exc)
            return r
    csv_io.validate_frame(df_new, ("timestamps",), "timestamps")
    if dates is not None:
        returned = set(pd.to_datetime(df_new["timestamps"]).dt.strftime("%Y%m%d"))
        missing = sorted(set(dates) - returned)
        if missing:
            r.quality.update(missing_dates=missing, gap_reason="unknown")
    if period in ("weekly", "monthly"):
        try:
            _validate_period_labels(existing, df_new, period)
        except PeriodLabelConflict as exc:
            r.status, r.error_type, r.message = "blocked", type(exc).__name__, str(exc)
            return r
        unexpected = sorted(returned - set(dates))
        if unexpected:
            r.status, r.error_type = "failed", "UnexpectedPeriodDates"
            r.quality["unexpected_dates"] = unexpected
            r.message = "周期响应包含计划外或尚未结束的周期日期"
            return r
    merged, added, updated = cbase.merge_kline(existing, df_new)
    if added or updated:
        if period == "daily" and enrich:
            merged = enhancer.enrich_daily(merged, code6)
            merged = _order_daily(merged)
        csv_io.write_kline_csv(merged, csv_path, period=period)
    if tracker is not None:
        tracker.complete(set(dates) & returned)
    r.rows_after = len(merged)
    r.added, r.updated = added, updated
    r.ok = True
    r.status = "success" if added or updated else "no_new_data"
    if r.quality.get("missing_dates"):
        r.status, r.ok = "partial", False
    r.message = f"\u65b0\u589e {added} \u8986\u76d6 {updated}"
    if verbose:
        tag = "\uff08\u964d\u7ea7\uff09" if downgraded else ""
        print(f"  \u2705 [{code6} {name} {period}] {r.message} \u2192 \u5171 {r.rows_after} \u884c [{src}]{tag}")
    return r


def collect_all(
    period: str = "daily",
    limit: Optional[int] = None,
    incremental: bool = True,
    adjust: str = DEFAULT_ADJUST,
    enrich: bool = True,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
) -> List[CollectResult]:
    """遍历磁盘全部股票目录采集某周期（不新增未建档股票，覆盖已建档股票）"""
    results: List[CollectResult] = []
    folders = list(paths.iter_stock_folders(root))
    if limit:
        folders = folders[:limit]
    total = len(folders)
    if verbose:
        print(f"\u5f00\u59cb\u91c7\u96c6 {total} \u53ea\u80a1\u7968\u7684 {period} \u6570\u636e...")
    for i, (code, name, _folder) in enumerate(folders, 1):
        results.append(cbase.collect_safely(collect_one, code, name, period, None, None,
                                            adjust, incremental, enrich, verbose, root))
        if verbose and (i % 200 == 0 or i == total):
            ok = sum(1 for x in results if x.ok)
            print(f"  \u8fdb\u5ea6 {i}/{total}  \u6210\u529f {ok}")
    return results


def _missing_trade_dates(pro, target_date: str, root, verbose: bool, period: str = "daily") -> List[str]:
    """抽样一个 {period} 文件确定 last_date，用 trade_cal 找出到 target_date 的缺失交易日
    （按交易日历补齐缺失日期）。"""
    sample = None
    for code, name, _folder in paths.iter_stock_folders(root):
        p = paths.kline_csv(code, name, period, root)
        if p.exists():
            sample = p
            break
    if sample is None:
        return [target_date]
    ld = cbase.last_date(cbase.read_existing(sample))
    if ld is None:
        return [target_date]
    start = (ld + timedelta(days=1)).strftime("%Y%m%d")
    if start > target_date:
        if verbose:
            print("\u2705 \u6570\u636e\u5df2\u662f\u6700\u65b0\uff0c\u65e0\u9700\u66f4\u65b0")
        return []
    try:
        cal = pro.trade_cal(exchange="SSE", start_date=start, end_date=target_date, is_open="1")
        dates = cal["cal_date"].tolist() if cal is not None and not cal.empty else []
    except Exception as e:
        if verbose:
            print(f"\u26a0\ufe0f \u83b7\u53d6\u4ea4\u6613\u65e5\u5386\u5931\u8d25: {e}")
        dates = [target_date]
    return dates or [target_date]


def _cheap_last_date(csv_path):
    """轻量读取 CSV 末行日期（生产 K 线按时间升序，末行即最大日期），失败返回 None。

    仅读文本、取表头定位日期列 + 末行解析，避免逐股 pandas 全量解析（5000+ 文件 ~1s）。
    返回 None 的股票将走逐个回退（安全）。
    """
    try:
        with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
            data = f.read()
        lines = [ln for ln in data.splitlines() if ln.strip()]
        if len(lines) < 2:
            return None
        header = [h.strip().strip('"') for h in lines[0].split(",")]
        dc = None
        for cand in ("timestamps", "trade_date", "date"):
            if cand in header:
                dc = cand
                break
        if dc is None:
            return None
        idx = header.index(dc)
        lastf = lines[-1].split(",")
        if idx >= len(lastf):
            return None
        ts = pd.to_datetime(lastf[idx].strip().strip('"'), errors="coerce")
        return None if pd.isna(ts) else ts
    except Exception:
        return None


def ensure_listed_universe(
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    start_date: str = BOOTSTRAP_STOCK_START,
) -> dict:
    """上市名单兜底建档 + 缺周期全历史回补（日更第一步，防宇宙口径遗漏）。

    股票宇宙按概念成分股并集建立（bootstrap.build_universe），日更只遍历既有目录，
    建库时点不在任何概念成分里的股票会被永久遗漏（实测 603408 等 115 只）。
    本函数以 tushare 上市名单为准：
      1. 名单内无目录的股票 → 建 {code}_{name}/日线|周线|月线 目录；
      2. 名单内任一周期 CSV 缺失（含新股与历史残留缺口）→ collect_one 全历史回补（不复权）。
    回补起点：一律不早于 stock_basic 上市日期（固定 2010 起点会把上市前交易日全部判为
    缺失，误报 partial）；上市日期不可得时退回 BOOTSTRAP_STOCK_START。
    名单不可用（接口失败/异常）时返回 skip，不做过滤也不建档，绝不阻断日更主链。
    同代码重复目录检测：一股一目录是硬契约，改名应迁移合并而非新建；双目录会让
    bulk 的 {code: path} 索引与 find_folder_by_code 首匹配取向相反，造成更新/读取分裂
    （实测 000821/002512 ST 改名事故）。发现重复即告警并置 partial，不阻断主链。
    """
    from ..sources import tushare_src
    summary = {"created": 0, "backfilled": 0, "failed": 0, "skipped": 0,
               "status": "no_new_data", "source": "tushare.stock_basic",
               "created_codes": [], "backfill_details": [], "duplicate_codes": {}}
    listed = listing.listed_codes(Path(root).parent, verbose=verbose)
    if not listed:
        summary["status"], summary["skipped"] = "skipped", 1
        summary["message"] = "上市名单不可用，本次不做兜底建档"
        if verbose:
            print("兜底建档：上市名单不可用，跳过", flush=True)
        return summary

    existing = {code: name for code, name, _f in paths.iter_stock_folders(root)}
    # 同代码重复目录检测（一股一目录硬契约，防 ST 改名类双目录分裂复发）
    by_code = {}
    for code, name, _f in paths.iter_stock_folders(root):
        by_code.setdefault(code, []).append(name)
    dups = {code: names for code, names in by_code.items() if len(names) > 1}
    if dups:
        summary["duplicate_codes"] = dups
        if verbose:
            for code, names in sorted(dups.items()):
                print(f"⚠️ 兜底检测：{code} 存在 {len(names)} 个重复目录 {names}，"
                      f"请合并为一股一目录（保留全历史，统一当前证券名）", flush=True)
    missing = sorted(listed - set(existing))

    def _scan_targets():
        out = []
        for code in sorted(listed & set(existing)):
            nm = existing[code]
            for period in ("daily", "weekly", "monthly"):
                if not paths.kline_csv(code, nm, period, root).exists():
                    out.append((code, nm, period))
        return out

    # 预扫一次：决定是否需要 stock_basic（重跑时目录已建但 CSV 仍缺，同样需要上市日期）
    targets = _scan_targets()
    names = {}
    list_dates = {}
    if missing or targets:
        try:
            frame = tushare_src.pro_api().stock_basic(
                exchange="", list_status="L", fields="ts_code,symbol,name,list_date")
            names = {str(s).zfill(6): str(n) for s, n in zip(frame["symbol"], frame["name"])}
            list_dates = {str(s).zfill(6): str(d) for s, d in zip(frame["symbol"], frame["list_date"])}
        except Exception as exc:  # noqa: BLE001
            if missing:
                summary["failed"] = len(missing)
                summary["status"] = "failed"
                summary["message"] = f"股票名称获取失败（{type(exc).__name__}），{len(missing)} 只未建档"
                if verbose:
                    print(f"兜底建档：{summary['message']}", flush=True)
                return summary
            # 仅回补场景：名称失败不阻断，起点退回全历史（可能误报 partial，但数据仍落盘）
            if verbose:
                print(f"兜底建档：上市日期获取失败（{type(exc).__name__}），回退全历史起点", flush=True)
    if missing:
        from ..pipeline.bootstrap import _safe_name
        for code in missing:
            nm = names.get(code)
            if not nm:
                summary["failed"] += 1
                summary["backfill_details"].append({"code": code, "status": "failed",
                                                    "reason": "上市名单内但 stock_basic 无名称"})
                continue
            safe = _safe_name(nm)
            try:
                paths.stock_folder(code, safe, root).mkdir(parents=True, exist_ok=True)
                for period in ("daily", "weekly", "monthly"):
                    paths.period_dir(code, safe, period, root).mkdir(parents=True, exist_ok=True)
                existing[code] = safe
                summary["created"] += 1
                summary["created_codes"].append(code)
            except Exception as exc:  # noqa: BLE001
                summary["failed"] += 1
                summary["backfill_details"].append({"code": code, "status": "failed",
                                                    "reason": f"建目录失败 {type(exc).__name__}"})
        if verbose:
            print(f"兜底建档：新建 {summary['created']} 个目录（缺口 {len(missing)} 只）", flush=True)
        targets = _scan_targets()  # 重新扫描：新建目录的三周期 CSV 全部纳入回补

    # 缺周期回补：任一周期 CSV 不存在即全历史重采（起点不早于上市日期）
    # 周/月线 tushare 优先：默认降级链 akshare 居首，其周/月线含未完结当期 bar，
    # 会被 UnexpectedPeriodDates 严格校验拒收；tushare 只返回已完结周期（与 bulk 口径一致）
    from ..config import KLINE_SOURCE_PRIORITY
    period_priority = ["tushare"] + [s for s in KLINE_SOURCE_PRIORITY if s != "tushare"]
    for i, (code, name, period) in enumerate(targets, 1):
        ld = list_dates.get(code)
        sd = max(start_date, ld) if ld and ld.isdigit() and len(ld) == 8 else start_date
        try:
            r = collect_one(code, name, period, start_date=sd, end_date=None,
                            incremental=False, enrich=(period == "daily"),
                            verbose=False, root=root,
                            priority=None if period == "daily" else period_priority)
        except Exception as exc:  # noqa: BLE001
            r = CollectResult(code=code, name=name, period=period,
                              status="failed", error_type=type(exc).__name__, message=str(exc))
        if bool(r):
            summary["backfilled"] += 1
        else:
            summary["failed"] += 1
        summary["backfill_details"].append({"code": code, "period": period,
                                            "status": r.status, "rows": r.rows_after})
        if verbose and (i % 50 == 0 or i == len(targets)):
            print(f"  兜底回补 {i}/{len(targets)}：成功 {summary['backfilled']}，"
                  f"失败 {summary['failed']}", flush=True)
        if i < len(targets):
            from time import sleep
            sleep(0.2)  # 轻度节流，避免 tushare 周/月线接口限流

    if summary["failed"]:
        summary["status"] = "partial" if (summary["created"] or summary["backfilled"]) else "failed"
    elif summary["created"] or summary["backfilled"]:
        summary["status"] = "success"
    if dups and summary["status"] in ("success", "no_new_data"):
        summary["status"] = "partial"  # 重复目录需人工合并，显式暴露不掩盖
    if verbose:
        print(f"兜底建档: {summary['status']}，新建 {summary['created']}，"
              f"回补 {summary['backfilled']}，失败 {summary['failed']}", flush=True)
    return summary


def collect_daily_bulk(
    trade_date: Optional[str] = None,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
) -> dict:
    """按逐股进度只补缺失日线；同日合并请求，计数单位为目标股票×交易日。

    missed 仅表示请求目标缺行（原因未知），接口额外返回的非目标股票不算缺失。
    保持原始不复权、前十列与股/元口径；富化由后续独立计算负责。
    """
    from ..sources import tushare_src
    from ..trading_calendar import incremental_daily_dates, CalendarUnavailable
    td = pd.Timestamp(trade_date or datetime.now().strftime("%Y%m%d")).strftime("%Y%m%d")
    started = monotonic()
    if verbose:
        print(f"日线增量：检查本地进度，截止 {td}，只补缺失日期...", flush=True)
    index = {code: paths.daily_csv(code, name, root)
             for code, name, _ in paths.iter_stock_folders(root)}
    # 退市/无主残留目录不参与增量：否则其永久缺失日期会在 pending 里沉积并每日重放
    listed = listing.listed_codes(Path(root).parent, trade_date=td, verbose=verbose)
    delisted: List[str] = []
    if listed:
        delisted = sorted(code for code in index if code not in listed)
        if delisted:
            index = {code: path for code, path in index.items() if code in listed}
            if verbose:
                head = ", ".join(delisted[:8]) + ("..." if len(delisted) > 8 else "")
                print(f"日线增量：跳过 {len(delisted)} 只非正常上市目录（{head}），"
                      f"实际目标 {len(index)} 只", flush=True)
    summary = {"dates": [], "updated": 0, "skipped": 0, "missed": 0, "failed": 0,
               "total": 0, "status": "blocked", "plans": {}, "details": [],
               "source": "tushare.daily", "target_date": td, "targets": len(index),
               "delisted_skipped": delisted}
    pending = {}
    progress = {}

    def issue(code, date, error_type, missing=False, blocked=False):
        summary["missed" if missing else "failed"] += 1
        summary["details"].append({"code": code, "date": date,
                                   "status": "blocked" if blocked else "failed",
                                   "error_type": error_type, "reason": "unknown"})

    for scanned, (code, path) in enumerate(index.items(), 1):
        try:
            existing = cbase.read_existing(path)
            tracker = DateProgress(Path(root).parent, "stock_daily", code)
            previous = set(tracker.pending())
            present = set() if not previous or existing is None else set(existing.timestamps.dt.strftime("%Y%m%d"))
            if previous & present:
                tracker.complete(previous & present)
            dates = incremental_daily_dates(cbase.last_date(existing), td, data_root=Path(root).parent,
                                            pending_dates=previous - present)
            if dates:
                tracker.begin(dates)
            progress[code] = tracker
            summary["plans"][code] = dates
            summary["total"] += len(dates)
            for date in dates:
                pending.setdefault(date, []).append(code)
        except Exception as exc:
            summary["total"] += 1
            issue(code, td, type(exc).__name__, blocked=isinstance(exc, CalendarUnavailable))
            if verbose:
                print(f"  {code} 进度检查失败：{type(exc).__name__}", flush=True)
        if verbose and (scanned % 200 == 0 or scanned == len(index)):
            print(f"  检查进度 {scanned}/{len(index)}，耗时 {monotonic() - started:.1f}秒", flush=True)
    summary["dates"] = sorted(pending)
    if verbose:
        print(f"开始下载 {len(pending)} 个交易日的日线数据，待处理 {sum(map(len, pending.values()))} 个股票×日期", flush=True)
    pro = None
    for number, date in enumerate(summary["dates"], 1):
        targets = pending[date]
        if verbose:
            print(f"  [{number}/{len(pending)}] {date}：请求日线，待处理 {len(targets)} 只股票", flush=True)
        try:
            if pro is None:
                pro = tushare_src.pro_api()
            df = pro.daily(trade_date=date)
            if df is None or df.empty:
                for code in targets:
                    issue(code, date, "EmptyResponse", missing=True)
                if verbose:
                    print(f"  {date}：返回为空，{len(targets)} 个目标保留待补", flush=True)
                continue
            required = {"ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount"}
            if not required.issubset(df.columns):
                raise ValueError("日线响应缺少必需字段")
            grouped = {code: rows for code, rows in df.groupby("ts_code", sort=False)}
        except Exception as exc:
            for code in targets:
                issue(code, date, type(exc).__name__)
            if verbose:
                print(f"  {date}：请求失败 {type(exc).__name__}，{len(targets)} 个目标保留待补", flush=True)
            continue
        for processed, code in enumerate(targets, 1):
            try:
                from ..sources.base import to_ts_code
                rows = grouped.get(to_ts_code(code))
                if rows is None:
                    issue(code, date, "MissingTarget", missing=True)
                    continue
                if len(rows) != 1 or str(rows.iloc[0]["trade_date"]) != date:
                    raise ValueError("目标主键重复或响应日期不符")
                row = rows.iloc[0]
                one = pd.DataFrame([{
                    "timestamps": pd.Timestamp(date),
                    "open": row["open"], "high": row["high"],
                    "low": row["low"], "close": row["close"],
                    "volume": float(Decimal(str(row["vol"])) * 100),
                    "amount": float(Decimal(str(row["amount"])) * 1000),
                    **{c: row[c] for c in ("pre_close", "change", "pct_chg") if c in row},
                }])
                csv_io.validate_frame(one, ("timestamps",), "timestamps")
                if not pd.notna(one["amount"]).all():
                    raise ValueError("成交额缺失")
                path = index[code]
                with csv_io.transaction(path):
                    existing = cbase.read_existing(path)
                    merged, added, updated = cbase.merge_kline(existing, one)
                    if added or updated:
                        csv_io.write_kline_csv(_order_daily(merged), path, period="daily",
                                               allow_missing_volume=True)
                    progress[code].complete([date])
                    summary["updated" if added or updated else "skipped"] += 1
                    summary["details"].append({"code": code, "date": date, "source": "tushare.daily",
                        "status": "success" if added or updated else "no_new_data",
                        "rows_before": 0 if existing is None else len(existing), "rows_after": len(merged),
                        "added": added, "updated": updated})
            except Exception as exc:
                issue(code, date, type(exc).__name__)
            finally:
                if verbose and (processed % 200 == 0 or processed == len(targets)):
                    print(f"  {date}：处理 {processed}/{len(targets)}；累计更新 {summary['updated']}，"
                          f"无变化 {summary['skipped']}，缺失 {summary['missed']}，失败 {summary['failed']}；"
                          f"耗时 {monotonic() - started:.1f}秒", flush=True)
    good = summary["updated"] + summary["skipped"]
    bad = summary["failed"] + summary["missed"]
    if good:
        summary["status"] = "partial" if bad else "success" if summary["updated"] else "no_new_data"
    elif bad:
        summary["status"] = "blocked" if all(d["status"] == "blocked" for d in summary["details"]) else "failed"
    else:
        summary["status"] = "no_new_data"
        if verbose:
            print("数据已是最新，无需更新", flush=True)
    if verbose:
        print(f"日线批量: {summary['status']}，更新 {summary['updated']}，无变化 {summary['skipped']}，"
              f"目标缺失 {summary['missed']}，失败 {summary['failed']}", flush=True)
    return summary


class PeriodLabelConflict(ValueError):
    """同周期异日期标签缺少可协调的来源证据。"""


def _validate_period_labels(existing, new, period):
    """仅核验本次触及的周期；未知旧标签保留，异日期合并必须阻断。"""
    frequency = "W-FRI" if period == "weekly" else "M"
    incoming = pd.to_datetime(new["timestamps"])
    touched = incoming.dt.to_period(frequency)
    dates = incoming
    if existing is not None and not existing.empty:
        old = pd.to_datetime(existing["timestamps"])
        dates = pd.concat([old[old.dt.to_period(frequency).isin(touched)], incoming])
    counts = dates.groupby(dates.dt.to_period(frequency)).nunique()
    if counts.gt(1).any():
        conflicts = ", ".join(str(bucket) for bucket in counts[counts.gt(1)].index)
        raise PeriodLabelConflict(f"同周期存在异日期标签，历史来源未确认: {conflicts}")


def _validate_period_fields(frame):
    """周/月原始字段必须完整有效，缺成交额不能借旧值或占位值报成功。"""
    from ..sources.base import KLINE_STD_COLS
    if not set(KLINE_STD_COLS).issubset(frame.columns):
        raise ValueError("周期响应缺少原始字段")
    numeric = frame[KLINE_STD_COLS[1:]].apply(pd.to_numeric, errors="coerce")
    if (numeric.isna().any().any() or numeric.isin([float("inf"), float("-inf")]).any().any()
            or (numeric["amount"] < 0).any()):
        raise ValueError("周期响应价量额缺失或无效")
    csv_io.validate_frame(frame, ("timestamps",), "timestamps")


def _completed_period_dates(start_date, end_date, period, root):
    """查询完整周期的真实日历，再筛选截止日期内已结束的周期末交易日。"""
    from ..trading_calendar import open_dates
    frequency = "W-FRI" if period == "weekly" else "M"
    end = pd.Timestamp(end_date).normalize()
    now = pd.Timestamp.now(tz="Asia/Shanghai")
    completed = now.tz_localize(None).normalize()
    if now.hour < 15:
        completed -= pd.Timedelta(days=1)
    end = min(end, completed)
    start = pd.Timestamp(start_date)
    if start > end:
        return []
    bucket_end = end.to_period(frequency).end_time.normalize()
    days = open_dates(start, bucket_end, data_root=Path(root).parent)
    if not days:
        return []
    stamps = pd.Series(pd.to_datetime(days))
    endings = stamps.groupby(stamps.dt.to_period(frequency)).max()
    return endings[endings.le(end)].dt.strftime("%Y%m%d").tolist()


def _fallback_laggards(codes_names, period, root, workers: int = 6, verbose: bool = True,
                       *, end_date=None) -> dict:
    """落后股 / 无 CSV 建档股并发逐个补齐（collect_one 各写独立 CSV，与串行 bit 一致）。

    仅确认无变化的结果计入 nodata；未知空响应、部分成功和阻断均保留失败证据。
    逐股 quiet、末尾汇总，workers<=1 退回串行；截止日期沿用批量请求。
    返回回退分项及逐股完整结果，分项不再次计入总体目标数量。
    """
    def _one(cn):
        code6, name = cn
        return cbase.collect_safely(collect_one, code6, name, period, None, end_date,
                                    DEFAULT_ADJUST, True, False, False, root)

    n = len(codes_names)
    results = [None] * n
    real_stdout = sys.stdout  # 重定向前抓住真控制台：底层库噪声进 devnull，进度仍打到屏幕
    if verbose:
        print(f"  \u843d\u540e\u80a1\u8865\u9f50\u4e2d {n} \u53ea\uff08workers={workers}\uff0c"
              f"\u9000\u5e02/\u505c\u724c\u9010\u4e2a\u8bd5\u6e90\u8f83\u6162\uff0c\u8bf7\u7a0d\u5019\uff09...",
              file=real_stdout, flush=True)
    # 整段回退静默：baostock/akshare 断网时直接 print 到 stdout/stderr（“服务器连接失败”/WinError 等），
    # 不受 verbose 控制，只能重定向到 devnull；结构化计数在下方汇总，信息不丢失。
    dn_out = open(os.devnull, "w", encoding="utf-8")
    dn_err = open(os.devnull, "w", encoding="utf-8")
    step = max(1, n // 5)  # 进度约打 5 次
    try:
        with contextlib.redirect_stdout(dn_out), contextlib.redirect_stderr(dn_err):
            if workers and workers > 1 and n > 1:
                with ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = {ex.submit(_one, cn): i for i, cn in enumerate(codes_names)}
                    done = 0
                    for fut in as_completed(futs):
                        results[futs[fut]] = fut.result()
                        done += 1
                        if verbose and (done % step == 0 or done == n):
                            print(f"    \u8865\u9f50 {done}/{n}...", file=real_stdout, flush=True)
            else:
                for i, cn in enumerate(codes_names):
                    results[i] = _one(cn)
                    if verbose and ((i + 1) % step == 0 or i + 1 == n):
                        print(f"    \u8865\u9f50 {i + 1}/{n}...", file=real_stdout, flush=True)
    finally:
        dn_out.close()
        dn_err.close()

    ok = nodata = fail = 0
    examples: List[str] = []
    errors: List[str] = []
    for result in results:
        if not result:
            fail += 1
            if len(errors) < 3:
                errors.append(f"{result.code}: {result.error_type or result.status}")
        elif result.status == "no_new_data":
            nodata += 1
        else:
            ok += 1
            if len(examples) < 5:
                examples.append(f"{result.code}+{result.added}/修订{result.updated}")
    if verbose:
        ex_str = f"\uff08{', '.join(examples)}\uff09" if examples else ""
        print(f"  \u843d\u540e\u80a1\u5e76\u53d1\u8865\u9f50 {n} \u53ea\uff08workers={workers}\uff09\uff1a"
              f"\u6210\u529f {ok}{ex_str} \u65e0\u65b0\u6570\u636e {nodata} \u5f02\u5e38 {fail}")
        if errors:
            print(f"    \u5f02\u5e38\u793a\u4f8b\uff1a{' | '.join(errors)}")
    return {"fb_ok": ok, "fb_nodata": nodata, "fb_fail": fail,
            "fb_examples": examples, "fb_errors": errors, "fb_results": results}


def collect_period_bulk(
    period: str = "weekly",
    trade_date: Optional[str] = None,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    workers: int = 6,
) -> dict:
    """逐股周/月增量：齐平股重叠批量复核，落后/无文件股沿用逐股来源链。

    批量仅请求真实日历中的已结束周期末交易日；空响应不推断停牌。
    counts 是每只目标股票一次的最终计数；fallback/fb_* 仅为回退分项。
    保持周/月接口的股/元口径，原始字段有变化才写回并使派生字段失效。
    """
    from ..sources import tushare_src
    from ..sources.base import normalize_kline, to_ts_code
    from ..trading_calendar import CalendarUnavailable
    if period not in ("weekly", "monthly"):
        raise ValueError(f"collect_period_bulk 仅支持 weekly/monthly，收到 {period!r}")
    td = pd.Timestamp(trade_date or datetime.now().strftime("%Y%m%d")).strftime("%Y%m%d")
    index = {code: (name, paths.kline_csv(code, name, period, root))
             for code, name, _ in paths.iter_stock_folders(root)}
    summary = {"period": period, "dates": [], "updated": 0, "missed": 0,
               "failed": 0, "skipped": 0, "fallback": 0, "downgraded": False,
               "max_last": None, "targets": len(index), "total": len(index),
               "plans": {}, "details": [], "attempts": [], "count_unit": "stock"}
    results, own_last = {}, {}
    for code, (name, path) in index.items():
        try:
            own_last[code] = cbase.last_date(cbase.read_existing(path))
        except Exception as exc:
            results[code] = CollectResult(code=code, name=name, period=period,
                                         status="failed", error_type=type(exc).__name__)
    latest = [d for d in own_last.values() if d is not None]
    max_last = max(latest) if latest else None
    summary["max_last"] = str(max_last.date()) if max_last is not None else None
    fallback_codes, batch_codes = [], []
    for code, last in own_last.items():
        if last is None or last < max_last:
            fallback_codes.append((code, index[code][0]))
        else:
            batch_codes.append(code)
    if batch_codes:
        frequency = "W-FRI" if period == "weekly" else "M"
        start = max_last.to_period(frequency).start_time.strftime("%Y%m%d")
        try:
            summary["dates"] = _completed_period_dates(start, td, period, root)
        except Exception as exc:
            for code in batch_codes:
                results[code] = CollectResult(code=code, period=period,
                    status="blocked" if isinstance(exc, CalendarUnavailable) else "failed",
                    error_type=type(exc).__name__)
            batch_codes = []
    progress = {}
    for code in batch_codes:
        try:
            tracker = DateProgress(Path(root).parent, f"stock_{period}", code)
            previous = [d for d in tracker.pending() if d <= td]
            plan = sorted(set(summary["dates"]) | set(previous))
            tracker.begin(plan)
            progress[code] = tracker
            summary["plans"][code] = plan
        except Exception as exc:
            results[code] = CollectResult(code=code, period=period, status="failed", error_type=type(exc).__name__)
    batch_codes = [code for code in batch_codes if code not in results]
    pending = {code: [] for code in batch_codes}
    missing = {code: [] for code in batch_codes}
    summary["dates"] = sorted({d for code in batch_codes for d in summary["plans"][code]})
    bulk_failed = False
    for date in summary["dates"]:
        try:
            frame = tushare_src.fetch_kline_bulk(period, date)
        except Exception as exc:
            summary["attempts"].append({"source": f"tushare.{period}", "date": date,
                                        "status": "failed", "error_type": type(exc).__name__})
            bulk_failed = True
            if verbose:
                print(f"{period} 批量请求失败: {type(exc).__name__}，沿用逐股回退")
            break
        for code in batch_codes:
            if code in results or date not in summary["plans"][code]:
                continue
            try:
                if frame is None or frame.empty:
                    missing[code].append(date)
                    continue
                group = frame.loc[frame.ts_code.eq(to_ts_code(code))].copy()
                if group.empty:
                    missing[code].append(date)
                    continue
                if len(group) != 1 or pd.Timestamp(group.timestamps.iloc[0]) != pd.Timestamp(date):
                    raise ValueError("目标主键重复或响应日期不符")
                _validate_period_fields(group)
                new = normalize_kline(group, drop_zero_volume=True)
                if new is None or len(new) != len(group):
                    raise ValueError("周期响应整型丢行")
                csv_io.validate_frame(new, ("timestamps",), "timestamps")
                pending[code].append(new)
            except Exception as exc:
                results[code] = CollectResult(code=code, period=period,
                                             status="failed", error_type=type(exc).__name__)
    if bulk_failed:
        summary["downgraded"] = True
        fallback_codes.extend((code, index[code][0]) for code in batch_codes if code not in results)
    else:
        for code in batch_codes:
            if code in results:
                continue
            name, path = index[code]
            result = CollectResult(code=code, name=name, period=period, source="tushare",
                                   csv_path=str(path))
            try:
                with csv_io.transaction(path):
                    existing = cbase.read_existing(path)
                    result.rows_before = result.rows_after = len(existing)
                    if pending[code]:
                        new = pd.concat(pending[code], ignore_index=True)
                        _validate_period_labels(existing, new, period)
                        merged, added, updated = cbase.merge_kline(existing, new)
                        if added or updated:
                            csv_io.write_kline_csv(merged, path, period=period)
                        result.added, result.updated, result.rows_after = added, updated, len(merged)
                        progress[code].complete(new.timestamps.dt.strftime("%Y%m%d"))
                    result.ok = not missing[code]
                    result.status = ("success" if result.added or result.updated else "no_new_data") if result.ok else (
                        "partial" if pending[code] else "failed")
                    if missing[code]:
                        result.error_type = "MissingPeriodResponse"
                        result.quality.update(missing_dates=missing[code], gap_reason="unknown")
            except Exception as exc:
                result.ok = False
                result.status = "blocked" if isinstance(exc, PeriodLabelConflict) else "failed"
                result.error_type = type(exc).__name__
            results[code] = result
    summary["fallback"] = len(fallback_codes)
    if fallback_codes:
        fallback = _fallback_laggards(fallback_codes, period, root, workers, verbose, end_date=td)
        for result in fallback.pop("fb_results"):
            results[result.code] = result
        summary.update(fallback)
    for result in results.values():
        summary["details"].append(result.__dict__)
        if not result:
            summary["missed" if result.error_type == "MissingPeriodResponse" else "failed"] += 1
        else:
            summary["skipped" if result.status == "no_new_data" else "updated"] += 1
    good, bad = summary["updated"] + summary["skipped"], summary["failed"] + summary["missed"]
    summary["status"] = ("partial" if bad else "success" if summary["updated"] else "no_new_data") if good else (
        "blocked" if not results or all(r.status == "blocked" for r in results.values()) else
        "partial" if any(r.status == "partial" for r in results.values()) else "failed")
    summary["counts"] = {"total": len(index), "success": summary["updated"], "skipped": summary["skipped"],
                         "failed": summary["failed"], "missing": summary["missed"]}
    if verbose:
        print(f"{period}: {summary['status']}，目标 {len(index)}，更新 {summary['updated']}，"
              f"无变化 {summary['skipped']}，缺失 {summary['missed']}，失败 {summary['failed']}")
    return summary


def collect_period_snapshot(
    period: str = "weekly",
    ref_date: Optional[str] = None,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
) -> dict:
    """每日动态快照：stk_weekly_monthly 覆盖刷新全市场「当周/当月」进行中的 bar
    （更新周/月动态快照，恢复「每天都更新周/月数据」）。

    与 collect_period_bulk（pro.{period}，仅周期末追加、绝不覆盖历史行）互补：
      - 本函数每日把「本周五 / 本月末」这一行动态 bar 覆盖写入（merge_kline keep=last：同日期
        覆盖、无则追加），周期内逐日刷新，值随交易日推进增长，周期末即该周/月最终 bar；
      - 只影响当前进行中周期这一行，历史已完结行不动（防数据源修订漂移）；
      - 快照只写 base7（OHLCV+amount），指标列由 pipeline 第 4 步 weekly-feat 随后重算补回。
    仅遍历磁盘已建档且已有该周期 CSV 的股票（无 CSV 的计入 missed 跳过，不新增未建档股票）。
    返回 {period, ref_date, bar_date, updated, missed, failed}。
    """
    from ..sources import tushare_src
    from ..sources.base import normalize_kline
    if period not in ("weekly", "monthly"):
        raise ValueError(f"collect_period_snapshot 仅支持 weekly/monthly，收到 {period!r}")
    ref = ref_date or datetime.now().strftime("%Y%m%d")
    df = tushare_src.fetch_period_snapshot_bulk(period, ref)
    summary = {"period": period, "ref_date": ref, "bar_date": None,
               "updated": 0, "missed": 0, "failed": 0}
    if df is None or df.empty:
        if verbose:
            print(f"ℹ️ {period} 每日快照无数据（ref={ref}，接口无返回，可能非交易周期）")
        return summary
    summary["bar_date"] = str(pd.to_datetime(df["timestamps"]).max().date())

    # 预建 code6 -> (name, csv_path) 索引（仅磁盘已建档）
    index: dict = {}
    for code, name, _folder in paths.iter_stock_folders(root):
        index[code] = (name, paths.kline_csv(code, name, period, root))

    df = df.copy()
    df["_code6"] = df["ts_code"].astype(str).str.split(".").str[0].str.zfill(6)
    if verbose:
        unit = "周" if period == "weekly" else "月"
        print(f"开始 {period} 每日快照（当{unit} bar {summary['bar_date']}，接口返回 {df['_code6'].nunique()} 只）...")

    for code6, grp in df.groupby("_code6", sort=False):
        entry = index.get(code6)
        if entry is None:
            summary["missed"] += 1          # 接口有、磁盘未建档 -> 跳过（与 collect_all 一致）
            continue
        name, csv_path = entry
        if not csv_path.exists():
            summary["missed"] += 1          # 建档但无该周期 CSV -> 跳过（历史补齐交给 weekly/bulk）
            continue
        try:
            new = normalize_kline(grp.drop(columns="_code6"), drop_zero_volume=True)
            if new is None or new.empty:
                continue
            existing = cbase.read_existing(csv_path)
            merged, _added, _updated = cbase.merge_kline(existing, new)  # keep=last：当周/月行覆盖刷新
            csv_io.write_kline_csv(merged, csv_path, period=period)
            summary["updated"] += 1
        except Exception as e:
            summary["failed"] += 1
            if verbose:
                print(f"  ⚠️ 写入失败 {code6} {period}: {e}")

    if verbose:
        print(f"✅ {period} 每日快照完成（bar {summary['bar_date']}）：更新 {summary['updated']} 只 | "
              f"未建档/无CSV {summary['missed']} | 写入失败 {summary['failed']}")
    return summary


def _enrich_daily_worker(args):
    """单股日线增强（多进程 worker）：读 CSV→enrich→写回，返回 (status, code, err)。

    status ∈ success/skip/fail/missing（missing=无 CSV，与原 continue 一致不计数）。
    幂等跳过逻辑与串行 enrich_daily_all 完全一致（同一函数体，保证多进程==串行）。
    """
    code, name, root_str, force = args
    root = Path(root_str)
    csv_path = paths.daily_csv(code, name, root)
    if not csv_path.exists():
        return ("missing", code, None)
    try:
        df = csv_io.read_kline_csv(csv_path, parse_date=False)
        if df.empty or "close" not in df.columns:
            return ("skip", code, None)
        need = enhancer.DAILY_RAW_EXTRA_COLS + enhancer.ENHANCE_COLS
        if force:
            drop = [c for c in enhancer.ENHANCE_COLS if c in df.columns]
            if drop:
                df = df.drop(columns=drop)
        elif all(c in df.columns for c in need) and not df[enhancer.ENHANCE_COLS].isna().any().any():
            return ("skip", code, None)
        df["timestamps"] = pd.to_datetime(df["timestamps"], errors="coerce")
        out = _order_daily(enhancer.enrich_daily(df, code))
        csv_io.write_kline_csv(out, csv_path, period="daily", allow_missing_volume=True)
        return ("success", code, None)
    except Exception as e:  # noqa: BLE001
        return ("fail", code, str(e)[:120])


def enrich_daily_all(
    limit: Optional[int] = None,
    force: bool = False,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    workers: int = 8,
) -> dict:
    """日线增强批处理：为全部日线 CSV 补齐 5 富化列（日线增强批处理）。

    幂等：若 15 列齐全且富化列无 NaN 则跳过；force=True 强制删列重算。
    workers>1 时用 ProcessPoolExecutor 多进程并行（纯本地 CPU，不碰配额）；每股读写独立
    CSV，落盘与串行 bit 一致（同一 _enrich_daily_worker 逻辑）；success/skip/fail 为顺序
    无关求和。workers<=1 退回串行。返回 {success, skip, fail}。
    """
    folders = list(paths.iter_stock_folders(root))
    if limit:
        folders = folders[:limit]
    total = len(folders)
    success = skip = fail = 0
    concurrent = bool(workers and workers > 1 and total > 1)
    if verbose:
        mode = f"\u8fdb\u7a0b {workers}" if concurrent else "\u4e32\u884c"
        print(f"\u65e5\u7ebf\u589e\u5f3a\uff1a\u5904\u7406 {total} \u53ea\uff08\u5b57\u6bb5 {', '.join(enhancer.ENHANCE_COLS)}\uff09| {mode}")
    tasks = [(code, name, str(root), force) for code, name, _folder in folders]

    def _tally(status, code, err):
        nonlocal success, skip, fail
        if status == "success":
            success += 1
        elif status == "skip":
            skip += 1
        elif status == "fail":
            fail += 1
            if verbose and err:
                print(f"  \u274c {code} \u589e\u5f3a\u5931\u8d25: {err}")
        # "missing" -> \u4e0d\u8ba1\u6570\uff08\u4e0e\u539f continue \u4e00\u81f4\uff09

    if concurrent:
        done = 0
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_enrich_daily_worker, t) for t in tasks]
            for fut in as_completed(futures):
                status, code, err = fut.result()
                _tally(status, code, err)
                done += 1
                if verbose and (done % 200 == 0 or done == total):
                    print(f"  \u8fdb\u5ea6 {done}/{total}  \u6210\u529f {success}  \u8df3\u8fc7 {skip}  \u5931\u8d25 {fail}")
    else:
        for i, t in enumerate(tasks, 1):
            status, code, err = _enrich_daily_worker(t)
            _tally(status, code, err)
            if verbose and (i % 200 == 0 or i == total):
                print(f"  \u8fdb\u5ea6 {i}/{total}  \u6210\u529f {success}  \u8df3\u8fc7 {skip}  \u5931\u8d25 {fail}")
    return {"success": success, "skip": skip, "fail": fail}

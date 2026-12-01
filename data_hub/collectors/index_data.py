# -*- coding: utf-8 -*-
"""
指数数据采集（实现 download_index_data.py，7 个指数 × 日/周/月线）。

职责（单向依赖：sources 取数 → collectors 整型 → storage 落盘）：
  - collect_index        单个指数某周期（增量/全量）
  - collect_all_indices  遍历 INDEX_CONFIG 全部指数（period='all' 时日/周/月各一遍）
  - synthesize_index_period_from_daily  用本地日线重采样「当期进行中」周/月线 bar（补 tushare 只发完结周期的缺口）
  - synthesize_all_indices              遍历全部指数做上述重采样（紧跟 collect_all_indices 之后）

契约（与数据文件契约一致）：
  路径 data/index_data/{short_name}_{name}/{日线|周线|月线}/{short_name}_{period}.csv
  列序 timestamps,open,high,low,close,pre_close,change,pct_chg,volume,amount（10 列）
  单位 volume×100（手→股）、amount×1000（千元→元）；时间戳 %Y-%m-%d；utf-8-sig
  增量：日线只补新增及已记录的缺失日期；周/月从末行所在周期起点重叠取数，并回访已知临时行。
  说明：concat 保留 existing 的列序（按既有列序），故历史文件（如 000300 旧序）原样延续。
  周线追加列：features/index_weekly.py（index-feat）会就地为周线 CSV 追加 MA10/30/50/100+MA30_Slope（10→15 列）；
    本采集器落盘保留全部既有列，故指数增量更新不会丢失这 5 列（新行 NaN，重跑 index-feat 即刷新）。
"""
from __future__ import annotations

import time
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from threading import Lock
from pathlib import Path
from typing import List, Optional

import pandas as pd

from ..config import (
    INDEX_CONFIG,
    INDEX_KLINE_COLS,
    INDEX_DEFAULT_START,
    INDEX_DATA_ROOT,
)
from ..storage import paths, csv_io
from ..storage.atomic import transaction
from ..storage.progress import DateProgress
from ..storage.metadata import read_metadata, write_metadata
from . import base as cbase
from .base import CollectResult

# 需转数值的列（实现 download_index_data 的 to_numeric 集合）
_NUMERIC_COLS = ["open", "high", "low", "close", "volume", "amount"]


def _shape_index(df: pd.DataFrame) -> pd.DataFrame:
    """整型为指数磁盘契约：选 10 列 + to_numeric + dropna（实现 download_index_data）。"""
    cols = [c for c in INDEX_KLINE_COLS if c in df.columns]
    out = df[cols].copy()
    for c in _NUMERIC_COLS:
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")
    return out.dropna()


def collect_index(
    ts_code: str,
    period: str = "daily",
    incremental: bool = True,
    verbose: bool = True,
    root=INDEX_DATA_ROOT,
    *, end_date: Optional[str] = None,
) -> CollectResult:
    """采集单个指数某周期 K 线并落盘（增量默认开启）。

    :param ts_code: tushare 指数代码（须在 INDEX_CONFIG 中，如 000300.SH）
    :param period: daily|weekly|monthly
    :param incremental: True=日线补缺、周/月重叠更新；False=按 INDEX_DEFAULT_START 全量重采
    """
    cfg = INDEX_CONFIG.get(ts_code)
    if cfg is None:
        raise ValueError(f"不支持的指数代码: {ts_code}（可选 {list(INDEX_CONFIG)}）")
    if period not in ("daily", "weekly", "monthly"):
        raise ValueError("指数周期必须为 daily/weekly/monthly")
    target = paths.index_csv(cfg["short_name"], cfg["name"], period, root)
    with transaction(target):
        return _collect_index_locked(ts_code, period, incremental, verbose, root, end_date)


def _collect_index_locked(ts_code, period, incremental, verbose, root, end_date):
    cfg = INDEX_CONFIG[ts_code]
    short_name, index_name = cfg["short_name"], cfg["name"]
    r = CollectResult(code=short_name, name=index_name, period=period, source="tushare")
    csv_path = paths.index_csv(short_name, index_name, period, root)
    r.csv_path = str(csv_path)

    existing = cbase.read_existing(csv_path)
    r.rows_before = 0 if existing is None else len(existing)

    r.rows_after = r.rows_before
    record = _period_record(csv_path, ts_code, period) if period != "daily" else None
    end_date = pd.Timestamp(end_date or datetime.now().strftime("%Y%m%d")).strftime("%Y%m%d")
    dates = None
    tracker = None
    if incremental and existing is not None and period == "daily":
        from ..trading_calendar import incremental_daily_dates, CalendarUnavailable
        tracker = DateProgress(Path(root).parent, "index_daily", ts_code)
        previous = set(tracker.pending())
        present = set(existing.timestamps.dt.strftime("%Y%m%d")) if previous else set()
        if previous & present:
            tracker.complete(previous & present)
        try:
            dates = incremental_daily_dates(cbase.last_date(existing), end_date, data_root=Path(root).parent,
                                            pending_dates=previous - present)
        except CalendarUnavailable as exc:
            r.status, r.error_type, r.message = "blocked", type(exc).__name__, str(exc)
            return r
        if not dates:
            r.ok, r.status = True, "no_new_data"
            return r
        start_date, end_date = dates[0], dates[-1]
        tracker.begin(dates)
    elif incremental and existing is not None:
        ld = cbase.last_date(existing)
        frequency = "W-FRI" if period == "weekly" else "M"
        pending = [pd.Timestamp(stamp) for stamp, evidence in record["period_rows"].items()
                   if evidence.get("state") == "provisional"]
        anchor = min([ld, *pending]) if ld is not None else None
        start_date = anchor.to_period(frequency).start_time.strftime("%Y%m%d") if anchor is not None else INDEX_DEFAULT_START
    else:
        start_date = INDEX_DEFAULT_START
    r.quality.update(request_start=start_date, request_end=end_date)

    try:
        from ..sources import tushare_src
        raw = tushare_src.fetch_index_kline(ts_code, period, start_date, end_date)
        if dates is not None and raw is not None and not raw.empty:
            raw = raw[pd.to_datetime(raw["timestamps"]).dt.strftime("%Y%m%d").isin(dates)].copy()
    except Exception as e:
        r.ok = False
        r.rows_after = r.rows_before
        r.status, r.error_type = "failed", type(e).__name__
        r.message = f"取数失败: {type(e).__name__}"
        if verbose:
            print(f"  \u274c [{short_name} {period}] {r.message}")
        return r

    if raw is None or raw.empty:
        r.rows_after = r.rows_before
        if incremental and period != "daily":
            # 周/月线增量窗口的起点落在「当期进行中周期」内，供应商只发已完结周期，
            # 空返回是正常状态。计为 failed 会让整批变 partial，并连带阻断后续重采样与指标重建。
            r.ok, r.status = True, "no_new_data"
            r.message = "窗口内无已完结周期行（当期尚未结束）"
        else:
            r.ok = False
            r.status, r.error_type = "failed", "EmptyResponse"
            r.message = "取数为空，原因未确认"
        if verbose:
            print(f"  \u2139\ufe0f [{short_name} {index_name} {period}] {r.message}")
        return r

    if record is not None and not set(INDEX_KLINE_COLS).issubset(raw.columns):
        r.status, r.error_type = "failed", "InvalidPeriodFields"
        r.message = "供应商周期响应缺少契约字段，不能登记为完结行"
        return r
    df_new = _shape_index(raw)
    if record is not None and (len(df_new) != len(raw)
            or df_new[_NUMERIC_COLS].isin([float("inf"), float("-inf")]).any().any()
            or (df_new["amount"] < 0).any()):
        r.status, r.error_type = "failed", "InvalidPeriodFields"
        r.message = "供应商周期响应含无效价量额或整型丢行"
        return r
    if df_new.empty:
        r.rows_after = r.rows_before
        r.ok = False
        r.message = "\u6574\u578b\u540e\u4e3a\u7a7a"
        return r

    relabeled = []
    if record is not None:
        df_new = df_new.sort_values("timestamps").reset_index(drop=True)
        csv_io.validate_frame(df_new, ("timestamps",), "timestamps")
        stamps = pd.to_datetime(df_new.timestamps)
        if not stamps.between(pd.Timestamp(start_date), pd.Timestamp(end_date)).all():
            r.status, r.error_type = "failed", "UnexpectedPeriodDate"
            r.message = "指数周期响应超出请求范围"
            return r
        frequency = "W-FRI" if period == "weekly" else "M"
        if stamps.dt.to_period(frequency).duplicated().any():
            r.status, r.error_type = "failed", "DuplicatePeriodBucket"
            r.message = "同一周期返回多条完结行"
            return r
        original_rows = dict(record["period_rows"])
        if existing is not None:
            last_bucket = max(existing.timestamps.max(), stamps.max()).to_period(frequency)
            for stamp in stamps:
                conflicts = existing.loc[(existing.timestamps.dt.to_period(frequency) == stamp.to_period(frequency))
                                         & (existing.timestamps != stamp), "timestamps"]
                for previous in conflicts:
                    evidence = original_rows.get(previous.strftime("%Y-%m-%d"), {})
                    if (evidence.get("source") != "resample-daily" or evidence.get("state") != "provisional"
                            or previous > stamp or stamp.to_period(frequency) != last_bucket):
                        r.status, r.error_type = "blocked", "PeriodLabelConflict"
                        r.message = "周期标签冲突：仅协调最新桶内已核验的临时合成行，历史冲突保留待核验"
                        return r
                    relabeled.append(previous)
            if relabeled:
                existing = existing[~existing.timestamps.isin(relabeled)].copy()
                for previous in relabeled:
                    record["period_rows"].pop(previous.strftime("%Y-%m-%d"), None)
        for stamp in stamps:
            record["period_rows"][stamp.strftime("%Y-%m-%d")] = {
                "source": "tushare", "state": "complete", "endpoint": f"index_{period}"}
    merged, added, updated = cbase.merge_kline(existing, df_new)
    if added or updated:
        if record is not None:
            from ..features.index_weekly import INDEX_INDICATOR_COLS
            cols = [c for c in INDEX_INDICATOR_COLS if c in merged]
            since = pd.Timestamp(merged.attrs.get("stale_since", df_new.timestamps.min()))
            merged.loc[merged.timestamps >= since, cols] = float("nan")
        csv_io.write_kline_csv(merged, csv_path, period=period, metadata_record=record,
                              reconcile_current=bool(relabeled))
    if relabeled:
        r.quality["replaced_provisional_dates"] = [str(stamp.date()) for stamp in relabeled]
    if not (added or updated) and record is not None and record["period_rows"] != original_rows:
        write_metadata(csv_path, existing.attrs["source_hash"], record)
    if tracker is not None:
        tracker.complete(set(dates) & set(pd.to_datetime(df_new.timestamps).dt.strftime("%Y%m%d")))
    r.rows_after = len(merged)
    r.added, r.updated = added, updated
    r.ok = True
    r.status = "success" if added or updated else "no_new_data"
    if record is not None:
        unresolved = sorted(stamp for stamp, evidence in record["period_rows"].items()
                            if evidence.get("state") == "provisional"
                            and pd.Timestamp(stamp).to_period(frequency) < stamps.max().to_period(frequency))
        if unresolved:
            r.status, r.ok = "partial", False
            r.quality["unresolved_provisional_dates"] = unresolved
    if dates is not None:
        missing = sorted(set(dates) - set(pd.to_datetime(df_new.timestamps).dt.strftime("%Y%m%d")))
        if missing:
            r.status, r.ok = "partial", False
            r.quality.update(missing_dates=missing, gap_reason="unknown")
    r.message = f"\u65b0\u589e {added} \u8986\u76d6 {updated}"
    if verbose:
        print(f"  \u2705 [{short_name} {index_name} {period}] {r.message} \u2192 \u5171 {r.rows_after} \u884c")
    return r


def collect_all_indices(
    period: str = "all",
    verbose: bool = True,
    root=INDEX_DATA_ROOT,
    sleep_sec: float = 0.5,
    workers: int = 1,
    delay: float = 0.1,
) -> List[CollectResult]:
    """遍历 INDEX_CONFIG 全部指数采集（period='all' 时日/周/月各一遍，实现 download_all_index_data）。

    ★指数不走 bulk-by-date：Phase 0 实证 index_weekly/monthly(trade_date=) 受单次 1000 行
    上限截断（7 个目标指数只返回 5 个），bulk 结果不完整、不可靠。改用逐代码并发
    （workers>1 时 ThreadPoolExecutor），走与串行完全相同的 collect_index 逐代码路径，
    故落盘结果 bit 一致，仅去掉串行 sleep 等待。workers<=1 时退回原串行行为（逐位保留）。
    返回顺序与串行一致（按 INDEX_CONFIG × periods 任务序）。
    """
    periods = ["daily", "weekly", "monthly"] if period == "all" else [period]
    tasks = [(ts_code, p) for ts_code in INDEX_CONFIG for p in periods]
    total = len(tasks)
    concurrent = bool(workers and workers > 1 and total > 1)
    if verbose:
        names = ", ".join(v["name"] for v in INDEX_CONFIG.values())
        mode = f"\u5e76\u53d1 {workers}" if concurrent else "\u4e32\u884c"
        print(f"\u5f00\u59cb\u91c7\u96c6\u6307\u6570\u6570\u636e\uff08{len(INDEX_CONFIG)} \u4e2a \u00d7 {len(periods)} \u5468\u671f | {mode}\uff09: {names}")

    if concurrent:
        results_by_key = {}
        lock = Lock()
        done = [0]

        def _task(ts_code, p):
            if delay > 0:
                time.sleep(delay)
            res = cbase.collect_safely(collect_index, ts_code, p, True, False, root)
            with lock:
                done[0] += 1
                if verbose and (done[0] % 5 == 0 or done[0] == total):
                    print(f"  \u8fdb\u5ea6 {done[0]}/{total}")
            return ts_code, p, res

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_task, tc, p) for tc, p in tasks]
            for f in as_completed(futures):
                tc, p, res = f.result()
                results_by_key[(tc, p)] = res
        results = [results_by_key[(tc, p)] for tc, p in tasks]
    else:
        results = []
        for ts_code in INDEX_CONFIG:
            for p in periods:
                results.append(cbase.collect_safely(collect_index, ts_code, p, True, verbose, root))
                time.sleep(sleep_sec)

    if verbose:
        ok = sum(1 for x in results if x.ok)
        print(f"\u6307\u6570\u91c7\u96c6\u5b8c\u6210\uff1a\u6210\u529f {ok}/{len(results)}")
    return results


def _iso_week_key(ts) -> tuple:
    """Timestamp 的 ISO (年, 周) 元组，用于周线「当期桶」判定。"""
    iso = ts.isocalendar()
    return (int(iso[0]), int(iso[1]))


def _period_record(path, ts_code, period):
    """只继承当前文件哈希对应的逐行来源；旧文件不追认来源。"""
    record = read_metadata(path)
    rows = record.get("period_rows", {}) if (
        record.get("algorithm") == "index-period-v1"
        and record.get("ts_code") == ts_code and record.get("period") == period
    ) else {}
    return {"algorithm": "index-period-v1", "ts_code": ts_code, "period": period,
            "history_source": "unknown", "period_rows": dict(rows)}


def synthesize_index_period_from_daily(
    ts_code: str, period: str = "weekly", verbose: bool = True, root=INDEX_DATA_ROOT,
) -> Optional[CollectResult]:
    """锁覆盖输入日线与输出周期的读取、聚合和发布。"""
    if period not in ("weekly", "monthly") or ts_code not in INDEX_CONFIG:
        raise ValueError("指数或合成周期无效")
    cfg = INDEX_CONFIG[ts_code]
    targets = [paths.index_csv(cfg["short_name"], cfg["name"], p, root) for p in ("daily", period)]
    with ExitStack() as stack:
        for path in sorted(targets):
            stack.enter_context(transaction(path))
        return _synthesize_index_locked(ts_code, period, verbose, root)


def _synthesize_index_locked(
    ts_code: str,
    period: str = "weekly",
    verbose: bool = True,
    root=INDEX_DATA_ROOT,
) -> Optional[CollectResult]:
    """用本地指数日线重采样出「当期进行中」的周/月线 bar，覆盖写回周/月线 CSV。

    为什么需要：tushare 的 index_weekly/index_monthly 只发布【已完结】周期（实测当周/当月
    拿不到——周线最新仅到上周五、月线仅到上月末），故指数周/月线天生滞后，无法像个股
    stk_weekly_monthly 快照那样每日跟随。本函数拿已更新到最新的指数日线，按 ISO 周 / 自然月
    聚合出当期 bar，补齐这一能力（与个股每日快照对称）。

    口径（经 000300 真实数据双重验证：tushare 完结周 2026-10-09 与磁盘 2026-10-16 均满足）：
      open=首日 / high=max / low=min / close=末日
      volume = Σ日线volume × 100      （与既有周/月线序列量纲一致，勿改）
      amount = Σ日线amount × 1000
      pre_close=上一期bar close / change=close-pre_close / pct_chg=change/pre_close（比率，4dp）
      既有指标列（周线 MA10/30/50/100+MA30_Slope）留 NaN，由 index-feat 事后补齐

    reconcile 只处理当期桶内有哈希关联来源记录的临时合成行（D=最新日线日）：
      - 旧临时标签可推进到 D；同日原始量价修订会刷新，值不变不重写。
      - 已核验的供应商完结行保留；来源未知或日线落后时阻断，不猜测历史来源。
      - 新合成行记录为 provisional，日历/缺bar完整性仍为 unverified。
    元数据先于行情发布；指标计算延续来源记录，旧写方修改内容后则不再信任旧记录。
    """
    if period not in ("weekly", "monthly"):
        raise ValueError(f"period 仅支持 weekly|monthly，收到: {period}")
    cfg = INDEX_CONFIG.get(ts_code)
    if cfg is None:
        raise ValueError(f"不支持的指数代码: {ts_code}（可选 {list(INDEX_CONFIG)}）")
    short_name, index_name = cfg["short_name"], cfg["name"]

    daily_path = paths.index_csv(short_name, index_name, "daily", root)
    target_path = paths.index_csv(short_name, index_name, period, root)

    daily = cbase.read_existing(daily_path)
    if daily is None or daily.empty or "timestamps" not in daily.columns:
        if verbose:
            print(f"  ⏭️ [{short_name} {index_name} {period}] 无日线，跳过重采样")
        return None
    existing = cbase.read_existing(target_path)
    if existing is None or existing.empty or "timestamps" not in existing.columns:
        if verbose:
            print(f"  ⏭️ [{short_name} {index_name} {period}] 无既有 {period} 文件，跳过")
        return None

    r = CollectResult(code=short_name, name=index_name, period=period, source="resample-daily")
    r.csv_path = str(target_path)
    r.rows_before = len(existing)
    r.rows_after = r.rows_before
    if not set(_NUMERIC_COLS).issubset(daily.columns):
        r.status, r.error_type = "blocked", "InvalidDailyFields"
        r.message = "日线缺少合成所需的原始价量额字段"
        return r

    d = daily.copy()
    d["timestamps"] = pd.to_datetime(d["timestamps"], errors="coerce")
    for c in ("open", "high", "low", "close", "volume", "amount"):
        if c in d.columns:
            d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.dropna(subset=["timestamps", "close"]).sort_values("timestamps").reset_index(drop=True)
    if d.empty:
        return None
    D = d["timestamps"].iloc[-1]

    if period == "weekly":
        iy, iw = _iso_week_key(D)
        diso = d["timestamps"].dt.isocalendar()
        d_bucket = (diso["year"] == iy) & (diso["week"] == iw)
    else:
        d_bucket = (d["timestamps"].dt.year == D.year) & (d["timestamps"].dt.month == D.month)
    bd = d[d_bucket]
    if bd.empty:
        return None
    values = bd[_NUMERIC_COLS]
    if (values.isna().any().any() or values.isin([float("inf"), float("-inf")]).any().any()
            or (bd["amount"] < 0).any()):
        r.status, r.error_type = "blocked", "InvalidDailyFields"
        r.message = "当期日线含缺失或无效价量额，禁止不完整聚合"
        return r

    ex = existing.copy()
    ex["timestamps"] = pd.to_datetime(ex["timestamps"], errors="coerce")
    ex = ex.sort_values("timestamps").reset_index(drop=True)
    ets = ex["timestamps"]
    if period == "weekly":
        eiso = ets.dt.isocalendar()
        e_bucket = (eiso["year"] == iy) & (eiso["week"] == iw)
    else:
        e_bucket = (ets.dt.year == D.year) & (ets.dt.month == D.month)

    record = _period_record(target_path, ts_code, period)
    row_sources = record["period_rows"]
    r.rows_after = len(ex)
    # 合成行使用「周期结束标签」（周=本周五、月=月末），与 tushare 完结周期及个股周/月线
    # 快照同一套标签。若沿用最新交易日做标签，当期行会与个股快照错位，
    # 下游 market_env 按 timestamps 对齐时取不到值。
    if period == "weekly":
        label = (D + pd.Timedelta(days=4 - D.weekday())).normalize()
    else:
        label = (D + pd.offsets.MonthEnd(0)).normalize()
    # 只有晚于本期结束标签的行才算「周期文件超前于日线」；本期的未来标签属正常状态。
    if bool((ets > label).any()):
        r.status, r.error_type = "blocked", "DailyBehindPeriod"
        r.message = "日线落后于周期文件，禁止回退合成标签"
        return r
    for stamp in ets[e_bucket]:
        evidence = row_sources.get(stamp.strftime("%Y-%m-%d"))
        if evidence is None:
            # 本期内的无证据行：metadata 缺失或旧版以交易日当标签生成的临时行。
            # 供应商完结行不会落在「本期内且标签早于周期结束日」，故可安全替换。
            continue
        if evidence.get("source") == "tushare" and evidence.get("state") == "complete" and stamp == label:
            r.ok, r.status = True, "no_new_data"
            r.message = "保留已核验的供应商完结行"
            return r
        if evidence.get("source") != "resample-daily" or evidence.get("state") != "provisional":
            r.status, r.error_type = "blocked", "UnknownPeriodSource"
            r.message = "当期已有行缺少可验证的合成来源，保留原文件"
            return r
    # 同周期内早于本期结束标签的行（含历史上以交易日为标签的旧合成行）全部视为过期
    stale = e_bucket & (ets < label)
    kept = ex[~stale].copy()

    close = float(bd["close"].iloc[-1])
    vol = float(bd["volume"].sum()) * 100.0 if "volume" in bd.columns else float("nan")
    amt = float(bd["amount"].sum()) * 1000.0 if "amount" in bd.columns else float("nan")
    previous = ex[~e_bucket]
    pre_close = float(previous["close"].iloc[-1]) if len(previous) else float("nan")
    change = (close - pre_close) if (pre_close == pre_close) else float("nan")
    pct_chg = (change / pre_close) if (pre_close == pre_close and pre_close != 0) else float("nan")

    row = {
        "timestamps": label,
        "open": float(bd["open"].iloc[0]),
        "high": float(bd["high"].max()),
        "low": float(bd["low"].min()),
        "close": close,
        "volume": vol,
        "amount": amt,
        "pre_close": round(pre_close, 4) if pre_close == pre_close else pre_close,
        "change": round(change, 4) if change == change else change,
        "pct_chg": round(pct_chg, 4) if pct_chg == pct_chg else pct_chg,
    }
    merged, added, updated = cbase.merge_kline(kept, pd.DataFrame([row]))
    changed = added or updated or bool(stale.any())
    if changed:
        from ..features.index_weekly import INDEX_INDICATOR_COLS
        cols = [c for c in INDEX_INDICATOR_COLS if c in merged]
        merged.loc[merged.timestamps >= label, cols] = float("nan")
        for stamp in ets[stale]:
            row_sources.pop(stamp.strftime("%Y-%m-%d"), None)
        row_sources[label.strftime("%Y-%m-%d")] = {
            "source": "resample-daily", "state": "provisional",
            "input_path": str(daily_path), "input_sha256": daily.attrs.get("source_hash"),
            "input_start": str(bd.timestamps.min().date()), "input_end": str(D.date()),
            "input_rows": len(bd), "completeness": "unverified",
        }
        csv_io.write_kline_csv(merged, target_path, period=period, reconcile_current=True,
                              metadata_record=record)
    r.rows_after = len(merged)
    r.ok = True
    r.status = "success" if changed else "no_new_data"
    r.quality.update(period_state="provisional", completeness="unverified")
    r.added = added
    r.updated = updated + int(stale.sum())
    r.message = f"重采样当期 bar {label.date()}（{len(bd)} 根日线聚合，末根 {D.date()}）"
    if verbose:
        print(f"  ✅ [{short_name} {index_name} {period}] {r.message} → 共 {r.rows_after} 行")
    return r


def synthesize_all_indices(
    period: str = "weekly",
    verbose: bool = True,
    root=INDEX_DATA_ROOT,
) -> List[CollectResult]:
    """遍历 INDEX_CONFIG 全部指数，用日线重采样当期周/月线 bar（纯本地、量极小、串行）。

    紧跟 collect_all_indices 之后调用：先拉 tushare 已完结周期，再补当期进行中周期。
    """
    if verbose:
        names = ", ".join(v["name"] for v in INDEX_CONFIG.values())
        print(f"指数 {period} 当期重采样（日线→{period}，{len(INDEX_CONFIG)} 个）: {names}")
    results: List[CollectResult] = []
    for ts_code in INDEX_CONFIG:
        try:
            res = synthesize_index_period_from_daily(ts_code, period, verbose, root)
        except Exception as e:
            res = CollectResult(code=ts_code, period=period, ok=False,
                                message=f"重采样异常: {str(e)[:60]}")
            if verbose:
                print(f"  ❌ [{ts_code} {period}] {res.message}")
        if res is not None:
            results.append(res)
    if verbose:
        ok = sum(1 for x in results if x.ok)
        print(f"指数 {period} 重采样完成：{ok}/{len(results)}")
    return results

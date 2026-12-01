# -*- coding: utf-8 -*-
"""
概念板块采集：列表、日线、成分股、热点与板块一览。

职责（单向依赖：sources 取数 → collectors 整型 → storage 落盘）：
  - collect_concept_list         概念/行业/风格指数列表 → concept_list.csv（pro.ths_index）
  - collect_concept_kline        概念指数日线（增量）→ {safe_name}_{code}_daily.csv（pro.ths_daily）
  - collect_concept_constituents 概念成分股 → constituents/{safe_name}_{code}_constituents.csv（pro.ths_member）
  - collect_hot_concepts         精选热门概念成分股快照（adata）

契约（与数据文件契约一致）：
  K线列序 trade_time,open,high,low,close,volume,amount（vol→volume，amount 缺则=0，不换算单位）
  成分列 ts_code,con_code,con_name（原样）；列表 ts_code,name,count,exchange,list_date,type,index_type
  热点列 概念名称,股票代码,股票名称；时间戳 %Y-%m-%d；utf-8-sig
"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import List, Optional

import pandas as pd

from ..config import (
    CONCEPT_DATA_ROOT,
    CONCEPT_DEFAULT_START,
    CONCEPT_KLINE_COLS,
    THS_INDEX_TYPE_MAP,
    HOT_CONCEPTS,
    HOT_CONCEPT_ROOT,
    CSV_ENCODING,
)
from ..storage import paths, csv_io
from .base import CollectResult

# 概念列表类型：ALL=概念+行业+风格+地区+城市；NI=概念+行业；或单一 N/I/S/R/TH
# R（地区指数，如 云南_882032）原先不在列表内，导致 concept_data_new 缺少地区板块。
_LIST_TYPES = {"ALL": ["N", "I", "S", "R", "TH"], "NI": ["N", "I"]}
# TH（同花顺特色）混杂金价等非板块指数，只取 703xxx 城市指数
_TYPE_CODE_PREFIX = {"TH": "703"}
# 明确排除的代码：上证指数(native)=991001，index_data 已单独维护，概念口径不重复
# 886088~886110 中的年份预增板块（2024三季报预增/2024年报预增/2025一季报预增/2025中报预增/
# 2025三季报预增/2025年报预增/2026一季报预增/2026中报预增）：报告期过后即失效，
# 用户确认删除本地数据并永久不再采集（2026-11-16）。
_EXCLUDE_CODES = {"991001", "886088", "886097", "886103", "886104",
                  "886106", "886107", "886109", "886110"}


def _filter_excluded(df: pd.DataFrame) -> pd.DataFrame:
    """按 ts_code 裸码剔除 _EXCLUDE_CODES（列表采集与本地列表读取共用）。"""
    if df is None or df.empty or not _EXCLUDE_CODES:
        return df
    bare = df["ts_code"].astype(str).str.split(".").str[0]
    return df[~bare.isin(_EXCLUDE_CODES)]


def clean_index_name(name: str) -> str:
    """清理指数名称生成安全文件名（实现 batch_download_all_concepts.clean_index_name）。

    去除 (A股) 等括号内容，替换 / \\ 空格 : * ? < > | 为下划线，去首尾空格/下划线。
    """
    name = re.sub(r"\([^)]*\)", "", str(name))
    for ch in ("/", "\\", " ", ":", "*", "?", "<", ">", "|"):
        name = name.replace(ch, "_")
    return name.strip().strip("_")


# ============================================================
# 概念列表
# ============================================================
def collect_concept_list(
    index_type: str = "ALL",
    verbose: bool = True,
    root=CONCEPT_DATA_ROOT,
) -> Optional[pd.DataFrame]:
    """采集同花顺指数列表 → concept_list.csv（实现 get_concept_list + save_concept_data）。

    :param index_type: ALL（概念+行业+风格+地区+城市）| NI（概念+行业）| N | I | S | R | TH
    """
    from ..sources import tushare_src
    types = _LIST_TYPES.get(index_type, [index_type])
    frames: List[pd.DataFrame] = []
    for t in types:
        try:
            df = tushare_src.fetch_ths_index(t)
        except Exception as e:
            if verbose:
                print(f"  \u274c ths_index(type={t}) \u5931\u8d25: {str(e)[:80]}")
            continue
        if df is not None and not df.empty:
            df = df.copy()
            prefix = _TYPE_CODE_PREFIX.get(t)
            if prefix:
                before = len(df)
                df = df[df["ts_code"].astype(str).str.startswith(prefix)]
                if verbose and len(df) != before:
                    print(f"  \u2139\ufe0f type={t} \u53ea\u53d6 {prefix}xxx：{before} \u2192 {len(df)}")
            if _EXCLUDE_CODES:
                df = _filter_excluded(df)
            if df.empty:
                continue
            df["index_type"] = THS_INDEX_TYPE_MAP.get(t, "\u672a\u77e5")
            frames.append(df)
            if verbose:
                print(f"  \u2705 {THS_INDEX_TYPE_MAP.get(t, t)}: {len(df)} \u4e2a")
    if not frames:
        if verbose:
            print("\u274c \u672a\u83b7\u53d6\u5230\u4efb\u4f55\u6307\u6570\u5217\u8868")
        return None
    out = pd.concat(frames, ignore_index=True)
    csv_io.write_raw_csv(out, paths.concept_list_csv(root))
    if verbose:
        print(f"\u2705 \u6982\u5ff5\u5217\u8868\u5df2\u4fdd\u5b58: {paths.concept_list_csv(root)}\uff08\u5171 {len(out)} \u4e2a\uff09")
    return out


def load_concept_list(root=CONCEPT_DATA_ROOT) -> Optional[pd.DataFrame]:
    """从磁盘读取 concept_list.csv（供 K线/成分采集复用，避免重复请求列表）。

    读取时同样剔除 _EXCLUDE_CODES，防止历史残留条目导致已排除板块被重新补全。
    """
    p = paths.concept_list_csv(root)
    if p.exists():
        return _filter_excluded(pd.read_csv(p, encoding=CSV_ENCODING))
    return None


# ============================================================
# 概念 K 线
# ============================================================
def transform_concept_kline(raw: pd.DataFrame) -> pd.DataFrame:
    """pro.ths_daily 原始 df → 概念 K 线磁盘契约（实现 batch_download_all_concepts）。

    trade_time=pd.to_datetime(trade_date)，升序；vol→volume；amount 缺则补 0；不换算单位。
    pre_close/avg_price/change/pct_change/turnover_rate 为 ths_daily 原生字段，原样保留；
    源数据缺这些列时补 NaN（保持列序不变，下游按列名取用不受影响）。
    """
    df = raw.copy()
    df["trade_time"] = pd.to_datetime(df["trade_date"])
    df = df.sort_values("trade_time")
    df = df.rename(columns={"vol": "volume"})
    if "amount" not in df.columns:
        df["amount"] = 0
    for column in CONCEPT_KLINE_COLS:
        if column not in df.columns:
            df[column] = float("nan")
    return df[CONCEPT_KLINE_COLS]


def _read_concept_existing(csv_path) -> Optional[pd.DataFrame]:
    """读现有概念 K 线（trade_time 转 datetime），不存在返回 None。"""
    csv_path = Path(csv_path)
    if not csv_path.exists():
        return None
    try:
        df = pd.read_csv(csv_path, encoding=CSV_ENCODING)
    except Exception:
        return None
    if df.empty or "trade_time" not in df.columns:
        return df
    df["trade_time"] = pd.to_datetime(df["trade_time"], errors="coerce")
    return df


def collect_concept_kline(
    concept_list_df: Optional[pd.DataFrame] = None,
    limit: Optional[int] = None,
    verbose: bool = True,
    root=CONCEPT_DATA_ROOT,
    sleep_sec: float = 0.35,
) -> dict:
    """增量更新概念指数日线（实现 update_concept_klines）。

    每个概念：读现有 trade_time 最大值 → 若已最新则跳过；否则 ths_daily(start=latest+1) 增量；
    无本地文件则 ths_daily(start=CONCEPT_DEFAULT_START) 全量。合并去重(trade_time,keep=last) 升序落盘。
    返回 {success, update, skip, fail, failed_list}。
    """
    from ..sources import tushare_src
    if concept_list_df is None:
        concept_list_df = load_concept_list(root)
    concept_list_df = _filter_excluded(concept_list_df)
    if concept_list_df is None or concept_list_df.empty:
        if verbose:
            print("\u274c \u65e0\u6982\u5ff5\u5217\u8868\uff08\u5148\u8fd0\u884c collect_concept_list\uff09")
        return {"success": 0, "update": 0, "skip": 0, "fail": 0, "failed_list": []}

    rows = concept_list_df.to_dict("records")
    if limit:
        rows = rows[:limit]
    today = datetime.now().strftime("%Y%m%d")
    stats = {"success": 0, "update": 0, "skip": 0, "fail": 0, "failed_list": []}

    for i, row in enumerate(rows, 1):
        ts_code = row["ts_code"]
        name = row["name"]
        concept_code = str(ts_code).split(".")[0]
        safe_name = clean_index_name(name)
        csv_path = paths.concept_kline_csv(safe_name, concept_code, root)
        try:
            existing = _read_concept_existing(csv_path)
            if existing is not None and not existing.empty and "trade_time" in existing.columns:
                latest = existing["trade_time"].max().strftime("%Y%m%d")
                if latest >= today:
                    stats["skip"] += 1
                    stats["success"] += 1
                    continue
                start = (pd.to_datetime(latest) + pd.Timedelta(days=1)).strftime("%Y%m%d")
                raw = tushare_src.fetch_ths_daily(ts_code, start_date=start)
                if raw is None or raw.empty:
                    stats["skip"] += 1
                    stats["success"] += 1
                    continue
                new = transform_concept_kline(raw)
                csv_io.validate_frame(new, ("trade_time",), "trade_time")
                merged = pd.concat([existing, new], ignore_index=True)
                merged = merged.drop_duplicates(subset=["trade_time"], keep="last").sort_values("trade_time")
                csv_io.write_kline_csv(merged, csv_path, period="daily", date_col="trade_time",
                                       preserve_missing_volume=True)
                stats["update"] += 1
                stats["success"] += 1
            else:
                raw = tushare_src.fetch_ths_daily(ts_code, start_date=CONCEPT_DEFAULT_START)
                if raw is None or raw.empty:
                    stats["fail"] += 1
                    stats["failed_list"].append(f"{name}_{concept_code}")
                    continue
                new = transform_concept_kline(raw)
                csv_io.write_kline_csv(new, csv_path, period="daily", date_col="trade_time")
                stats["success"] += 1
        except Exception as e:
            stats["fail"] += 1
            stats["failed_list"].append(f"{name}_{concept_code}")
            if verbose:
                print(f"  \u274c {name}_{concept_code}: {str(e)[:80]}")
        time.sleep(sleep_sec)
        if verbose and (i % 100 == 0 or i == len(rows)):
            print(f"  \u8fdb\u5ea6 {i}/{len(rows)}  \u6210\u529f {stats['success']}  \u66f4\u65b0 {stats['update']}  \u8df3\u8fc7 {stats['skip']}  \u5931\u8d25 {stats['fail']}")
    return stats


def _missing_concept_trade_dates(pro, target_date: str, index: dict, verbose: bool) -> List[str]:
    """抽样一个概念 K 线文件定 last trade_time，用 trade_cal 找出到 target_date 的缺失交易日。

    index: {ts_code: (name, csv_path)}。无可用样本时回退 [target_date]；已最新返回 []。
    """
    sample_last = None
    for _ts, (_nm, csv_path) in index.items():
        df = _read_concept_existing(csv_path)
        if df is not None and not df.empty and "trade_time" in df.columns:
            sample_last = pd.to_datetime(df["trade_time"], errors="coerce").max()
            break
    if sample_last is None or pd.isna(sample_last):
        return [target_date]
    start = (sample_last + pd.Timedelta(days=1)).strftime("%Y%m%d")
    if start > target_date:
        if verbose:
            print("\u2705 \u6982\u5ff5\u6570\u636e\u5df2\u662f\u6700\u65b0\uff0c\u65e0\u9700\u66f4\u65b0")
        return []
    try:
        cal = pro.trade_cal(exchange="SSE", start_date=start, end_date=target_date, is_open="1")
        dates = cal["cal_date"].tolist() if cal is not None and not cal.empty else []
    except Exception as e:
        if verbose:
            print(f"\u26a0\ufe0f \u83b7\u53d6\u4ea4\u6613\u65e5\u5386\u5931\u8d25: {e}")
        dates = [target_date]
    return dates or [target_date]


def collect_concept_kline_bulk(
    concept_list_df: Optional[pd.DataFrame] = None,
    trade_date: Optional[str] = None,
    verbose: bool = True,
    root=CONCEPT_DATA_ROOT,
) -> dict:
    """按交易日批量更新全部概念指数日线（pro.ths_daily(trade_date=D) 单请求/日）。

    与 collect_concept_kline 逐概念增量结果 bit 一致（Phase 0 实证 1878 概念逐位对齐）：
    对缺失交易日逐日 bulk、按 ts_code 分组，每组走与逐概念相同的 transform_concept_kline +
    （concat / drop_duplicates trade_time keep=last / sort）落盘；无本地文件的概念走
    collect_concept_kline 全量回退；批量接口异常显式打印并整批回退（不静默降级、去掉 sleep 0.35）。
    返回 {dates, update, missed, failed, fallback, downgraded}。
    """
    from ..sources import tushare_src
    if concept_list_df is None:
        concept_list_df = load_concept_list(root)
    concept_list_df = _filter_excluded(concept_list_df)
    if concept_list_df is None or concept_list_df.empty:
        if verbose:
            print("\u274c \u65e0\u6982\u5ff5\u5217\u8868\uff08\u5148\u8fd0\u884c collect_concept_list\uff09")
        return {"dates": [], "update": 0, "missed": 0, "failed": 0, "fallback": 0, "downgraded": False}

    pro = tushare_src.pro_api()
    td = trade_date or datetime.now().strftime("%Y%m%d")

    # 索引 ts_code -> (name, csv_path)；扫描 own_last + max_last
    # （下线/停更概念 last trade_time 分散，实测 1121/1170 齐平、49 个落后 ~2 月）
    index = {}
    own_last = {}
    missing_rows = []
    max_last = None
    for row in concept_list_df.to_dict("records"):
        ts_code = row["ts_code"]
        name = row["name"]
        concept_code = str(ts_code).split(".")[0]
        safe_name = clean_index_name(name)
        csv_path = paths.concept_kline_csv(safe_name, concept_code, root)
        index[ts_code] = (name, csv_path)
        if not csv_path.exists():
            missing_rows.append(row)
            continue
        df0 = _read_concept_existing(csv_path)
        if df0 is not None and not df0.empty and "trade_time" in df0.columns:
            ld = pd.to_datetime(df0["trade_time"], errors="coerce").max()
            if not pd.isna(ld):
                own_last[ts_code] = ld
                if max_last is None or ld > max_last:
                    max_last = ld

    # 批量窗口 (max_last, today]：窗口最小 -> 调用最少；无任何文件时退回抽样缺失交易日
    if max_last is not None:
        g = (max_last + pd.Timedelta(days=1)).strftime("%Y%m%d")
        dates = []
        if g <= td:
            try:
                cal = pro.trade_cal(exchange="SSE", start_date=g, end_date=td, is_open="1")
                dates = cal["cal_date"].tolist() if cal is not None and not cal.empty else []
            except Exception as e:
                if verbose:
                    print(f"\u26a0\ufe0f \u83b7\u53d6\u4ea4\u6613\u65e5\u5386\u5931\u8d25: {e}")
                dates = []
    else:
        dates = _missing_concept_trade_dates(pro, td, index, verbose)
    summary = {"dates": dates, "update": 0, "missed": 0, "failed": 0, "fallback": 0, "downgraded": False}
    if dates and verbose:
        print(f"\u5f00\u59cb\u6279\u91cf\u66f4\u65b0\u6982\u5ff5 K \u7ebf\uff08\u7f3a\u5931 {len(dates)} \u4e2a\u4ea4\u6613\u65e5\uff09...")

    # 逐日 bulk，按 ts_code 累积（异常 -> 整批回退 collect_concept_kline，不静默降级）
    pending: dict = {}
    bulk_ok = True
    empty_dates: List[str] = []
    for date in dates:
        try:
            df = tushare_src.fetch_ths_daily_bulk(date)
        except Exception as e:
            if verbose:
                print(f"\u26a0\ufe0f \u6982\u5ff5\u6279\u91cf\u53d6\u6570\u5931\u8d25\uff08{date}\uff09\uff1a{str(e)[:80]} \u2192 \u56de\u9000\u9010\u4e2a collect_concept_kline")
            bulk_ok = False
            break
        if df is None or df.empty:
            # 数据源尚未发布该交易日（同花顺指数日线收盘后 1~3 小时才更新）：
            # 必须显式记录，否则会被伪装成「成功但无变化」，看不出这一天整批丢了。
            empty_dates.append(str(date))
            continue
        for ts_code, grp in df.groupby("ts_code", sort=False):
            pending.setdefault(str(ts_code), []).append(grp)

    summary["empty_dates"] = empty_dates
    if not bulk_ok:
        st = collect_concept_kline(concept_list_df=concept_list_df, verbose=verbose, root=root)
        summary["downgraded"] = True
        summary["update"] = st.get("update", 0)
        summary["failed"] = st.get("fail", 0)
        summary["fallback"] = st.get("success", 0) + summary["failed"]
        summary["counts"] = {"total": len(index), "success": st.get("success", 0),
                             "failed": summary["failed"]}
        if verbose:
            print(f"概念 K 线逐个处理完成：成功 {st.get('success', 0)} | "
                  f"更新 {summary['update']} | 失败 {summary['failed']}", flush=True)
        return summary

    # 分发：齐平概念 bulk 追加（filter > own_last，绝不覆盖）；落后概念 -> 逐个增量回退
    lagging_rows = []
    for ts_code, (name, csv_path) in index.items():
        if not csv_path.exists():
            continue  # missing_rows 已收集 -> 全量回退
        ld = own_last.get(ts_code)
        if ld is None or (max_last is not None and ld < max_last):
            lagging_rows.append({"ts_code": ts_code, "name": name})  # 落后 -> 逐个增量
            continue
        dfs = pending.get(ts_code)
        if not dfs:
            continue  # 齐平但窗口内无新 bar
        try:
            new = transform_concept_kline(pd.concat(dfs, ignore_index=True))
            existing = _read_concept_existing(csv_path)
            if existing is not None and not existing.empty:
                own = pd.to_datetime(existing["trade_time"], errors="coerce").max()
                new = new[pd.to_datetime(new["trade_time"]) > own]  # 仅追加 own_last 之后
                if new.empty:
                    continue
                merged = pd.concat([existing, new], ignore_index=True)
                merged = merged.drop_duplicates(subset=["trade_time"], keep="last").sort_values("trade_time")
            else:
                merged = new
            csv_io.validate_frame(new, ("trade_time",), "trade_time")
            csv_io.write_kline_csv(merged, csv_path, period="daily", date_col="trade_time",
                                   preserve_missing_volume=True)
            summary["update"] += 1
        except Exception as e:
            summary["failed"] += 1
            if verbose:
                print(f"  \u26a0\ufe0f \u5199\u5165\u5931\u8d25 {name}: {str(e)[:80]}")

    # 逐个回退：无本地文件（全量）+ 落后（增量）概念，与 collect_concept_kline 逐概念语义一致
    fallback_rows = missing_rows + lagging_rows
    if fallback_rows:
        st = collect_concept_kline(concept_list_df=pd.DataFrame(fallback_rows), verbose=verbose, root=root)
        summary["fallback"] = st.get("success", 0) + st.get("fail", 0)
        summary["failed"] += st.get("fail", 0)
        # fallback 是处理次数，不能由结果适配器全部当成成功数。
        summary["counts"] = {"total": len(index),
                             "success": summary["update"] + st.get("success", 0),
                             "failed": summary["failed"]}
        summary["update"] += st.get("update", 0)

    # bulk 有、不在概念列表 -> missed（与逐个一致：跳过）
    summary["missed"] = len([t for t in pending if t not in index])
    if "counts" in summary:
        summary["counts"]["missing"] = summary["missed"]

    if verbose:
        print(f"\u2705 \u6982\u5ff5 K \u7ebf\u6279\u91cf\u5b8c\u6210\uff1a\u8ffd\u52a0 {summary['update']} | "
              f"\u843d\u540e/\u65e0\u6587\u4ef6\u9010\u4e2a {summary['fallback']} | \u672a\u5339\u914d {summary['missed']} | "
              f"\u5931\u8d25 {summary['failed']}")
        if empty_dates:
            head = ", ".join(empty_dates[:5]) + ("..." if len(empty_dates) > 5 else "")
            print(f"\u26a0\ufe0f \u6982\u5ff5 K \u7ebf\uff1a{len(empty_dates)} \u4e2a\u4ea4\u6613\u65e5\u6570\u636e\u6e90\u5c1a\u65e0\u8fd4\u56de"
                  f"\uff08{head}\uff09\uff0c\u8be5\u65e5\u672a\u843d\u76d8 \u2014\u2014 \u540c\u82b1\u987a\u6307\u6570\u65e5\u7ebf\u901a\u5e38\u6536\u76d8\u540e"
                  f" 1~3 \u5c0f\u65f6\u53d1\u5e03\uff0c\u4e0b\u6b21\u8fd0\u884c\u4f1a\u81ea\u52a8\u91cd\u8bd5", flush=True)
        if dates and not pending and bulk_ok and empty_dates:
            print(f"\u274c \u6982\u5ff5 K \u7ebf\u672c\u6b21\u672a\u66f4\u65b0\uff1a{len(dates)} \u4e2a\u5019\u9009\u4ea4\u6613\u65e5\u5168\u90e8\u65e0\u6570\u636e\u8fd4\u56de", flush=True)
    return summary


# ============================================================
# 概念成分股
# ============================================================
def collect_concept_constituents(
    concept_list_df: Optional[pd.DataFrame] = None,
    limit: Optional[int] = None,
    verbose: bool = True,
    root=CONCEPT_DATA_ROOT,
    sleep_sec: float = 0.35,
    workers: int = 4,
    delay: float = 0.1,
    max_retry: int = 3,
) -> dict:
    """采集概念成分股（实现 download_concept_constituents，pro.ths_member 原样落盘）。

    workers>1 时用 ThreadPoolExecutor 并发：每个概念落独立 CSV，走与串行完全相同的
    fetch_ths_member + write_raw_csv 路径，故落盘 bit 一致；含限流重试（识别“频率/rate
    limit”→ sleep 20*attempt，实现 collect_sw_constituents）。outcomes 按原始顺序聚合，
    stats/failed_list 与串行一致。workers<=1 退回原串行行为（保留 sleep_sec 节流）。
    Phase 0 实证 6 路 ths_member 无限流，默认 workers=4 保守。
    返回 {success, fail, no_data, failed_list}。无成分股数据不计入失败（概念存在但 tushare 未提供）。
    """
    from ..sources import tushare_src
    if concept_list_df is None:
        concept_list_df = load_concept_list(root)
    concept_list_df = _filter_excluded(concept_list_df)
    if concept_list_df is None or concept_list_df.empty:
        if verbose:
            print("\u274c \u65e0\u6982\u5ff5\u5217\u8868\uff08\u5148\u8fd0\u884c collect_concept_list\uff09")
        return {"success": 0, "fail": 0, "no_data": 0, "failed_list": []}

    rows = concept_list_df.to_dict("records")
    if limit:
        rows = rows[:limit]
    total = len(rows)
    concurrent = bool(workers and workers > 1 and total > 1)
    if verbose:
        mode = f"\u5e76\u53d1 {workers}" if concurrent else "\u4e32\u884c"
        print(f"\u6982\u5ff5\u6210\u5206\u80a1\u91c7\u96c6\uff1a\u5171 {total} \u4e2a\u6982\u5ff5 | {mode}")

    def _fetch_member(ts_code):
        """fetch_ths_member + \u9650\u6d41\u91cd\u8bd5\uff08\u8bc6\u522b\u9891\u7387/rate limit \u2192 sleep 20*attempt\uff09"""
        last_err = None
        for attempt in range(1, max_retry + 1):
            try:
                return tushare_src.fetch_ths_member(ts_code)
            except Exception as e:
                msg = str(e)
                if "\u9891\u7387" in msg or "rate limit" in msg.lower():
                    wait = 20 * attempt
                    last_err = e
                    if verbose:
                        print(f"  [WAIT] \u9891\u7387\u9650\u5236\uff0c\u7b49\u5f85 {wait}s ({attempt}/{max_retry})")
                    time.sleep(wait)
                    continue
                raise
        if last_err:
            raise last_err
        return None

    # outcomes[i] = (status, name, concept_code, err)；按原始顺序聚合 -> stats/failed_list 与串行一致
    outcomes: List[Optional[tuple]] = [None] * total
    lock = Lock()
    done = [0]

    def _work(i, row):
        ts_code = row["ts_code"]
        name = row["name"]
        concept_code = str(ts_code).split(".")[0]
        safe_name = clean_index_name(name)
        csv_path = paths.concept_constituents_csv(safe_name, concept_code, root)
        try:
            df = _fetch_member(ts_code)
            if df is None or df.empty:
                out = ("no_data", name, concept_code, None)
            else:
                csv_io.write_raw_csv(df, csv_path)
                out = ("success", name, concept_code, None)
        except Exception as e:
            out = ("fail", name, concept_code, str(e)[:80])
        with lock:
            outcomes[i] = out
            done[0] += 1
            if verbose and (done[0] % 100 == 0 or done[0] == total):
                print(f"  \u8fdb\u5ea6 {done[0]}/{total}")

    if concurrent:
        def _task(i, row):
            if delay > 0:
                time.sleep(delay)
            _work(i, row)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_task, i, row) for i, row in enumerate(rows)]
            for f in as_completed(futures):
                f.result()
    else:
        for i, row in enumerate(rows):
            _work(i, row)
            time.sleep(sleep_sec)

    stats = {"success": 0, "fail": 0, "no_data": 0, "failed_list": []}
    for out in outcomes:
        if out is None:
            continue
        status, name, concept_code, err = out
        if status == "no_data":
            stats["no_data"] += 1
            stats["success"] += 1
        elif status == "fail":
            stats["fail"] += 1
            stats["failed_list"].append(f"{name}_{concept_code}")
            if verbose and err:
                print(f"  \u274c {name}_{concept_code}: {err}")
        else:
            stats["success"] += 1
    return stats


# ============================================================
# 热门概念（adata）
# ============================================================
def collect_hot_concepts(
    concepts: Optional[List[str]] = None,
    verbose: bool = True,
    root=HOT_CONCEPT_ROOT,
    sleep_sec: float = 0.3,
) -> Optional[pd.DataFrame]:
    """采集精选热门概念成分股快照（实现 get_hot_concepts，adata 数据源）。

    落盘 {root}/热门概念成分股_{timestamp}.csv，列 概念名称,股票代码,股票名称。
    """
    from ..sources import adata_src
    concepts = concepts or HOT_CONCEPTS
    frames: List[pd.DataFrame] = []
    failed: List[str] = []
    for i, cname in enumerate(concepts, 1):
        try:
            cons = adata_src.concept_constituent_ths(name=cname)
            if cons is not None and not cons.empty:
                cons = cons.copy()
                cons["\u6982\u5ff5\u540d\u79f0"] = cname
                frames.append(cons)
                if verbose:
                    print(f"  [{i}/{len(concepts)}] \u2713 {cname}: {len(cons)} \u53ea")
            else:
                failed.append(cname)
                if verbose:
                    print(f"  [{i}/{len(concepts)}] \u26a0 {cname}: \u65e0\u6570\u636e")
        except Exception as e:
            failed.append(cname)
            if verbose:
                print(f"  [{i}/{len(concepts)}] \u274c {cname}: {str(e)[:60]}")
        time.sleep(sleep_sec)

    if not frames:
        if verbose:
            print("\u274c \u6ca1\u6709\u83b7\u53d6\u5230\u70ed\u95e8\u6982\u5ff5\u6570\u636e")
        return None
    result = pd.concat(frames, ignore_index=True)
    # 列名归一（实现 get_hot_concepts：兼容 stock_code/short_name 与 code/name 两种返回）
    if "stock_code" in result.columns and "short_name" in result.columns:
        result = result[["\u6982\u5ff5\u540d\u79f0", "stock_code", "short_name"]]
        result.columns = ["\u6982\u5ff5\u540d\u79f0", "\u80a1\u7968\u4ee3\u7801", "\u80a1\u7968\u540d\u79f0"]
    elif "code" in result.columns and "name" in result.columns:
        result = result[["\u6982\u5ff5\u540d\u79f0", "code", "name"]]
        result.columns = ["\u6982\u5ff5\u540d\u79f0", "\u80a1\u7968\u4ee3\u7801", "\u80a1\u7968\u540d\u79f0"]
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = Path(root) / f"\u70ed\u95e8\u6982\u5ff5\u6210\u5206\u80a1_{timestamp}.csv"
    csv_io.write_raw_csv(result, out_path)
    if verbose:
        _concept_col = "\u6982\u5ff5\u540d\u79f0"
        _n_concept = result[_concept_col].nunique()
        print(f"\u2705 \u70ed\u95e8\u6982\u5ff5\u5df2\u4fdd\u5b58: {out_path}\uff08{_n_concept} \u6982\u5ff5 / {len(result)} \u6761\uff09")
        if failed:
            print(f"  \u5931\u8d25: {', '.join(failed)}")
    return result

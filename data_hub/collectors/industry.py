# -*- coding: utf-8 -*-
"""
行业数据采集，行业数据采集：
  支持申万 K 线与成分、同花顺行业一览与成分、板块一览。

职责（单向依赖：sources 取数 → collectors 整型 → storage 落盘）：
  - collect_sw_kline              申万行业日线（增量）→ sw_industry/{code}_daily.csv（pro.sw_daily）
  - collect_sw_constituents       申万三级成分 → sw_constituents_{all,L1,L2,L3}.csv（pro.index_member_all）供行业分析使用
  - collect_ths_industry_summary  同花顺行业一览快照（akshare）
  - collect_ths_industry_constituents 同花顺行业成分股快照（akshare）
  - collect_sector_boards         东财+同花顺板块一览（collect_sectors 去重后唯一价值）

契约（与数据文件契约一致）：
  申万 K 线 sw_industry/{code_num}_daily.csv，列 trade_date,close,amount（trade_date=zfill(8) 字符串，不换算）
  申万成分 sw_constituents_all.csv，列 level,index_code,industry_name,con_code,con_name,in_date,out_date
  输入依赖 sw_industry_list.csv（index_code,industry_name,level,parent_code；由上游数据准备，data_hub 只读）
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import List, Optional
from uuid import uuid4

import pandas as pd

from ..config import (
    INDUSTRY_ROOT,
    SW_DEFAULT_START,
    SW_KLINE_COLS,
    SW_CONSTITUENT_COLS,
    TUSHARE_RATE_SLEEP,
    CSV_ENCODING,
)
from ..storage import paths, csv_io
from ..storage.atomic import write_json
from ..storage.snapshot import publish_snapshot

# 申万成分 normalize 保留列（实现 update_sw_constituents.normalize）
_SW_KEEP_COLS = [
    "l1_code", "l1_name", "l2_code", "l2_name", "l3_code", "l3_name",
    "ts_code", "name", "in_date", "out_date", "is_new",
]
# 三级拆分配置（level, code_col, name_col）
_SW_LEVELS = [("L1", "l1_code", "l1_name"), ("L2", "l2_code", "l2_name"), ("L3", "l3_code", "l3_name")]


def _norm_sw_trade_date(x) -> str:
    """trade_date 归一为 zfill(8) 字符串（实现 update_sw_industry_kline：str(int(float(x))).zfill(8)）"""
    return str(int(float(x))).zfill(8)


# ============================================================
# 申万行业列表（只读输入）
# ============================================================
def load_sw_industry_list(level: str = "all", root=INDUSTRY_ROOT) -> Optional[pd.DataFrame]:
    """读 sw_industry_list.csv（index_code,industry_name,level,parent_code），按 level 过滤。

    level='all' 返回全部；否则仅返回该级别（L1/L2/L3）。文件不存在返回 None。
    """
    p = paths.sw_industry_list_csv(root)
    if not p.exists():
        return None
    df = pd.read_csv(p, dtype={"index_code": str})
    if level and level.lower() != "all":
        df = df[df["level"] == level].copy()
    cols = [c for c in ["index_code", "industry_name", "level"] if c in df.columns]
    return df[cols]


# ============================================================
# 申万 K 线
# ============================================================
def _shape_sw_kline(raw: pd.DataFrame) -> pd.DataFrame:
    """pro.sw_daily 原始 df → 申万 K 线契约（trade_date zfill(8) 字符串，close, amount，升序）"""
    df = raw[[c for c in SW_KLINE_COLS if c in raw.columns]].copy()
    df["trade_date"] = df["trade_date"].apply(_norm_sw_trade_date)
    return df.sort_values("trade_date")


def _merge_sw_kline(local_df: pd.DataFrame, df_new: pd.DataFrame) -> pd.DataFrame:
    """合并申万 K 线（字符串 trade_date 去重 keep=last，升序；实现 update_sw_industry_kline）"""
    if "amount" in local_df.columns:
        combined = pd.concat([local_df, df_new], ignore_index=True)
    else:
        combined = pd.concat([local_df[["trade_date", "close"]], df_new], ignore_index=True)
    combined["trade_date"] = combined["trade_date"].apply(_norm_sw_trade_date)
    combined = combined.drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date")
    return combined


def collect_sw_kline(
    level: str = "all",
    limit: Optional[int] = None,
    verbose: bool = True,
    root=INDUSTRY_ROOT,
    sleep_sec: float = TUSHARE_RATE_SLEEP,
    industries_df: Optional[pd.DataFrame] = None,
) -> dict:
    """增量更新申万行业日线（实现 update_sw_industry_kline.update_all_industries）。

    返回 {success, update, skip, fail, records}。依赖 sw_industry_list.csv 提供行业清单；
    industries_df 非空时仅更新该子集（供 collect_sw_kline_bulk 落后/无文件行业逐个回退）。
    """
    from ..sources import tushare_src
    industries = industries_df if industries_df is not None else load_sw_industry_list(level, root)
    if industries is None or industries.empty:
        if verbose:
            print(f"\u274c \u7533\u4e07\u884c\u4e1a\u5217\u8868\u4e0d\u5b58\u5728: {paths.sw_industry_list_csv(root)}")
        return {"success": 0, "update": 0, "skip": 0, "fail": 0, "records": 0}

    rows = industries.to_dict("records")
    if limit:
        rows = rows[:limit]
    today = datetime.now().strftime("%Y%m%d")
    stats = {"success": 0, "update": 0, "skip": 0, "fail": 0, "records": 0}
    if verbose:
        print(f"\u7533\u4e07\u884c\u4e1a K \u7ebf\u66f4\u65b0\uff1a\u5171 {len(rows)} \u4e2a\u884c\u4e1a\uff08level={level}\uff09")

    for i, ind in enumerate(rows, 1):
        index_code = str(ind["index_code"])
        ts_code = index_code if ".SI" in index_code else f"{index_code}.SI"
        code_num = index_code.replace(".SI", "")
        csv_path = paths.sw_kline_csv(code_num, root)
        try:
            if csv_path.exists():
                local_df = pd.read_csv(csv_path, dtype={"trade_date": str}, encoding=CSV_ENCODING)
                if local_df.empty or "trade_date" not in local_df.columns:
                    raise ValueError("\u672c\u5730\u683c\u5f0f\u5f02\u5e38")
                latest = local_df["trade_date"].max().strip()
                if int(latest) >= int(today):
                    stats["skip"] += 1
                    continue
                start = (pd.to_datetime(latest, format="%Y%m%d") + pd.Timedelta(days=1)).strftime("%Y%m%d")
                raw = tushare_src.fetch_sw_daily(ts_code, start_date=start, end_date=today)
                time.sleep(sleep_sec)
                if raw is None or raw.empty:
                    stats["skip"] += 1
                    continue
                df_new = _shape_sw_kline(raw)
                combined = _merge_sw_kline(local_df, df_new)
                csv_io.write_raw_csv(combined, csv_path)
                stats["update"] += 1
                stats["records"] += len(df_new)
            else:
                raw = tushare_src.fetch_sw_daily(ts_code, start_date=SW_DEFAULT_START, end_date=today)
                time.sleep(sleep_sec)
                if raw is None or raw.empty:
                    stats["fail"] += 1
                    continue
                df = _shape_sw_kline(raw)
                csv_io.write_raw_csv(df, csv_path)
                stats["success"] += 1
                stats["records"] += len(df)
        except Exception as e:
            stats["fail"] += 1
            if verbose:
                print(f"  \u274c {index_code}: {str(e)[:80]}")
        if verbose and (i % 50 == 0 or i == len(rows)):
            print(f"  \u8fdb\u5ea6 {i}/{len(rows)}  \u65b0\u5efa {stats['success']}  \u66f4\u65b0 {stats['update']}  \u8df3\u8fc7 {stats['skip']}  \u5931\u8d25 {stats['fail']}")
    return stats


def _missing_sw_trade_dates(pro, target_date: str, index: dict, verbose: bool) -> List[str]:
    """抽样一个申万 K 线文件定 last trade_date，用 trade_cal 找出到 target_date 的缺失交易日。

    index: {ts_code: (code_num, csv_path)}。无可用样本时回退 [target_date]；已最新返回 []。
    """
    sample_last = None
    for _ts, (_cn, csv_path) in index.items():
        if not csv_path.exists():
            continue
        try:
            df = pd.read_csv(csv_path, dtype={"trade_date": str}, encoding=CSV_ENCODING)
        except Exception:
            continue
        if df is not None and not df.empty and "trade_date" in df.columns:
            sample_last = df["trade_date"].apply(_norm_sw_trade_date).max()
            break
    if not sample_last:
        return [target_date]
    start = (pd.to_datetime(sample_last, format="%Y%m%d") + pd.Timedelta(days=1)).strftime("%Y%m%d")
    if start > target_date:
        if verbose:
            print("\u2705 \u7533\u4e07\u6570\u636e\u5df2\u662f\u6700\u65b0\uff0c\u65e0\u9700\u66f4\u65b0")
        return []
    try:
        cal = pro.trade_cal(exchange="SSE", start_date=start, end_date=target_date, is_open="1")
        dates = cal["cal_date"].tolist() if cal is not None and not cal.empty else []
    except Exception as e:
        if verbose:
            print(f"\u26a0\ufe0f \u83b7\u53d6\u4ea4\u6613\u65e5\u5386\u5931\u8d25: {e}")
        dates = [target_date]
    return dates or [target_date]


def collect_sw_kline_bulk(
    level: str = "all",
    trade_date: Optional[str] = None,
    verbose: bool = True,
    root=INDUSTRY_ROOT,
) -> dict:
    """按交易日批量更新申万行业日线（pro.sw_daily(trade_date=D) 单请求/日）。

    与 collect_sw_kline 逐行业增量结果 bit 一致（Phase 0 实证 439 行业逐位对齐）：
    对缺失交易日逐日 bulk、按 ts_code 分组，每组走与逐行业相同的 _shape_sw_kline +
    _merge_sw_kline 落盘（trade_date zfill(8) 字符串，close/amount 不换算）；无本地文件的
    行业走全量回退（fetch_sw_daily from SW_DEFAULT_START）；批量接口异常显式打印并整批回退
    collect_sw_kline（不静默降级、去掉 sleep）。返回 {dates, update, missed, failed, fallback, downgraded}。
    """
    from ..sources import tushare_src
    industries = load_sw_industry_list(level, root)
    if industries is None or industries.empty:
        if verbose:
            print(f"\u274c \u7533\u4e07\u884c\u4e1a\u5217\u8868\u4e0d\u5b58\u5728: {paths.sw_industry_list_csv(root)}")
        return {"dates": [], "update": 0, "missed": 0, "failed": 0, "fallback": 0, "downgraded": False}

    pro = tushare_src.pro_api()
    td = trade_date or datetime.now().strftime("%Y%m%d")

    # 索引 ts_code -> (code_num, csv_path)；扫描 own_last + max_last
    # （退市/停更申万行业 last trade_date 分散，实测 413/436 齐平、16 个停在 2021、7 个停在 2024）
    index = {}
    ind_row = {}
    own_last = {}
    max_last = None
    for ind in industries.to_dict("records"):
        index_code = str(ind["index_code"])
        ts_code = index_code if ".SI" in index_code else f"{index_code}.SI"
        code_num = index_code.replace(".SI", "")
        csv_path = paths.sw_kline_csv(code_num, root)
        index[ts_code] = (code_num, csv_path)
        ind_row[ts_code] = ind
        if not csv_path.exists():
            continue
        try:
            ldf = pd.read_csv(csv_path, dtype={"trade_date": str}, encoding=CSV_ENCODING)
        except Exception:
            ldf = None
        if ldf is not None and not ldf.empty and "trade_date" in ldf.columns:
            ld = ldf["trade_date"].apply(_norm_sw_trade_date).max()
            own_last[ts_code] = ld
            if max_last is None or ld > max_last:
                max_last = ld

    # 批量窗口 (max_last, today]：窗口最小 -> 调用最少；无任何文件时退回抽样缺失交易日
    if max_last is not None:
        g = (pd.to_datetime(max_last, format="%Y%m%d") + pd.Timedelta(days=1)).strftime("%Y%m%d")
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
        dates = _missing_sw_trade_dates(pro, td, index, verbose)
    summary = {"dates": dates, "update": 0, "missed": 0, "failed": 0, "fallback": 0, "downgraded": False}
    if dates and verbose:
        print(f"\u5f00\u59cb\u6279\u91cf\u66f4\u65b0\u7533\u4e07 K \u7ebf\uff08level={level}\uff0c\u7f3a\u5931 {len(dates)} \u4e2a\u4ea4\u6613\u65e5\uff09...")

    # 逐日 bulk，按 ts_code 累积（异常 -> 整批回退 collect_sw_kline，不静默降级）
    pending: dict = {}
    bulk_ok = True
    empty_dates: List[str] = []
    for date in dates:
        try:
            df = tushare_src.fetch_sw_daily_bulk(date)
        except Exception as e:
            if verbose:
                print(f"\u26a0\ufe0f \u7533\u4e07\u6279\u91cf\u53d6\u6570\u5931\u8d25\uff08{date}\uff09\uff1a{str(e)[:80]} \u2192 \u56de\u9000\u9010\u4e2a collect_sw_kline")
            bulk_ok = False
            break
        if df is None or df.empty:
            # sw_daily 当日数据通常 20:00 后才发布，空返回必须显式记录，
            # 否则会被伪装成「成功但无变化」，整日数据静默丢失。
            empty_dates.append(str(date))
            continue
        for ts_code, grp in df.groupby("ts_code", sort=False):
            pending.setdefault(str(ts_code), []).append(grp)

    summary["empty_dates"] = empty_dates
    if not bulk_ok:
        st = collect_sw_kline(level=level, verbose=verbose, root=root)
        summary["downgraded"] = True
        summary["update"] = st.get("update", 0)
        summary["fallback"] = st.get("success", 0)
        return summary

    # 分发：齐平行业 bulk 追加（filter trade_date > own_last，绝不覆盖）；落后/无文件 -> 逐个回退
    fallback_inds = []
    for ts_code, (code_num, csv_path) in index.items():
        ld = own_last.get(ts_code)
        if not csv_path.exists():
            fallback_inds.append(ind_row[ts_code])  # 无文件 -> 全量
            continue
        if ld is None or (max_last is not None and ld < max_last):
            fallback_inds.append(ind_row[ts_code])  # 落后 -> 逐个增量
            continue
        dfs = pending.get(ts_code)
        if not dfs:
            continue  # 齐平但窗口内无新 bar
        try:
            df_new = _shape_sw_kline(pd.concat(dfs, ignore_index=True))
            if df_new.empty:
                continue
            df_new = df_new[df_new["trade_date"] > ld]  # 仅追加 own_last 之后
            if df_new.empty:
                continue
            local_df = pd.read_csv(csv_path, dtype={"trade_date": str}, encoding=CSV_ENCODING)
            combined = _merge_sw_kline(local_df, df_new)
            csv_io.write_raw_csv(combined, csv_path)
            summary["update"] += 1
        except Exception as e:
            summary["failed"] += 1
            if verbose:
                print(f"  \u26a0\ufe0f \u5199\u5165\u5931\u8d25 {ts_code}: {str(e)[:80]}")

    # 逐个回退：无文件（全量）+ 落后（增量）行业，与 collect_sw_kline 逐行业语义一致
    if fallback_inds:
        st = collect_sw_kline(level=level, verbose=verbose, root=root,
                              industries_df=pd.DataFrame(fallback_inds))
        summary["fallback"] = st.get("success", 0) + st.get("update", 0) + st.get("skip", 0)

    # bulk 有、不在行业列表 -> missed（与逐个一致：跳过）
    summary["missed"] = len([t for t in pending if t not in index])

    if verbose:
        print(f"\u2705 \u7533\u4e07 K \u7ebf\u6279\u91cf\u5b8c\u6210\uff1a\u8ffd\u52a0 {summary['update']} | "
              f"\u843d\u540e/\u65e0\u6587\u4ef6\u9010\u4e2a {summary['fallback']} | \u672a\u5339\u914d {summary['missed']} | "
              f"\u5931\u8d25 {summary['failed']}")
        if empty_dates:
            head = ", ".join(empty_dates[:5]) + ("..." if len(empty_dates) > 5 else "")
            print(f"\u26a0\ufe0f \u7533\u4e07 K \u7ebf\uff1a{len(empty_dates)} \u4e2a\u4ea4\u6613\u65e5\u6570\u636e\u6e90\u5c1a\u65e0\u8fd4\u56de"
                  f"\uff08{head}\uff09\uff0c\u8be5\u65e5\u672a\u843d\u76d8 \u2014\u2014 sw_daily \u901a\u5e38 20:00 \u540e\u53d1\u5e03\uff0c"
                  f"\u4e0b\u6b21\u8fd0\u884c\u4f1a\u81ea\u52a8\u91cd\u8bd5", flush=True)
    return summary


# ============================================================
# 申万成分股
# ============================================================
def _sw_normalize(df: pd.DataFrame) -> pd.DataFrame:
    """规范列名并剔除缺失 ts_code 的行（实现 update_sw_constituents.normalize）"""
    cols = [c for c in _SW_KEEP_COLS if c in df.columns]
    df = df[cols].copy()
    if "ts_code" in df.columns:
        df = df[df["ts_code"].notna()].copy()
    return df


def _sw_build_all_level(all_df: pd.DataFrame) -> pd.DataFrame:
    """原始明细拆成三级长表（实现 update_sw_constituents.build_all_level）。

    输出列：level,index_code,industry_name,con_code,con_name,in_date,out_date
    """
    frames: List[pd.DataFrame] = []
    for lvl, code_col, name_col in _SW_LEVELS:
        if code_col not in all_df.columns:
            continue
        sub = all_df[[code_col, name_col, "ts_code", "name", "in_date", "out_date"]].copy()
        sub = sub[sub[code_col].notna() & (sub[code_col] != "")]
        sub.rename(columns={code_col: "index_code", name_col: "industry_name",
                            "name": "con_name", "ts_code": "con_code"}, inplace=True)
        sub.insert(0, "level", lvl)
        sub = sub.drop_duplicates(subset=["level", "index_code", "con_code"], keep="last")
        frames.append(sub)
    if not frames:
        return pd.DataFrame(columns=SW_CONSTITUENT_COLS)
    long_df = pd.concat(frames, ignore_index=True)
    long_df = long_df.sort_values(["level", "index_code", "con_code"])
    return long_df[[c for c in SW_CONSTITUENT_COLS if c in long_df.columns]]


def collect_sw_constituents(
    verbose: bool = True,
    root=INDUSTRY_ROOT,
    sleep_sec: float = TUSHARE_RATE_SLEEP,
    max_retry: int = 3,
    workers: int = 4,
    delay: float = 0.1,
) -> dict:
    """申万行业成分股本地化抓取（实现 update_sw_constituents.main）。

    按 L1 逐个调 index_member_all（is_new='Y'），归并为三级长表，落盘 4 份：
      sw_constituents_all.csv + sw_constituents_{L1,L2,L3}.csv
    workers>1 时用 ThreadPoolExecutor 并发抓取各 L1（保留原有限流重试/退避）；frames 按
    原始 L1 顺序聚合 -> concat/build_all_level/落盘与串行 bit 一致。workers<=1 退回串行。
    返回 {ok, fail, rows, all_rows}。
    """
    from ..sources import tushare_src
    industries = load_sw_industry_list("L1", root)
    if industries is None or industries.empty:
        if verbose:
            print(f"\u274c \u65e0\u6cd5\u4ece {paths.sw_industry_list_csv(root)} \u8bfb\u53d6 L1 \u884c\u4e1a")
        return {"ok": 0, "fail": 0, "rows": 0, "all_rows": 0,
                "status": "blocked", "missing_groups": [], "message": "缺少申万 L1 分类前置文件"}

    l1_list = industries.to_dict("records")
    total = len(l1_list)
    concurrent = bool(workers and workers > 1 and total > 1)
    if verbose:
        mode = f"\u5e76\u53d1 {workers}" if concurrent else "\u4e32\u884c"
        print(f"\u7533\u4e07\u6210\u5206\u80a1\u6293\u53d6\uff1a\u5171 {total} \u4e2a L1 \u884c\u4e1a | {mode}")

    def _fetch_l1(l1_code):
        """index_member_all + \u9650\u6d41\u91cd\u8bd5\uff08\u4fdd\u7559\u539f\u6709\u9000\u907f\u903b\u8f91\uff09\u2192 normalize \u540e\u7684 df \u6216 None"""
        df = None
        for attempt in range(1, max_retry + 1):
            try:
                df = tushare_src.fetch_index_member_all(l1_code, is_new="Y")
                break
            except Exception as e:
                msg = str(e)
                if "\u9891\u7387" in msg or "rate limit" in msg.lower():
                    wait = 20 * attempt
                    if verbose:
                        print(f"  [WAIT] \u9891\u7387\u9650\u5236\uff0c\u7b49\u5f85 {wait}s ({attempt}/{max_retry})")
                    time.sleep(wait)
                    continue
                if verbose:
                    print(f"  [FAIL] {l1_code}: {type(e).__name__}")
                df = None
                break
        if df is None or df.empty:
            return None
        required = [c for c in _SW_KEEP_COLS if c != "is_new"]
        if any(c not in df for c in required):
            raise ValueError("申万成分缺少必需字段")
        nonempty = [c for c in required if c != "out_date"]
        if df[nonempty].isna().any().any() or df[nonempty].eq("").any().any():
            raise ValueError("申万成分关键字段为空")
        if not df["l1_code"].eq(l1_code).all():
            raise ValueError("申万成分返回与请求 L1 不符")
        return _sw_normalize(df)

    # frames_by_idx 按原始 L1 顺序聚合 -> 与串行 concat 顺序一致（bit 一致）
    frames_by_idx: List[Optional[pd.DataFrame]] = [None] * total
    errors = [None] * total
    lock = Lock()
    done = [0]

    def _work(i, item):
        l1_code = str(item["index_code"])
        try:
            df = _fetch_l1(l1_code)
            if df is None or df.empty:
                errors[i] = "empty_or_fetch_failed"
                df = None
        except Exception as exc:
            df = None
            errors[i] = type(exc).__name__
        with lock:
            frames_by_idx[i] = df
            done[0] += 1
            if verbose and (done[0] % 10 == 0 or done[0] == total):
                print(f"  \u8fdb\u5ea6 {done[0]}/{total}")

    if concurrent:
        def _task(i, item):
            if delay > 0:
                time.sleep(delay)
            _work(i, item)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_task, i, it) for i, it in enumerate(l1_list)]
            for f in as_completed(futures):
                f.result()
    else:
        for i, item in enumerate(l1_list):
            _work(i, item)
            time.sleep(sleep_sec)

    raw_frames = [f for f in frames_by_idx if f is not None]
    stats = {"ok": len(raw_frames), "fail": total - len(raw_frames),
             "rows": sum(len(f) for f in raw_frames), "all_rows": 0,
             "total": total, "status": "failed", "source": "tushare.index_member_all",
             "missing_groups": [str(l1_list[i]["index_code"]) for i, f in enumerate(frames_by_idx) if f is None],
             "errors": [{"code": str(l1_list[i]["index_code"]), "error_type": err}
                        for i, err in enumerate(errors) if err]}
    if stats["fail"]:
        evidence = Path(root).parent / "_audit" / uuid4().hex
        write_json(stats, evidence / "sw_constituents_failure.json")
        if raw_frames:
            csv_io.write_raw_csv(pd.concat(raw_frames, ignore_index=True), evidence / "sw_constituents_partial.csv")
        stats["evidence"] = str(evidence)
        return stats
    if not raw_frames:
        if verbose:
            print("\u274c \u672a\u62ff\u5230\u4efb\u4f55\u6210\u5206\u6570\u636e")
        return stats

    all_raw = pd.concat(raw_frames, ignore_index=True).drop_duplicates()
    long_df = _sw_build_all_level(all_raw)
    frames = {paths.sw_constituents_csv("all", root): long_df}
    frames.update({paths.sw_constituents_csv(lvl, root): long_df[long_df["level"] == lvl]
                   for lvl in ("L1", "L2", "L3")})
    marker = Path(root).parent / "_meta" / "snapshots" / "sw_constituents.json"
    try:
        manifest = publish_snapshot(frames, marker, expected_paths=list(frames),
                                    keys=("level", "index_code", "con_code"))
    except Exception as exc:
        stats.update(status="failed", error_type=type(exc).__name__, fail=total)
        return stats
    stats.update(status="success", all_rows=len(long_df), batch_id=manifest["batch"], marker=str(marker))
    if verbose:
        print(f"\u2705 \u7533\u4e07\u6210\u5206\u843d\u76d8: all={len(long_df)} \u884c\uff08L1/L2/L3 \u5df2\u62c6\u5206\uff09")
    return stats


# ============================================================
# 同花顺行业一览 / 成分（akshare 快照）
# ============================================================
def _clean_ths_pct(df: pd.DataFrame) -> pd.DataFrame:
    """百分比字符串转数值（实现 get_industry_summary 的清洗）"""
    df = df.copy()
    for col in ("\u6da8\u8dcc\u5e45", "\u9886\u6da8\u80a1-\u6da8\u8dcc\u5e45"):
        if col in df.columns and df[col].dtype == "object":
            df[col] = pd.to_numeric(df[col].astype(str).str.rstrip("%"), errors="coerce")
    return df


def collect_ths_industry_summary(verbose: bool = True, root=INDUSTRY_ROOT) -> Optional[pd.DataFrame]:
    """同花顺行业板块一览快照（实现 get_industry_summary）→ industry_data/行业板块汇总_{ts}.csv"""
    from ..sources import akshare_src
    try:
        df = akshare_src.industry_summary_ths()
    except Exception as e:
        if verbose:
            print(f"\u274c \u83b7\u53d6\u884c\u4e1a\u4e00\u89c8\u5931\u8d25: {str(e)[:80]}")
        return None
    if df is None or df.empty:
        return None
    df = _clean_ths_pct(df)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path(root) / f"\u884c\u4e1a\u677f\u5757\u6c47\u603b_{timestamp}.csv"
    csv_io.write_raw_csv(df, out)
    if verbose:
        print(f"\u2705 \u884c\u4e1a\u4e00\u89c8\u5df2\u4fdd\u5b58: {out}\uff08{len(df)} \u4e2a\u677f\u5757\uff09")
    return df


def collect_ths_industry_constituents(
    limit: Optional[int] = None,
    verbose: bool = True,
    root=INDUSTRY_ROOT,
    sleep_sec: float = 0.3,
    workers: int = 4,
    delay: float = 0.1,
    max_retry: int = 3,
) -> Optional[pd.DataFrame]:
    """同花顺行业成分股快照（实现 get_industry_constituents）。

    逐行业调 stock_board_industry_cons_em，落盘 3 份（带时间戳）：
      行业成分股_{ts}.csv / 行业成分股统计_{ts}.csv / 股票所属行业_{ts}.csv
    workers>1 时用 ThreadPoolExecutor 并发（akshare 东财，保守并发 + 限流重试）；frames/failed
    按原始行业顺序聚合 -> concat/groupby/sort 落盘与串行 bit 一致。workers<=1 退回串行。
    """
    from ..sources import akshare_src
    try:
        industries_df = akshare_src.industry_summary_ths()
    except Exception as e:
        if verbose:
            print(f"\u274c \u83b7\u53d6\u884c\u4e1a\u5217\u8868\u5931\u8d25: {str(e)[:80]}")
        return None
    if industries_df is None or industries_df.empty or "\u677f\u5757" not in industries_df.columns:
        return None

    names = industries_df["\u677f\u5757"].tolist()
    if limit:
        names = names[:limit]
    total = len(names)
    concurrent = bool(workers and workers > 1 and total > 1)
    if verbose:
        mode = f"\u5e76\u53d1 {workers}" if concurrent else "\u4e32\u884c"
        print(f"\u540c\u82b1\u987a\u884c\u4e1a\u6210\u5206\u80a1\uff1a\u5171 {total} \u4e2a\u884c\u4e1a | {mode}")

    def _fetch_cons(industry_name):
        """industry_cons_em + \u9650\u6d41\u91cd\u8bd5\uff08akshare \u4e1c\u8d22\uff0c\u4fdd\u5b88\u9000\u907f\uff09"""
        for attempt in range(1, max_retry + 1):
            try:
                return akshare_src.industry_cons_em(symbol=industry_name)
            except Exception as e:
                msg = str(e)
                low = msg.lower()
                if "\u9891\u7387" in msg or "rate limit" in low or "too many" in low or "429" in msg:
                    wait = 10 * attempt
                    if verbose:
                        print(f"  [WAIT] \u9650\u6d41\uff0c\u7b49\u5f85 {wait}s ({attempt}/{max_retry})")
                    time.sleep(wait)
                    continue
                return None
        return None

    # frames/failed 按原始行业顺序聚合 -> 与串行 concat 顺序一致（bit 一致）
    frames_by_idx: List[Optional[pd.DataFrame]] = [None] * total
    failed_flags = [False] * total
    lock = Lock()
    done = [0]

    def _work(i, industry_name):
        cons = _fetch_cons(industry_name)
        with lock:
            if cons is not None and not cons.empty:
                cons = cons.copy()
                cons["\u884c\u4e1a\u540d\u79f0"] = industry_name
                frames_by_idx[i] = cons
            else:
                failed_flags[i] = True
            done[0] += 1
            if verbose and (done[0] % 20 == 0 or done[0] == total):
                print(f"  \u8fdb\u5ea6 {done[0]}/{total}")

    if concurrent:
        def _task(i, nm):
            if delay > 0:
                time.sleep(delay)
            _work(i, nm)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_task, i, nm) for i, nm in enumerate(names)]
            for f in as_completed(futures):
                f.result()
    else:
        for i, nm in enumerate(names):
            _work(i, nm)
            time.sleep(sleep_sec)

    frames = [f for f in frames_by_idx if f is not None]
    failed = [names[i] for i in range(total) if failed_flags[i]]
    if not frames:
        if verbose:
            print("\u274c \u6ca1\u6709\u83b7\u53d6\u5230\u4efb\u4f55\u6210\u5206\u80a1\u6570\u636e")
        return None
    result = pd.concat(frames, ignore_index=True)
    if "\u4ee3\u7801" in result.columns and "\u540d\u79f0" in result.columns:
        cols = ["\u884c\u4e1a\u540d\u79f0", "\u4ee3\u7801", "\u540d\u79f0"] + [c for c in result.columns if c not in ["\u884c\u4e1a\u540d\u79f0", "\u4ee3\u7801", "\u540d\u79f0"]]
        result = result[cols]

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_io.write_raw_csv(result, Path(root) / f"\u884c\u4e1a\u6210\u5206\u80a1_{timestamp}.csv")
    stats_df = result.groupby("\u884c\u4e1a\u540d\u79f0").size().reset_index(name="\u6210\u5206\u80a1\u6570\u91cf").sort_values("\u6210\u5206\u80a1\u6570\u91cf", ascending=False)
    csv_io.write_raw_csv(stats_df, Path(root) / f"\u884c\u4e1a\u6210\u5206\u80a1\u7edf\u8ba1_{timestamp}.csv")
    stock_ind = result.groupby("\u4ee3\u7801").agg({
        "\u540d\u79f0": "first",
        "\u884c\u4e1a\u540d\u79f0": lambda x: "|".join(x),
    }).reset_index()
    stock_ind["\u884c\u4e1a\u6570\u91cf"] = stock_ind["\u884c\u4e1a\u540d\u79f0"].str.count("\\|") + 1
    stock_ind = stock_ind.sort_values("\u884c\u4e1a\u6570\u91cf", ascending=False)
    csv_io.write_raw_csv(stock_ind, Path(root) / f"\u80a1\u7968\u6240\u5c5e\u884c\u4e1a_{timestamp}.csv")
    if verbose:
        _industry_col = "\u884c\u4e1a\u540d\u79f0"
        _n_industry = result[_industry_col].nunique()
        print(f"\u2705 \u884c\u4e1a\u6210\u5206\u80a1\u5df2\u4fdd\u5b58\uff083 \u4efd\uff09: {len(result)} \u6761 / {_n_industry} \u884c\u4e1a")
    return result


# ============================================================
# 板块一览（collect_sectors 去重后的唯一价值：东财 + 同花顺）
# ============================================================
def _err_detail(e: Exception, limit: int = 240) -> str:
    """异常摘要：带上类型与底层原因，避免只剩 host 看不出真因"""
    cause = e.__cause__ or e.__context__
    text = f"{type(e).__name__}: {e}"
    if cause is not None:
        text += f" | \u5e95\u5c42: {type(cause).__name__}: {cause}"
    return text[:limit]


def collect_sector_boards(verbose: bool = True, root=INDUSTRY_ROOT) -> dict:
    """采集东财 + 同花顺板块一览。

    落盘 industry_data/sectors/{em|ths}_sectors_summary_{ts}.csv + latest_{em|ths}_sectors.csv。
    返回 {em: n|None, ths: n|None}。
    """
    from ..sources import akshare_src
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    sectors_dir = Path(root) / "sectors"
    out = {"em": None, "ths": None}

    # 东方财富（带重试，实现 collect_em_sectors）
    for attempt in range(3):
        try:
            em = akshare_src.industry_name_em()
            if em is not None and not em.empty:
                expected = int(getattr(em, "attrs", {}).get("expected_total") or 0)
                # 完整性闸门：翻页中途被断会拿到子集，绝不能拿它覆盖旧快照
                if expected and len(em) < expected * 0.95:
                    raise RuntimeError(
                        f"东财板块不完整 {len(em)}/{expected}，本次不落盘（保留上次快照）")
                data = pd.DataFrame({
                    "\u5e8f\u53f7": range(1, len(em) + 1),
                    "\u677f\u5757\u540d\u79f0": em["\u677f\u5757\u540d\u79f0"],
                    "\u677f\u5757\u4ee3\u7801": em["\u677f\u5757\u4ee3\u7801"],
                })
                csv_io.write_raw_csv(data, sectors_dir / f"em_sectors_summary_{timestamp}.csv")
                csv_io.write_raw_csv(data, sectors_dir / "latest_em_sectors.csv")
                out["em"] = len(data)
                break
        except Exception as e:
            if verbose:
                print(f"  \u26a0 \u4e1c\u8d22\u677f\u5757\u5931\u8d25({attempt + 1}/3): {_err_detail(e)}")
            time.sleep((attempt + 1) * 2)

    if out["em"] is None and verbose:
        prev = sectors_dir / "latest_em_sectors.csv"
        if prev.exists():
            try:
                prev_rows = max(len(prev.read_text(encoding="utf-8-sig").splitlines()) - 1, 0)
            except Exception:
                prev_rows = -1
            ts = datetime.fromtimestamp(prev.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            print(f"  \u2139 \u4e1c\u8d22\u677f\u5757\u672c\u6b21\u8df3\u8fc7\uff0c\u6cbf\u7528\u4e0a\u6b21\u5feb\u7167: "
                  f"{prev.name}\uff08{ts}\uff0c{prev_rows} \u884c\uff09")
        else:
            print("  \u2139 \u4e1c\u8d22\u677f\u5757\u672c\u6b21\u8df3\u8fc7\uff0c\u4e14\u65e0\u5386\u53f2\u5feb\u7167"
                  "\uff08\u4e0d\u5f71\u54cd\u540c\u82b1\u987a\u677f\u5757\u4e0e\u4e0b\u6e38\uff09")

    # 同花顺（实现 collect_ths_sectors）
    try:
        ths = akshare_src.industry_summary_ths()
        if ths is not None and not ths.empty:
            data = pd.DataFrame({
                "\u5e8f\u53f7": ths["\u5e8f\u53f7"], "\u677f\u5757\u540d\u79f0": ths["\u677f\u5757"],
                "\u6da8\u8dcc\u5e45": ths["\u6da8\u8dcc\u5e45"], "\u603b\u6210\u4ea4\u91cf": ths["\u603b\u6210\u4ea4\u91cf"],
                "\u603b\u6210\u4ea4\u989d": ths["\u603b\u6210\u4ea4\u989d"], "\u4e0a\u6da8\u5bb6\u6570": ths["\u4e0a\u6da8\u5bb6\u6570"],
                "\u4e0b\u8dcc\u5bb6\u6570": ths["\u4e0b\u8dcc\u5bb6\u6570"], "\u9886\u6da8\u80a1": ths["\u9886\u6da8\u80a1"],
            })
            csv_io.write_raw_csv(data, sectors_dir / f"ths_sectors_summary_{timestamp}.csv")
            csv_io.write_raw_csv(data, sectors_dir / "latest_ths_sectors.csv")
            out["ths"] = len(data)
    except Exception as e:
        if verbose:
            print(f"  \u26a0 \u540c\u82b1\u987a\u677f\u5757\u5931\u8d25: {_err_detail(e)}")

    if verbose:
        print(f"\u2705 \u677f\u5757\u4e00\u89c8: \u4e1c\u8d22 {out['em']} / \u540c\u82b1\u987a {out['ths']}")
    return out

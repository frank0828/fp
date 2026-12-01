# -*- coding: utf-8 -*-
"""上市状态名单：每日缓存一次 tushare stock_basic(list_status='L')。

用途：采集侧遍历本地目录前先做过滤，跳过已退市/无主的残留目录，避免为永久停供的
标的反复请求、沉积 pending 日期（曾导致每日固定重放 242 个交易日）。

存储：data/_meta/listing/listed_codes_<YYYYMMDD>.json
降级：接口失败、返回为空、或数量明显异常（少于 LISTED_MIN_EXPECTED）时返回 None，
      调用方按「不过滤」处理 —— 宁可多请求，也不能因名单缺失而漏更全市场。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional, Set

import pandas as pd

from .storage.atomic import write_json

# A 股正常上市数量下限；低于此判定接口异常，不用于过滤
LISTED_MIN_EXPECTED = 4000


def cache_path(data_root, trade_date=None) -> Path:
    """当日名单缓存路径。"""
    stamp = pd.Timestamp(trade_date or datetime.now()).strftime("%Y%m%d")
    return Path(data_root) / "_meta" / "listing" / f"listed_codes_{stamp}.json"


def listed_codes(data_root, trade_date=None, verbose: bool = True,
                 allow_fetch: bool = True) -> Optional[Set[str]]:
    """当日正常上市股票的 6 位代码集合；无法确定时返回 None（调用方不过滤）。"""
    path = cache_path(data_root, trade_date)
    if path.exists():
        try:
            codes = json.loads(path.read_text(encoding="utf-8")).get("codes") or []
            if len(codes) >= LISTED_MIN_EXPECTED:
                return set(codes)
        except Exception:  # noqa: BLE001
            pass  # 缓存损坏 -> 重新拉取
    if not allow_fetch:
        return None

    try:
        from .sources import tushare_src
        frame = tushare_src.pro_api().stock_basic(
            exchange="", list_status="L", fields="ts_code,symbol,name")
    except Exception as exc:  # noqa: BLE001
        if verbose:
            print(f"上市名单获取失败（{type(exc).__name__}），本次不做退市过滤", flush=True)
        return None
    if frame is None or frame.empty:
        if verbose:
            print("上市名单返回为空，本次不做退市过滤", flush=True)
        return None

    codes = sorted({str(s).zfill(6) for s in frame["symbol"].astype(str)})
    if len(codes) < LISTED_MIN_EXPECTED:
        if verbose:
            print(f"上市名单仅 {len(codes)} 只（少于 {LISTED_MIN_EXPECTED}），"
                  f"判定接口异常，本次不做退市过滤", flush=True)
        return None

    write_json({
        "schema_version": 1,
        "source": "tushare.stock_basic",
        "list_status": "L",
        "fetched_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "count": len(codes),
        "codes": codes,
    }, path)
    if verbose:
        print(f"上市名单已缓存：{len(codes)} 只 -> {path.name}", flush=True)
    return set(codes)

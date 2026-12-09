# -*- coding: utf-8 -*-
"""autosel · L0 数据访问层。

只读 `jrsds_xuangu/panel`（按月分区 parquet）。要点：

1. 一律指定列读取（`columns=`），250 交易日 × 5700 股的截面如果整表读，
   内存会到 GB 级；只取需要的列大约 100MB。
2. 只读跨到的月份分区，不多读。
3. 交易日历取 `panel/_meta.json` 的 `all_dates`（构建面板时记录的全量日期）。
"""
import json

import pandas as pd
import pyarrow.parquet as pq

from . import config

_SCHEMA = {}


def norm_date(value):
    """"20261202" / "2026-12-02" / "2026/12/02" → "2026-12-02"。"""
    s = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(s) == 8:
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:8])
    return ""


def meta():
    path = config.PANEL_DIR / "_meta.json"
    if not path.exists():
        return {"ok": False, "error": "面板未构建：%s" % path}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    data["ok"] = True
    return data


def trading_days():
    m = meta()
    return list(m.get("all_dates") or m.get("dates") or [])


def _schema(path):
    key = str(path)
    if key not in _SCHEMA:
        _SCHEMA[key] = pq.ParquetFile(key).schema.names
    return _SCHEMA[key]


def _month_files(ym):
    return sorted(config.PANEL_DIR.glob("ym=%s/part-*.parquet" % ym))


def read_month(ym, columns=None):
    """读某月分区（多 part 合并）；columns 传 None 读全表。"""
    files = _month_files(ym)
    if not files:
        return pd.DataFrame()
    cols = None
    if columns:
        available = set(_schema(files[0]))
        cols = [c for c in columns if c in available]
        if not cols:
            return pd.DataFrame()
    frames = [pd.read_parquet(str(path), columns=cols) for path in files]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def load(dates, columns):
    """按交易日列表切面板；只读跨到的月份分区。"""
    wanted = []
    for value in dates:
        d = norm_date(value)
        if d and d not in wanted:
            wanted.append(d)
    if not wanted:
        return pd.DataFrame()
    want = set(wanted)
    frames = []
    for ym in sorted({d[:7] for d in wanted}):
        frame = read_month(ym, columns)
        if frame.empty:
            continue
        key = "dt" if "dt" in frame.columns else "date"
        sub = frame[frame[key].isin(want)]
        if not sub.empty:
            frames.append(sub)
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    if "dt" in out.columns:
        out = out.sort_values(["code", "dt"], kind="mergesort").reset_index(drop=True)
    return out


def day(date, columns):
    return load([date], columns)


def window(end_date, days, extra=0):
    """以 end_date 结尾、长度为 days+extra 的交易日窗口（升序）。"""
    all_days = trading_days()
    end = norm_date(end_date) or (all_days[-1] if all_days else "")
    if end not in all_days:
        return []
    idx = all_days.index(end)
    start = max(0, idx - int(days) - int(extra) + 1)
    return all_days[start: idx + 1]


def next_days(date, n):
    """date 之后第 n 个交易日（不存在返回 None）。"""
    all_days = trading_days()
    d = norm_date(date)
    if d not in all_days:
        return None
    idx = all_days.index(d) + int(n)
    return all_days[idx] if 0 <= idx < len(all_days) else None

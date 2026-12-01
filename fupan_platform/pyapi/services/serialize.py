# -*- coding: utf-8 -*-
"""JSON 安全序列化。

numpy / pandas 的标量与容器统一转成原生类型：
- NaN / inf → None（前端按「—」显示，不允许变成 0 或 null 之外的值）
- Timestamp / date → 'YYYY-MM-DD'
"""
import datetime as _dt
import math

import numpy as np
import pandas as pd


def py(v):
    """标量转原生类型；无法识别的原样返回。"""
    if v is None:
        return None
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(v, (int, str)):
        return v
    if isinstance(v, (pd.Timestamp, _dt.datetime, _dt.date)):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, np.ndarray):
        return [py(x) for x in v.tolist()]
    if isinstance(v, (list, tuple)):
        return [py(x) for x in v]
    if isinstance(v, dict):
        return {str(k): py(x) for k, x in v.items()}
    return v


def series_list(s, digits=None):
    """Series → list；缺失值 → None，数值可按 digits 四舍五入。"""
    out = []
    for v in s:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            out.append(None)
            continue
        try:
            if pd.isna(v):
                out.append(None)
                continue
        except (TypeError, ValueError):
            pass
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            out.append(None)
        else:
            out.append(round(f, digits) if digits is not None else f)
    return out


def records(df):
    """DataFrame → [{列名: 值}]，全部经过 py()。"""
    if df is None or len(df) == 0:
        return []
    return [{str(k): py(v) for k, v in row.items()} for row in df.to_dict(orient='records')]


def stats_dict(s):
    """回测 stats 字典 → JSON 安全（inf 保留为 None，避免前端拿到 Infinity）。"""
    return {str(k): py(v) for k, v in (s or {}).items()}

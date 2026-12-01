# -*- coding: utf-8 -*-
"""
特征 parquet 读写契约层。

与特征文件契约一致：
  - engine=pyarrow, compression=snappy
  - index.name='date'
  - 列顺序由调用方传入的 columns 决定（base 5 OHLCV + 28 特征 [+ 8 扩展]）

增量新鲜度判据 is_fresh()：parquet mtime >= csv mtime 即视为新鲜，
按源文件时间跳过已有特征。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

import pandas as pd

from ..config import PARQUET_ENGINE, PARQUET_COMPRESSION, PARQUET_INDEX_NAME
from .atomic import write_frame, fingerprint

FEATURE_VERSION = "daily-base28-extended8-v1"


def write_features(df: pd.DataFrame, pq_path, columns: List[str], *,
                   source_path=None, source_hash=None) -> int:
    """按指定列顺序写特征 parquet，返回写入的列数。

    columns 决定列序；仅写出 df 中实际存在的列（容错缺失）。
    """
    pq_path = Path(pq_path)
    missing = set(columns) - set(df.columns)
    if missing:
        raise ValueError(f"缺少必需特征列: {sorted(missing)}")
    out_cols = list(columns)
    out = df[out_cols].copy()
    out.index.name = PARQUET_INDEX_NAME
    if not out.index.is_unique or not out.index.is_monotonic_increasing or out.index.hasnans:
        raise ValueError("特征日期索引无效")
    metadata = {"algorithm": FEATURE_VERSION, "columns": out_cols,
                "source_hash": source_hash or (fingerprint(source_path) if source_path else None),
                "state": "complete" if source_path else "unverified"}
    if source_path and fingerprint(source_path) != metadata["source_hash"]:
        raise RuntimeError("特征计算期间源数据已变化")
    write_frame(out, pq_path, parquet=True, metadata=metadata)
    return len(out_cols)


def read_features(pq_path) -> Optional[pd.DataFrame]:
    """读取特征 parquet；不存在或失败返回 None（调用方决定是否在线重算）"""
    pq_path = Path(pq_path)
    if not pq_path.exists():
        return None
    try:
        return pd.read_parquet(pq_path, engine=PARQUET_ENGINE)
    except Exception:
        return None


def is_fresh(pq_path, csv_path, columns=None) -> bool:
    """核对源内容、算法版本、参数列集合；无版本历史缓存不当作新鲜。"""
    pq_path, csv_path = Path(pq_path), Path(csv_path)
    if not pq_path.exists() or not csv_path.is_file():
        return False
    try:
        import pyarrow.parquet as pq
        schema = pq.read_schema(pq_path)
        meta = json.loads((schema.metadata or {}).get(b"data_hub", b"{}"))
        required = list(columns) if columns is not None else meta.get("columns", [])
        return (meta.get("state") == "complete"
                and meta.get("algorithm") == FEATURE_VERSION
                and meta.get("source_hash") == fingerprint(csv_path)
                and bool(required) and meta.get("columns") == required
                and set(required).issubset(schema.names))
    except (OSError, ValueError, TypeError):
        return False

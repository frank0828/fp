"""安全发布 Module：重入跨进程锁、回读校验、原子替换与乐观版本检查。

调用方在 transaction(path) 内完成读改写，write_frame 也会取同一把锁。
锁只约束使用本 Module 的写入方；不提供跨文件事务。
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from filelock import FileLock
import numpy as np
import pandas as pd


_UNSET = object()


def fingerprint(path):
    p = Path(path)
    if not p.exists():
        return None
    h = hashlib.sha256()
    with p.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def check_write_path(path):
    p = Path(path).resolve()
    if os.environ.get("DATA_HUB_DRY_RUN") == "1":
        raise PermissionError("dry-run 禁止写入")
    root = os.environ.get("DATA_HUB_WRITE_ROOT")
    if root and not p.is_relative_to(Path(root).resolve()):
        raise PermissionError(f"写入超出隔离根目录: {p}")
    return p


@lru_cache(maxsize=32768)
def _lock(path):
    return FileLock(path + ".lock")


@contextmanager
def transaction(path, timeout=30):
    """同一目标的读→合并→发布必须在此上下文内；支持嵌套。"""
    p = check_write_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with _lock(os.path.normcase(str(p))).acquire(timeout=timeout):
        yield p


def validate_frame(frame, keys=(), time_col=None, *, missing_volume_dates=(),
                   allow_missing_volume=False):
    if not isinstance(frame, pd.DataFrame) or not len(frame.columns):
        raise ValueError("拒绝无字段数据")
    if frame.columns.duplicated().any():
        raise ValueError("存在重复字段")
    if keys:
        if any(k not in frame for k in keys):
            raise ValueError(f"缺少主键: {keys}")
        if frame[list(keys)].isna().any().any() or frame.duplicated(list(keys)).any():
            raise ValueError(f"主键空值或重复: {keys}")
    if time_col:
        ts = pd.to_datetime(frame[time_col].astype(str), errors="coerce", format="mixed")
        if ts.isna().any() or not ts.is_monotonic_increasing:
            raise ValueError(f"日期无效或乱序: {time_col}")
    groups = [("open", "high", "low", "close", "volume"),
              ("开盘", "最高", "最低", "收盘", "成交量")]
    for op, hi, lo, cl, vol in groups:
        if not all(c in frame for c in (op, hi, lo, cl, vol)):
            continue
        values = frame[[op, hi, lo, cl, vol]].apply(pd.to_numeric, errors="coerce")
        finite = np.isfinite(values.to_numpy(dtype=float))
        if vol == "volume" and time_col and missing_volume_dates:
            # 仅兼容旧文件同日期已有的空成交量；价格、无穷数和非数值仍严格检查。
            allowed = frame[time_col].astype(str).isin(missing_volume_dates) & frame[vol].isna()
            finite[allowed.to_numpy(), 4] = True
        if allow_missing_volume:
            # 停牌日成交量/成交额天然为空：只豁免原始空值，价格缺失与 "abc" 等非数值仍拦截。
            finite[:, 4] |= frame[vol].isna().to_numpy()
        if not finite.all():
            raise ValueError("OHLCV 含缺失值或非有限数值")
        if ((values[hi] < values[[op, lo, cl]].max(axis=1)) |
                (values[lo] > values[[op, hi, cl]].min(axis=1)) |
                (values[vol] < 0)).any():
            raise ValueError("OHLC 关系或成交量无效")


def _key_set(frame, keys):
    # 日期字符串在不同 dtype 往返后保持同一主键表示。
    return set(map(tuple, frame[list(keys)].astype(str).to_numpy()))


def write_frame(frame, path, *, encoding="utf-8-sig", float_format=None,
                keys=(), time_col=None, preserve_history=False, parquet=False,
                expected_hash=_UNSET, metadata=None, preserve_index=True, history_bucket=None,
                prepare_publish=None, preserve_missing_volume=False,
                allow_missing_volume=False):
    """回读校验后发布；失败保留旧文件，普通增量禁止删历史主键。"""
    with transaction(path) as p:
        old = None
        missing_volume_dates = ()
        if preserve_missing_volume:
            if not (preserve_history and keys == ("trade_time",) and
                    time_col == "trade_time" and not parquet):
                raise ValueError("历史空成交量兼容仅支持概念日线保留历史写入")
            if p.exists():
                old = pd.read_csv(p, encoding=encoding, dtype=str)
            for data in (frame, old):
                if data is not None and any(c not in data for c in
                        ("trade_time", "open", "high", "low", "close", "volume", "amount")):
                    raise ValueError("概念日线缺少必需字段")
            if old is not None:
                missing_volume_dates = tuple(old.loc[old["volume"].isna(), time_col].astype(str))
        validate_frame(frame, keys, time_col, missing_volume_dates=missing_volume_dates,
                       allow_missing_volume=allow_missing_volume)
        if expected_hash is not _UNSET and fingerprint(p) != expected_hash:
            raise RuntimeError(f"文件在读取后被另一写入方修改: {p}")
        if p.exists():
            if old is None:
                old = pd.read_parquet(p) if parquet else pd.read_csv(p, encoding=encoding, dtype=str)
            validate_frame(old, keys, time_col, missing_volume_dates=missing_volume_dates,
                           allow_missing_volume=allow_missing_volume)
            if preserve_history:
                removed = _key_set(old, keys) - _key_set(frame, keys) if keys else set()
                allowed = set()
                if removed and history_bucket is not None:
                    if history_bucket not in ("W-FRI", "M") or keys != (time_col,) or frame.empty:
                        raise ValueError("当期标签协调只支持单日期主键的周/月线")
                    ts = pd.to_datetime(frame[time_col])
                    last = ts.max()
                    bucket = last.to_period(history_bucket)
                    if (ts.dt.to_period(history_bucket) == bucket).sum() != 1:
                        raise ValueError("当期桶必须只保留一个结束标签")
                    allowed = {key for key in removed if pd.Timestamp(key[0]) <= last
                               and pd.Timestamp(key[0]).to_period(history_bucket) == bucket}
                if removed - allowed:
                    raise ValueError("拒绝删除历史主键")
                if len(frame) < len(old) - len(allowed):
                    raise ValueError(f"拒绝缩短历史: {len(old)} → {len(frame)}")
        tmp = p.with_name(f".{p.name}.{uuid4().hex}.tmp")
        try:
            if parquet:
                import pyarrow as pa
                import pyarrow.parquet as pq
                table = pa.Table.from_pandas(frame, preserve_index=preserve_index)
                if metadata:
                    merged = dict(table.schema.metadata or {})
                    merged[b"data_hub"] = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
                    table = table.replace_schema_metadata(merged)
                pq.write_table(table, tmp, compression="snappy")
            else:
                frame.to_csv(tmp, index=False, encoding=encoding, float_format=float_format)
            with tmp.open("rb+") as f:
                f.flush()
                os.fsync(f.fileno())
            readback = pd.read_parquet(tmp) if parquet else pd.read_csv(tmp, encoding=encoding, dtype=str)
            if list(readback.columns) != list(frame.columns) or len(readback) != len(frame):
                raise ValueError("写后回读字段或行数不一致")
            validate_frame(readback, keys, time_col, missing_volume_dates=missing_volume_dates,
                           allow_missing_volume=allow_missing_volume)
            if keys and _key_set(readback, keys) != _key_set(frame, keys):
                raise ValueError("写后回读主键不一致")
            if parquet and preserve_index and not readback.index.equals(frame.index):
                raise ValueError("写后回读索引不一致")
            if prepare_publish is not None:
                prepare_publish(p, fingerprint(tmp))
            os.replace(tmp, p)
        finally:
            if tmp.exists():
                tmp.unlink()


def write_json(value, path):
    with transaction(path) as p:
        tmp = p.with_name(f".{p.name}.{uuid4().hex}.tmp")
        try:
            with tmp.open("w", encoding="utf-8", newline="\n") as f:
                json.dump(value, f, ensure_ascii=False, indent=2, default=str)
                f.flush()
                os.fsync(f.fileno())
            json.loads(tmp.read_text(encoding="utf-8"))
            os.replace(tmp, p)
        finally:
            if tmp.exists():
                tmp.unlink()

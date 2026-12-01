# -*- coding: utf-8 -*-
"""
CSV 读写契约层。

统一处理：
  - 编码 utf-8-sig（与 update_daily_bulk / build_features 一致，Excel 友好）
  - 日期列容错探测（timestamps | trade_date | date）
  - 保留全部列（含 collect_daily_indicators 富化的 pre_close/pct_chg/vol_ratio_5 等）
  - 时间戳按周期格式化（日/周/月 = %Y-%m-%d，分钟 = %Y-%m-%d %H:%M:%S）

load_ohlcv() 统一执行：排序 → 去重（保留最后）→ 以 date 为索引 → 转 float。
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional

import pandas as pd

from .atomic import transaction, write_frame, validate_frame, fingerprint
from .metadata import read_metadata, write_metadata

from ..config import (
    CSV_ENCODING,
    DATE_COL_CANDIDATES,
    OHLCV_COLS,
    DAILY_KEEP_COLS,
    DAILY_TIMESTAMP_FMT,
    MINUTE_TIMESTAMP_FMT,
    MINUTE_PERIODS,
    MINUTE_CN_COLS,
    MINUTE_DATE_FMT,
    MINUTE_TIME_FMT,
    MINUTE_CN_TO_EN,
)


def detect_date_col(columns) -> Optional[str]:
    """按优先级探测日期列名，找不到返回 None"""
    for c in DATE_COL_CANDIDATES:
        if c in columns:
            return c
    return None


def _write_version(frame, target):
    """读取版本只约束原目标，复制到另一个路径不继承并发前置条件。"""
    source = frame.attrs.get("source_path")
    if source is not None and Path(source).resolve() == Path(target).resolve():
        return {"expected_hash": frame.attrs.get("source_hash")}
    return {}


def read_kline_csv(csv_path, parse_date: bool = True) -> pd.DataFrame:
    """读取 K 线 CSV，保留全部列。

    parse_date=True 时额外生成 datetime 列 `_date`（不改动原始日期列）。
    """
    version = fingerprint(csv_path)
    df = pd.read_csv(Path(csv_path), encoding=CSV_ENCODING)
    if fingerprint(csv_path) != version:
        raise RuntimeError(f"读取过程中数据已改变: {csv_path}")
    df.attrs["source_hash"] = version
    df.attrs["source_path"] = str(Path(csv_path).resolve())
    if parse_date:
        date_col = detect_date_col(df.columns)
        if date_col is not None:
            if date_col == "trade_date":
                df["_date"] = pd.to_datetime(df[date_col].astype(str), errors="coerce")
            else:
                df["_date"] = pd.to_datetime(df[date_col], errors="coerce")
    return df


def load_ohlcv(csv_path, keep: Optional[List[str]] = None) -> pd.DataFrame:
    """加载为 DatetimeIndex 的 OHLCV(+amount) 帧，供指标计算 / 下游消费。

    keep 默认 = OHLCV_COLS（open/high/low/close/volume，不含 amount，与特征输入一致）；
    传 DAILY_KEEP_COLS 可保留 amount（下游 AMOUNT_RATIO 等量额指标需要）。
    与日线指标计算口径一致。
    """
    keep = keep or OHLCV_COLS
    df = pd.read_csv(Path(csv_path), encoding=CSV_ENCODING)
    date_col = detect_date_col(df.columns)
    if date_col is None:
        raise ValueError(f"未识别的日期列: {df.columns.tolist()}")
    if date_col == "trade_date":
        df["date"] = pd.to_datetime(df[date_col].astype(str))
    else:
        df["date"] = pd.to_datetime(df[date_col])
    df = df.sort_values("date").drop_duplicates("date").set_index("date")
    cols = [c for c in keep if c in df.columns]
    return df[cols].astype(float)


def load_daily_with_amount(csv_path) -> pd.DataFrame:
    """加载日线为 DatetimeIndex 帧，保留 OHLCV + amount（下游量额指标口径）。

    等价于 load_ohlcv(csv_path, keep=DAILY_KEEP_COLS)，量额指标计算所需的列集合（amount 用于 AMOUNT_RATIO）。
    """
    return load_ohlcv(csv_path, keep=DAILY_KEEP_COLS)


def write_kline_csv(
    df: pd.DataFrame,
    csv_path,
    period: str = "daily",
    date_col: str = "timestamps",
    preserve_history: bool = True,
    reconcile_current: bool = False,
    *, metadata_record: Optional[dict] = None, preserve_missing_volume: bool = False,
    allow_missing_volume: bool = False,
) -> None:
    """写出 K 线 CSV：统一编码 utf-8-sig，日期列按周期格式化，保留全部列。

    - 自动创建父目录
    - 不写索引（index=False）
    - 若存在内部辅助列 `_date`，写出前剔除
    """
    csv_path = Path(csv_path)

    out = df.copy()
    if "_date" in out.columns:
        out = out.drop(columns=["_date"])

    fmt = MINUTE_TIMESTAMP_FMT if str(period) in MINUTE_PERIODS else DAILY_TIMESTAMP_FMT
    if date_col in out.columns:
        out[date_col] = pd.to_datetime(out[date_col], errors="coerce").dt.strftime(fmt)

    if date_col not in out:
        raise ValueError(f"缺少日期列: {date_col}")
    if reconcile_current and period not in ("weekly", "monthly"):
        raise ValueError("当期标签协调仅支持周/月线")
    if preserve_missing_volume and (period != "daily" or date_col != "trade_time"):
        raise ValueError("历史空成交量兼容仅支持概念日线")
    bucket = {"weekly": "W-FRI", "monthly": "M"}.get(period) if reconcile_current else None
    prepare = (lambda p, h: write_metadata(p, h, metadata_record)) if metadata_record is not None else None
    write_frame(out, csv_path, keys=(date_col,), time_col=date_col,
                preserve_history=preserve_history, history_bucket=bucket,
                prepare_publish=prepare, preserve_missing_volume=preserve_missing_volume,
                allow_missing_volume=allow_missing_volume,
                **_write_version(df, csv_path))


def timestamp_format_for(period: str) -> str:
    """返回该周期应使用的时间戳字符串格式"""
    return MINUTE_TIMESTAMP_FMT if str(period) in MINUTE_PERIODS else DAILY_TIMESTAMP_FMT


def write_raw_csv(df: pd.DataFrame, csv_path, encoding: str = CSV_ENCODING,
                  float_format: Optional[str] = None) -> None:
    """原样落盘（utf-8-sig，index=False，自动建父目录），不做日期格式化。

    用于非标准时间戳契约的输出：指数/概念列表、成分股、申万 K 线
    （trade_date 为 zfill(8) 字符串）、行业汇总、热门概念、实时合成日线
    （float_format='%.4f'）等（与原字段格式一致）。
    若存在内部辅助列 `_date`，写出前剔除。
    """
    csv_path = Path(csv_path)
    out = df.copy()
    if "_date" in out.columns:
        out = out.drop(columns=["_date"])
    write_frame(out, csv_path, encoding=encoding, float_format=float_format,
                **_write_version(df, csv_path))


# ============================================================
# 分钟线中文列读写（标准分钟字段契约）
# ============================================================
def write_minute_csv(df_std: pd.DataFrame, csv_path) -> None:
    """标准英文列 df（含 timestamps）-> 分钟中文列 CSV（日期/时间/开盘.../成交额）。

    列顺序与编码完全标准分钟字段格式：
      日期(%Y-%m-%d), 时间(%H:%M), 开盘, 最高, 最低, 收盘, 成交量, 成交额；utf-8-sig。
    成交额缺失时补 0.0（腾讯分钟无成交额）。
    """
    csv_path = Path(csv_path)
    validate_frame(df_std, ("timestamps",), "timestamps")
    ts = pd.to_datetime(df_std["timestamps"])
    out = pd.DataFrame({
        "日期": ts.dt.strftime(MINUTE_DATE_FMT),
        "时间": ts.dt.strftime(MINUTE_TIME_FMT),
        "开盘": df_std["open"].to_numpy(),
        "最高": df_std["high"].to_numpy(),
        "最低": df_std["low"].to_numpy(),
        "收盘": df_std["close"].to_numpy(),
        "成交量": df_std["volume"].to_numpy(),
        "成交额": df_std["amount"].fillna(0.0).to_numpy() if "amount" in df_std.columns else 0.0,
    })
    missing = df_std["amount"].isna() if "amount" in df_std else pd.Series(True, index=df_std.index)
    record = {"algorithm": "minute-cn-v1", "rows": len(out), "columns": MINUTE_CN_COLS,
              "history_source": "unknown", "last_write": df_std.attrs.get("last_write", {}),
              "start": str(ts.min()), "end": str(ts.max()),
              "quality": {"missing_fields": ["amount"] if missing.any() else [],
                          "missing_amount_at": ts[missing].dt.strftime(MINUTE_TIMESTAMP_FMT).tolist()}}
    write_frame(out[MINUTE_CN_COLS], csv_path, keys=("日期", "时间"),
                preserve_history=True, prepare_publish=lambda p, h: write_metadata(p, h, record),
                **_write_version(df_std, csv_path))


def _restore_minute_quality(frame, path, version):
    record = read_metadata(path, version)
    if "amount" not in frame:
        frame["amount"] = float("nan")
    quality = dict(record.get("quality", {}))
    if record["state"] == "complete":
        unknown = pd.to_datetime(quality.get("missing_amount_at", []))
        frame.loc[frame["timestamps"].isin(unknown), "amount"] = float("nan")
    else:
        # 历史占位零没有来源证据，不把有成交量却零成交额解释为真实量额。
        frame.loc[(frame["volume"] > 0) & (frame["amount"] == 0), "amount"] = float("nan")
    quality["missing_fields"] = ["amount"] if frame["amount"].isna().any() else []
    frame.attrs.update(quality=quality, metadata_state=record["state"],
                       source_hash=version, source_path=str(Path(path).resolve()))
    return frame


def read_minute_csv(csv_path) -> pd.DataFrame:
    """分钟中文列 CSV -> 标准英文列 df（timestamps/open/high/low/close/volume/amount）。

    供实时合成等模块消费；兼容已是英文列的情况。
    """
    version = fingerprint(csv_path)
    df = pd.read_csv(Path(csv_path), encoding=CSV_ENCODING)
    if fingerprint(csv_path) != version:
        raise RuntimeError(f"读取过程中数据已改变: {csv_path}")
    if "日期" in df.columns and "时间" in df.columns:
        ts = pd.to_datetime(df["日期"].astype(str) + " " + df["时间"].astype(str), errors="coerce")
        out = pd.DataFrame({"timestamps": ts})
        for cn, en in MINUTE_CN_TO_EN.items():
            if cn in df.columns:
                out[en] = pd.to_numeric(df[cn], errors="coerce")
        if "amount" not in out.columns:
            out["amount"] = float("nan")
        out.attrs["source_hash"] = version
        out.attrs["source_path"] = str(Path(csv_path).resolve())
        validate_frame(out, ("timestamps",), "timestamps")
        return _restore_minute_quality(out, csv_path, version)
    if "timestamps" not in df:
        raise ValueError("分钟文件缺少日期/时间或 timestamps")
    df["timestamps"] = pd.to_datetime(df["timestamps"], errors="raise")
    df.attrs["source_hash"] = version
    df.attrs["source_path"] = str(Path(csv_path).resolve())
    validate_frame(df, ("timestamps",), "timestamps")
    return _restore_minute_quality(df, csv_path, version)


def _minute_std_to_cn(df_std: pd.DataFrame) -> pd.DataFrame:
    """标准英文列 -> 分钟中文列 DataFrame（日期/时间拆分 + 列序）"""
    ts = pd.to_datetime(df_std["timestamps"])
    out = pd.DataFrame({
        "日期": ts.dt.strftime(MINUTE_DATE_FMT),
        "时间": ts.dt.strftime(MINUTE_TIME_FMT),
        "开盘": df_std["open"].to_numpy(),
        "最高": df_std["high"].to_numpy(),
        "最低": df_std["low"].to_numpy(),
        "收盘": df_std["close"].to_numpy(),
        "成交量": df_std["volume"].to_numpy(),
        "成交额": df_std["amount"].to_numpy() if "amount" in df_std.columns else 0.0,
    })
    return out[MINUTE_CN_COLS]


def append_minute_csv(df_std: pd.DataFrame, csv_path) -> None:
    """追加标准英文列 df 到分钟中文列 CSV 末尾（分钟数据增量追加）。

    文件不存在时退化为全量写（带表头、utf-8-sig）；已存在则无表头追加，
    追加用纯 utf-8（表头 BOM 已在文件首），避免旧 mode='a'+utf-8-sig 在文件中插入多余 BOM。
    """
    with transaction(csv_path) as p:
        existing = read_minute_csv(p) if p.exists() else None
        frames = [existing, df_std] if existing is not None else [df_std]
        merged = pd.concat(frames, ignore_index=True).drop_duplicates("timestamps", keep="last")
        merged = merged.sort_values("timestamps").reset_index(drop=True)
        write_minute_csv(merged, p)

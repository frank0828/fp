# -*- coding: utf-8 -*-
"""
采集层公共基础：结果对象 + 增量合并/去重 + 名称解析。

各 collector（stock_kline / minute_kline / index_data / ...）复用此处的：
  - CollectResult   统一采集结果（新增/覆盖计数、来源、降级标记）
  - read_existing   读现有 CSV（timestamps 解析为 datetime，保留全部列）
  - last_date       取现有数据最后日期（增量起点）
  - merge_kline     新旧合并（按 timestamps 去重 keep=last，升序）
  - resolve_name    股票名称解析（目录名 → akshare → 代码兜底）

设计：本模块不直接联网（除 resolve_name 可选走 akshare），只负责数据整型与落盘前的合并，
联网取数交给 sources 层，落盘交给 storage 层，保持单向依赖。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import inspect
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd

from ..storage import paths, csv_io

DATE_COL = "timestamps"


@dataclass
class CollectResult:
    """一次采集的结构化结果（供 CLI/pipeline 汇总与测试断言）。"""
    code: str = ""
    name: str = ""
    period: str = ""
    ok: bool = False
    rows_before: int = 0
    rows_after: int = 0
    added: int = 0
    updated: int = 0
    source: Optional[str] = None          # 实际成功的数据源
    downgraded: bool = False              # 是否非首选源
    message: str = ""
    csv_path: Optional[str] = None
    attempts: List[Tuple[str, str]] = field(default_factory=list)
    status: str = ""
    error_type: str = ""
    quality: dict = field(default_factory=dict)
    batch_id: str = ""

    def __bool__(self):
        return self.ok and self.status not in ("partial", "failed", "blocked")

    @property
    def net_new(self) -> int:
        return self.rows_after - self.rows_before


@dataclass
class TaskResult:
    """统一状态；布尔值只表示所有必需目标完成，不表示容器非空。"""
    status: str = "failed"
    total: int = 0
    success: int = 0
    failed: int = 0
    missing: int = 0
    skipped: int = 0
    details: list = field(default_factory=list)
    message: str = ""
    batch_id: str = ""

    def __bool__(self):
        return self.status in ("success", "no_new_data", "skipped") and not (self.failed or self.missing)

    @property
    def ok(self):
        return bool(self)

    @property
    def exit_code(self):
        return 0 if self else 1


class ResultMap(dict):
    """保留旧 {任务名: bool} Interface，同时携带不丢计数的完整结果。"""

    def __init__(self):
        super().__init__()
        self.task_results = {}

    def record(self, name, value):
        result = as_result(value)
        self.task_results[name] = result
        self[name] = bool(result)

    def update(self, other):
        values = other.task_results if isinstance(other, ResultMap) else other
        for name, value in values.items():
            self.record(name, value)


def as_result(value) -> TaskResult:
    """旧返回值 Adapter；未知形状一律失败，不猜测空返回就是停牌。"""
    if isinstance(value, ResultMap):
        return as_result(list(value.task_results.values()))
    if isinstance(value, TaskResult):
        return value
    if isinstance(value, CollectResult):
        return TaskResult(value.status or ("success" if value.ok else "failed"),
                          total=1, success=int(bool(value)), failed=int(not bool(value)),
                          details=[value.__dict__], message=value.message)
    if isinstance(value, bool):
        return TaskResult("success" if value else "failed", total=1,
                          success=int(value), failed=int(not value))
    if isinstance(value, pd.DataFrame):
        return as_result(not value.empty)
    if isinstance(value, (list, tuple)):
        if not value:
            return TaskResult("blocked", message="没有目标或结果")
        children = [as_result(v) for v in value]
        good = sum(bool(v) for v in children)
        any_success = any(v.success or v.skipped for v in children)
        state = "success" if good == len(children) else "partial" if any_success else "failed"
        if all(v.status == "blocked" for v in children):
            state = "blocked"
        elif all(v.status in ("no_new_data", "skipped") for v in children):
            state = "no_new_data"
        return TaskResult(state,
                          total=sum(v.total for v in children),
                          success=sum(v.success for v in children),
                          failed=sum(v.failed for v in children),
                          missing=sum(v.missing for v in children),
                          skipped=sum(v.skipped for v in children), details=children)
    if isinstance(value, dict):
        if isinstance(value.get("counts"), dict):
            result = as_result({**value["counts"], "status": value.get("status")})
            result.details = [value]
            return result
        status = value.get("status")
        if isinstance(value.get("ok"), bool) and status is None:
            r = as_result(value["ok"])
            r.details = [value]
            if value["ok"] and value.get("skip"):
                r.status, r.success, r.skipped = "no_new_data", 0, 1
            return r
        count_keys = ("failed", "fail", "fb_fail", "fb_nodata", "missing", "missed", "unresolved",
                      "no_data", "updated", "update", "success", "ok", "skip", "skipped", "fb_ok", "fallback")
        if status is not None or any(k in value for k in count_keys):
            def count(*aliases):
                for key in aliases:
                    if key in value:
                        return int(value[key] or 0)
                return 0
            failed = count("failed", "fail") + count("fb_fail")
            missing = count("missing", "missed") + count("fb_nodata") + count("no_data") + count("unresolved")
            good = count("success", "ok") + count("updated", "update") + count("fb_ok") + count("fallback")
            skipped = count("skipped", "skip")
            total = count("total") if "total" in value else good + failed + missing + skipped
            state = status or ("partial" if (failed or missing) and good else "failed" if failed or missing
                               else "success" if good else "no_new_data" if skipped else "blocked")
            if state in ("success", "no_new_data", "skipped") and (failed or missing):
                state = "partial" if good else "failed"
            if state not in ("success", "no_new_data", "partial", "failed", "blocked", "skipped"):
                state, failed = "failed", max(failed, 1)
            return TaskResult(state, total=total, success=good, failed=failed, missing=missing,
                              skipped=skipped, details=[value], message=value.get("message", ""),
                              batch_id=value.get("batch_id", ""))
        if value and all(isinstance(v, (bool, TaskResult, CollectResult)) for v in value.values()):
            return as_result(list(value.values()))
    return TaskResult("failed", failed=1, message="未识别的结果契约")


def collect_safely(collector, *args, **kwargs) -> CollectResult:
    """逐标的异常边界；中断不吞掉，普通失败转为可向上汇总的结果。"""
    bound = inspect.signature(collector).bind(*args, **kwargs)
    bound.apply_defaults()
    try:
        return collector(*args, **kwargs)
    except Exception as exc:
        return CollectResult(code=str(bound.arguments.get("code", bound.arguments.get("ts_code", ""))),
                             name=bound.arguments.get("name") or "",
                             period=str(bound.arguments.get("period", "")),
                             status="failed", error_type=type(exc).__name__,
                             message=f"单标的采集失败: {type(exc).__name__}")


def read_existing(csv_path) -> Optional[pd.DataFrame]:
    """读现有 K 线 CSV（保留全部列，timestamps 转 datetime）。文件不存在返回 None。"""
    csv_path = Path(csv_path)
    if not csv_path.exists():
        return None
    df = csv_io.read_kline_csv(csv_path, parse_date=False)
    if df.empty or DATE_COL not in df.columns:
        raise ValueError(f"已有行情文件为空或缺少日期列: {csv_path}")
    df[DATE_COL] = pd.to_datetime(df[DATE_COL], errors="raise")
    # 停牌日成交量天然为空，读侧放行；价格缺失与非有限数值仍严格拦截。
    csv_io.validate_frame(df, (DATE_COL,), DATE_COL, allow_missing_volume=True)
    return df


def last_date(df: Optional[pd.DataFrame]) -> Optional[pd.Timestamp]:
    """现有数据的最后日期（timestamps 最大值），无数据返回 None。"""
    if df is None or df.empty or DATE_COL not in df.columns:
        return None
    s = pd.to_datetime(df[DATE_COL], errors="coerce").dropna()
    return s.max() if not s.empty else None


def merge_kline(
    existing: Optional[pd.DataFrame],
    new: pd.DataFrame,
    date_col: str = DATE_COL,
) -> Tuple[pd.DataFrame, int, int]:
    """合并新旧 K 线：按 date_col 去重（keep=last，新覆盖旧），升序排列。

    返回 (merged_df, added, updated)：
      added   = 新数据中此前不存在的日期数
      updated = 新数据中覆盖了已有日期的数量
    保留 existing 的额外列（如日线富化列）：新行缺失列自动为 NaN，
    与旧 update_daily_bulk 的"追加新行富化列留空、后续由 enhancer 补齐"行为一致。
    """
    if new is None or new.empty:
        return (existing if existing is not None else pd.DataFrame()), 0, 0

    new = new.copy()
    new[date_col] = pd.to_datetime(new[date_col], errors="coerce")

    if existing is None or existing.empty:
        merged = new.sort_values(date_col).drop_duplicates(date_col, keep="last").reset_index(drop=True)
        return merged, len(merged), 0

    ex = existing.copy()
    ex[date_col] = pd.to_datetime(ex[date_col], errors="coerce")
    csv_io.validate_frame(ex, (date_col,), date_col, allow_missing_volume=True)
    new = new.sort_values(date_col).drop_duplicates(date_col, keep="last").reset_index(drop=True)
    csv_io.validate_frame(new, (date_col,), date_col)
    old_index = ex.set_index(date_col)
    incoming = new.set_index(date_col)
    common = incoming.index.intersection(old_index.index)
    added = len(incoming.index.difference(old_index.index))
    changed = pd.Series(False, index=common)
    for col in incoming.columns:
        if col not in old_index:
            changed |= incoming.loc[common, col].notna()
        else:
            a, b = incoming.loc[common, col], old_index.loc[common, col]
            changed |= ~(a.eq(b) | (a.isna() & b.isna()))
    updated = int(changed.sum())
    if not added and not updated:
        return existing.copy(), 0, 0
    keep_dates = incoming.index.difference(common).union(changed[changed].index)
    incoming = incoming.loc[keep_dates].copy()
    # 没有提供的字段不属于本次源的覆盖范围，保留旧值。
    for col in old_index.columns.difference(incoming.columns, sort=False):
        incoming[col] = old_index[col].reindex(incoming.index)
    merged = pd.concat([old_index.loc[~old_index.index.isin(keep_dates)], incoming])
    merged = merged.sort_index().reset_index()
    merged.attrs = existing.attrs.copy()
    from ..features.weekly import WEEKLY_INDICATOR_COLS, MONTHLY_INDICATOR_COLS
    from ..features.enhancer import ENHANCE_COLS
    owned = set(WEEKLY_INDICATOR_COLS + MONTHLY_INDICATOR_COLS + ENHANCE_COLS)
    stale_cols = [c for c in merged.columns if c in owned]
    if stale_cols:
        since = keep_dates.min()
        for col in stale_cols:
            if pd.api.types.is_bool_dtype(merged[col]):
                merged[col] = merged[col].astype("boolean")
            elif pd.api.types.is_integer_dtype(merged[col]):
                merged[col] = merged[col].astype("Int64")
            merged.loc[merged[date_col] >= since, col] = pd.NA
        merged.attrs.update(derived_state="stale", stale_since=str(since), stale_columns=stale_cols)
    return merged, added, updated


def resolve_name(code, root: Path = paths.STOCK_DATA_ROOT, use_source: bool = True) -> str:
    """解析股票名称：优先现有目录名 → akshare 实时名称 → 代码兜底。

    目录名优先保证与磁盘既有 {code}_{name} 结构一致（不改动既有目录）。
    use_source=False 时不联网（离线/测试用）。
    """
    code6 = paths.normalize_code(code)
    folder = paths.find_folder_by_code(code6, root)
    if folder is not None:
        parsed = paths.split_folder_name(folder.name)
        if parsed:
            return parsed[1]
    if use_source:
        try:
            from ..sources import akshare_src
            nm = akshare_src.stock_name(code6)
            if nm:
                return nm
        except Exception:
            pass
    return code6

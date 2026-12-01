# -*- coding: utf-8 -*-
"""
数据源层公共基础：标准契约 + 代码格式转换 + 清洗 + 优先级降级链 + 可用性汇总。

设计原则：
  - 标准契约：所有源 fetch_kline 返回统一列 KLINE_STD_COLS
    （timestamps/open/high/low/close/volume/amount；volume=股，amount=元，不复权 bfq.md）
  - 不静默降级（downgrade.md）：主源失败切备源时显式打印 + FetchResult.attempts 记录完整轨迹
  - 懒加载：各源模块按需 importlib 导入，未安装的第三方库不影响 base 本身与其他源

约定：各 {name}_src 模块暴露
    is_available() -> bool
    supports(period) -> bool
    fetch_kline(code, period, start_date, end_date, adjust) -> Optional[DataFrame]（列名已 rename 成标准英文，无需自行清洗）
    availability_note() -> str（可选，doctor 展示用）
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ..securities import normalize_code, resolve, market_prefix

from ..config import (
    KLINE_SOURCE_PRIORITY,
    DEFAULT_ADJUST,
    MINUTE_PERIODS,
    SOURCE_REGISTRY,
)

# ============================================================
# 标准 K 线列契约
# ============================================================
KLINE_STD_COLS = ["timestamps", "open", "high", "low", "close", "volume", "amount"]
_NUMERIC_COLS = ["open", "high", "low", "close", "volume", "amount"]

# 周期分组（各源 supports 判定用）
DAILY_PERIODS = ("daily", "weekly", "monthly")
ALL_PERIODS = DAILY_PERIODS + tuple(MINUTE_PERIODS)


# ============================================================
# 代码格式转换（各源共用，遵 codename.md：一律 6 位补全）
# ============================================================
def norm_code(code) -> str:
    """归一化为 6 位纯数字代码：'1' -> '000001'，'000001.SZ' -> '000001'"""
    return normalize_code(code)


def to_ts_code(code) -> str:
    """tushare：000001 -> 000001.SZ（6→SH，0/3→SZ，8/4→BJ，其余→SZ）"""
    return resolve(code).ts_code


def to_bs_code(code) -> str:
    """baostock：000001 -> sz.000001（6→sh，0/3→sz，8/4→bj，其余→sz）"""
    security = resolve(code)
    return f"{security.market.lower()}.{security.code}"


def to_yf_code(code) -> str:
    """yfinance：000001 -> 000001.SZ（6→SS，其余→SZ）"""
    security = resolve(code)
    if security.market == "BJ":
        raise ValueError("yfinance 北交所标识未验证，不映射到深圳")
    suffix = "SS" if security.market == "SH" else "SZ"
    return f"{security.code}.{suffix}"


def tencent_prefix(code) -> str:
    """腾讯财经 symbol 前缀：sh/sz/bj（股票市场前缀）"""
    return market_prefix(code)


def mootdx_market(code) -> int:
    """mootdx 市场号：沪 1，深 0（Mootdx 市场编号：6/9→沪）"""
    return {"SH": 1, "SZ": 0, "BJ": 2}[resolve(code).market]


def fmt_date(date_str: Optional[str], sep: bool = False) -> Optional[str]:
    """日期格式转换。
    sep=False: 'YYYY-MM-DD' -> 'YYYYMMDD'（tushare）
    sep=True : 'YYYYMMDD'   -> 'YYYY-MM-DD'（akshare/adata/baostock/yfinance）
    None 原样返回。
    """
    if not date_str:
        return None
    s = str(date_str).strip()
    if sep:
        if len(s) == 8 and s.isdigit():
            return f"{s[:4]}-{s[4:6]}-{s[6:]}"
        return s
    return s.replace("-", "")


# ============================================================
# 标准化清洗（实现 prepare_all_periods_data.get_multiperiod_data 后处理）
# ============================================================
def normalize_kline(df: Optional[pd.DataFrame], date_col: str = "timestamps",
                    drop_zero_volume: bool = True) -> Optional[pd.DataFrame]:
    """把任意源 rename 后的原始返回清洗为标准 KLINE_STD_COLS。

    步骤（采用统一多周期取数流程）：
      - 统一日期列名 -> timestamps，转 datetime
      - 数值列转 numeric
      - 缺 amount 补 0.0（yfinance / 腾讯分钟无成交额）
      - 去 OHLC 缺失行；drop_zero_volume=True 时再去 volume<=0
        （日线去非交易日；分钟线保留全部 bar，故 drop_zero_volume=False）
      - 按时间升序、重置索引
    返回 None 表示无有效数据。
    """
    if df is None or len(df) == 0:
        return None
    df = df.copy()
    if date_col != "timestamps" and date_col in df.columns:
        df = df.rename(columns={date_col: "timestamps"})
    if "timestamps" not in df.columns:
        return None

    df["timestamps"] = pd.to_datetime(df["timestamps"], errors="coerce")
    for c in _NUMERIC_COLS:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if "amount" not in df.columns:
        df["amount"] = float("nan")

    df = df.dropna(subset=["open", "high", "low", "close"])
    if drop_zero_volume and "volume" in df.columns:
        df = df[df["volume"] > 0]
    df = df.sort_values("timestamps").reset_index(drop=True)
    df = df[KLINE_STD_COLS]
    df.attrs["quality"] = dict(df.attrs.get("quality", {}),
                               missing_fields=[c for c in _NUMERIC_COLS if df[c].isna().any()])
    return df if not df.empty else None


# ============================================================
# 降级链结果 + 调度
# ============================================================
@dataclass
class FetchResult:
    """一次降级链取数的完整结果与轨迹。"""
    df: Optional[pd.DataFrame] = None
    source: Optional[str] = None                              # 实际成功的源
    attempts: List[Tuple[str, str]] = field(default_factory=list)  # [(源, 状态)]
    ok: bool = False
    downgraded: bool = False                                  # 是否非首选源成功

    quality: dict = field(default_factory=dict)

    def trail(self) -> str:
        return " -> ".join(f"{s}[{st}]" for s, st in self.attempts)


def _load_src(name: str):
    """懒加载源模块 data_hub.sources.{name}_src（避免未安装库在 import 期崩溃）"""
    return importlib.import_module(f".{name}_src", package=__package__)


def fetch_kline(
    code,
    period: str = "daily",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = DEFAULT_ADJUST,
    priority: Optional[List[str]] = None,
    verbose: bool = True,
) -> FetchResult:
    """按优先级降级链获取个股 K 线（不静默降级）。

    参数:
        code       股票代码（自动 6 位补全）
        period     daily/weekly/monthly/1/5/15/30/60
        start_date 起始日（YYYYMMDD 或 YYYY-MM-DD，各源自适配）
        end_date   结束日
        adjust     复权（默认 ''=不复权，遵 bfq.md）
        priority   源优先级列表，默认 config.KLINE_SOURCE_PRIORITY
        verbose    是否打印降级/失败日志
    返回:
        FetchResult：ok=True 时 df 已标准化；attempts 记录每源结果；downgraded 标记是否降级。
    """
    if adjust:
        raise ValueError("原始股票行情仅允许不复权；复权只在派生层执行")
    priority = list(priority or KLINE_SOURCE_PRIORITY)
    code = resolve(code).code
    res = FetchResult()

    for i, name in enumerate(priority):
        try:
            mod = _load_src(name)
        except Exception:
            res.attempts.append((name, "import-error"))
            continue
        if not mod.is_available():
            res.attempts.append((name, "unavailable"))
            continue
        if not mod.supports(period):
            res.attempts.append((name, f"no-support:{period}"))
            continue
        try:
            raw = mod.fetch_kline(code, period, start_date, end_date, adjust)
        except Exception as e:
            res.attempts.append((name, f"error:{type(e).__name__}"))
            if verbose:
                print(f"  \u26a0\ufe0f [{name}] {code} {period} 获取失败，降级下一源：{type(e).__name__}")
            continue

        trail = raw.attrs.get("attempts", []) if isinstance(raw, pd.DataFrame) else []
        if raw is not None and len(raw) > 0:
            try:
                std = normalize_kline(raw, drop_zero_volume=(period not in MINUTE_PERIODS))
                if std is not None and period in MINUTE_PERIODS:
                    from ..periods import validate_minute
                    validate_minute(std, period)
            except Exception as exc:
                res.attempts.extend(trail)
                res.attempts.append((name, f"invalid:{type(exc).__name__}"))
                continue
            res.attempts.extend(trail or [(name, "ok")])
            if std is not None and not std.empty:
                res.df = std
                res.source = raw.attrs.get("source", name)
                res.quality = std.attrs.get("quality", {})
                res.ok = True
                res.downgraded = i > 0 or res.source != name
                if verbose and res.downgraded:
                    print(f"  \u2139\ufe0f [{code} {period}] 由 [{name}] 提供（降级链：{res.trail()}）")
                return res
            # 源返回非空但清洗后为空（全被过滤）
            res.attempts[-1] = (name, "empty-after-clean")
        else:
            res.attempts.extend(trail or [(name, "empty")])

    if verbose:
        print(f"  \u274c [{code} {period}] 所有源均失败：{res.trail()}")
    return res


def check_availability(names: Optional[List[str]] = None) -> Dict[str, dict]:
    """汇总各源可用性（供 cli doctor）。返回 {name: {available, tier, needs_token, note}}"""
    names = names or list(SOURCE_REGISTRY.keys())
    out: Dict[str, dict] = {}
    for name in names:
        meta = SOURCE_REGISTRY.get(name, {})
        info = {
            "tier": meta.get("tier"),
            "needs_token": meta.get("needs_token", False),
            "desc": meta.get("desc", ""),
            "available": False,
            "note": "",
        }
        try:
            mod = _load_src(name)
            info["available"] = bool(mod.is_available())
            note_fn = getattr(mod, "availability_note", None)
            if callable(note_fn):
                info["note"] = note_fn()
        except Exception as e:
            info["note"] = f"import-error: {str(e)[:60]}"
        out[name] = info
    return out

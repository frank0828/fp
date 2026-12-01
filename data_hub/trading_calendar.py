"""交易日历 Interface：只接受完整的真实日历；离线缺失阻断，不猜工作日。"""
from __future__ import annotations

from pathlib import Path
import os

import pandas as pd

from .config import DATA_DIR
from .storage.atomic import transaction, write_frame, write_json


class CalendarUnavailable(RuntimeError):
    """缺少覆盖请求区间的可信日历。"""


def calendar_path(data_root, exchange, year):
    if exchange not in ("SSE", "SZSE", "BSE"):
        raise ValueError("不支持的交易所日历")
    return Path(data_root) / "_meta" / "trading_calendar" / exchange / f"{year:04d}.csv"


def validate_calendar(frame, exchange, year):
    """含休市日在内逐日覆盖全年，才能区分休市与接口漏行。"""
    required = ("exchange", "cal_date", "is_open")
    if frame is None or any(c not in frame for c in required):
        raise CalendarUnavailable("日历缺失必需字段")
    result = frame.copy()
    result["cal_date"] = result["cal_date"].astype(str)
    result["is_open"] = result["is_open"].astype(str)
    expected = pd.date_range(f"{year}-01-01", f"{year}-12-31").strftime("%Y%m%d")
    if (result["cal_date"].duplicated().any()
            or set(result["cal_date"]) != set(expected)
            or not result["is_open"].isin(("0", "1")).all()
            or not result["exchange"].eq(exchange).all()):
        raise CalendarUnavailable("日历日期覆盖、主键、开市标记或交易所无效")
    return result.sort_values("cal_date").reset_index(drop=True)


def open_dates(start_date, end_date, *, exchange="SSE", data_root=DATA_DIR, allow_fetch=True):
    """返回闭区间真实开市日；无缓存可沿用 Tushare 获取，缓存损坏不自动覆盖。"""
    start, end = pd.Timestamp(start_date), pd.Timestamp(end_date)
    if pd.isna(start) or pd.isna(end) or start > end:
        raise ValueError("交易日历日期区间无效")
    dates = []
    for year in range(start.year, end.year + 1):
        path = calendar_path(data_root, exchange, year)
        if not path.exists():
            if not allow_fetch or os.environ.get("DATA_HUB_DRY_RUN") == "1":
                raise CalendarUnavailable(f"缺少交易日历缓存: {exchange} {year}")
            try:
                from .sources.tushare_src import fetch_trade_calendar
                with transaction(path):
                    if not path.exists():
                        raw = fetch_trade_calendar(exchange, f"{year}0101", f"{year}1231")
                        frame = validate_calendar(raw, exchange, year)
                        write_frame(frame, path, keys=("cal_date",), time_col="cal_date",
                                    expected_hash=None,
                                    prepare_publish=lambda p, h: write_json(
                                        {"source": "tushare.trade_cal", "sha256": h,
                                         "exchange": exchange, "year": year,
                                         "fetched_at": pd.Timestamp.now(tz="UTC").isoformat()},
                                        p.with_name(f"{p.stem}.{h}.json")))
            except CalendarUnavailable:
                raise
            except Exception as exc:
                raise CalendarUnavailable(f"日历获取或缓存失败: {type(exc).__name__}") from None
        try:
            frame = validate_calendar(pd.read_csv(path, dtype=str), exchange, year)
        except CalendarUnavailable:
            raise
        except Exception as exc:
            raise CalendarUnavailable(f"日历缓存读取失败: {type(exc).__name__}") from None
        dates.extend(frame.loc[frame["is_open"].eq("1"), "cal_date"].tolist())
    lo, hi = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    return [d for d in dates if lo <= d <= hi]


def incremental_daily_dates(last_date, end_date, *, data_root=DATA_DIR, pending_dates=()):
    """只取末日之后的已结束交易日，以及调用方确认本地仍缺失的待补日期。"""
    end = pd.Timestamp(end_date).normalize()
    now = pd.Timestamp.now(tz="Asia/Shanghai")
    completed = now.tz_localize(None).normalize()
    if now.hour < 15:
        completed -= pd.Timedelta(days=1)
    end = min(end, completed)
    start = (end - pd.Timedelta(days=365) if last_date is None
             else pd.Timestamp(last_date).normalize() + pd.Timedelta(days=1))
    dates = open_dates(start, end, data_root=data_root) if start <= end else []
    pending = [d for d in pending_dates if d <= end.strftime("%Y%m%d")]
    return sorted(set(dates) | set(pending))

# -*- coding: utf-8 -*-
"""
tushare 数据源（主源，需 token）。

能力（P3）：日/周/月线 K 线（不复权用 pro.daily/weekly/monthly；复权用 pro_bar）。
单位契约（实证 2026-10-09）：pro.daily vol=手/amount=千元 → ×100/×1000 转股/元；
  pro.weekly/monthly vol=股/amount=元 → 不换算（★daily 与 weekly/monthly 单位不同，勿一概 ×100）。
token 来源：sources.env.get_tushare_token()（.env 优先）。

说明：批量按日更新（pro.daily(trade_date=)）更高效，由 P4 collector 直接调用 pro_api()；
本模块 fetch_kline 面向单只股票区间取数（降级链用）。指数/行业/概念在 P4 补充。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

import pandas as pd

from .base import DAILY_PERIODS, norm_code, to_ts_code, fmt_date
from .env import get_tushare_token
from ..config import DAILY_BASIC_FIELDS, DIVIDEND_FIELDS

NAME = "tushare"
TIER = "primary"
NEEDS_TOKEN = True

_pro = None
_ts = None

# 复权参数映射（''=不复权 -> None）
_ADJ_MAP = {"qfq": "qfq", "hfq": "hfq", "": None}
# pro_bar 频率映射
_FREQ_MAP = {"daily": "D", "weekly": "W", "monthly": "M"}


def _init():
    """初始化 tushare pro_api（懒加载 + token 校验）"""
    global _pro, _ts
    if _pro is not None:
        return _pro
    import tushare as ts
    token = get_tushare_token()
    if not token:
        raise RuntimeError("TUSHARE_TOKEN 未配置（检查程序包根目录 .env）")
    ts.set_token(token)
    _ts = ts
    _pro = ts.pro_api()
    return _pro


def is_available() -> bool:
    try:
        _init()
        return True
    except Exception:
        return False


def availability_note() -> str:
    if not get_tushare_token():
        return "TUSHARE_TOKEN 未配置（程序包根目录 .env）"
    return "" if is_available() else "tushare 未安装（pip install tushare）"


def pro_api():
    """暴露 pro_api 供 collector 批量按日取数（update_daily 等价路径）"""
    return _init()


def fetch_trade_calendar(exchange: str, start_date: str, end_date: str):
    """沿用 trade_cal，保留休市行以便验证覆盖，不用工作日推断。"""
    return pro_api().trade_cal(exchange=exchange, start_date=start_date, end_date=end_date)


def supports(period: str) -> bool:
    return period in DAILY_PERIODS


def fetch_kline(
    code,
    period: str = "daily",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = "",
) -> Optional[pd.DataFrame]:
    """获取日/周/月线（返回 rename + 单位换算后的原始 df，未清洗）"""
    if period not in DAILY_PERIODS:
        return None
    _init()
    ts_code = to_ts_code(code)
    start = fmt_date(start_date, sep=False) or "19900101"
    end = fmt_date(end_date, sep=False) or datetime.now().strftime("%Y%m%d")
    adj = _ADJ_MAP.get(adjust or "", None)

    if adj is None:
        # 不复权：pro.daily/weekly/monthly（天然不复权，无 adj 参数）
        api = getattr(_pro, period)  # daily / weekly / monthly
        df = api(ts_code=ts_code, start_date=start, end_date=end)
    else:
        # 复权：pro_bar
        df = _ts.pro_bar(ts_code=ts_code, adj=adj, freq=_FREQ_MAP[period],
                         start_date=start, end_date=end)

    if df is None or df.empty:
        return None
    df = df.rename(columns={"trade_date": "timestamps", "vol": "volume"})
    df["timestamps"] = pd.to_datetime(df["timestamps"], format="%Y%m%d")
    # 单位换算（实证 2026-10-09 000521 四接口逐位对拍磁盘真值确立，见研发日记）：
    #   pro.daily  : vol=手 / amount=千元 -> ×100 / ×1000（得 股 / 元）
    #   pro.weekly : vol=股 / amount=元   -> 不换算
    #   pro.monthly: vol=股 / amount=元   -> 不换算（★实证 pro.monthly(2026-09) vol=185144955
    #                与 stk_weekly_monthly month vol=1851449.55 手 ×100 逐位吻合，本就是股；
    #                旧「×100 实现脏口径」是照历史脏行倒推的错误认知，已废除。磁盘 ≤2026-02
    #                月线 volume 偏大 100× 系旧 download_monthly 换算错误遗留，按决策不重下修复）
    if period == "daily":
        if "volume" in df.columns:
            df["volume"] = pd.to_numeric(df["volume"], errors="coerce") * 100
        if "amount" in df.columns:
            df["amount"] = pd.to_numeric(df["amount"], errors="coerce") * 1000
    else:
        # weekly / monthly：pro 接口本就是 股 / 元，不换算
        if "volume" in df.columns:
            df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
        if "amount" in df.columns:
            df["amount"] = pd.to_numeric(df["amount"], errors="coerce")
    return df


# 日线原生全字段列（base 7 + tushare 原生 pre_close/change/pct_chg）
DAILY_FULL_COLS = [
    "timestamps", "open", "high", "low", "close", "volume", "amount",
    "pre_close", "change", "pct_chg",
]


def fetch_daily_full(
    code,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = "",
) -> Optional[pd.DataFrame]:
    """日线全字段取数（保留 tushare 原生 pre_close/change/pct_chg）。

    降级链的 fetch_kline 经 normalize_kline 只留 7 标准列，会丢失 pre_close；
    而除权日 pre_close ≠ close.shift(1)，是 is_ex_dividend 判定关键，故日线
    优先走本函数取原生字段（collector 降级链仅作兑底）。
    单位：pro.daily vol=手/amount=千元 -> ×100/×1000（与日线磁盘真值一致）。
    """
    _init()
    ts_code = to_ts_code(code)
    start = fmt_date(start_date, sep=False) or "19900101"
    end = fmt_date(end_date, sep=False) or datetime.now().strftime("%Y%m%d")
    adj = _ADJ_MAP.get(adjust or "", None)
    if adj is None:
        df = _pro.daily(ts_code=ts_code, start_date=start, end_date=end)
    else:
        df = _ts.pro_bar(ts_code=ts_code, adj=adj, freq="D", start_date=start, end_date=end)
    if df is None or df.empty:
        return None
    df = df.rename(columns={"trade_date": "timestamps", "vol": "volume"})
    df["timestamps"] = pd.to_datetime(df["timestamps"], format="%Y%m%d")
    for c in ("volume",):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce") * 100
    for c in ("amount",):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce") * 1000
    keep = [c for c in DAILY_FULL_COLS if c in df.columns]
    df = df[keep]
    df = df.dropna(subset=["open", "high", "low", "close"])
    if "volume" in df.columns:
        df = df[df["volume"] > 0]
    df = df.sort_values("timestamps").reset_index(drop=True)
    return df if not df.empty else None


# ============================================================
# 批量按交易日取数（bulk-by-date）：一次请求取回全市场，供 collector 分发
#
# 实证（Phase 0，2026-10 真实 tushare，样本 000001.SZ / 883300.TI / 801010.SI）：
#   - weekly/monthly(trade_date=D)：仅当 D=该周期最后一个交易日才返回 bar，其余交易日返回空；
#     返回值与逐股区间查询一致（日线 ×100/×1000，周线/月线不换算，同 fetch_kline 口径）。
#   - ths_daily(trade_date=D)：返回当日全部概念（实测 1878 个），值一致，有批量权限。
#   - sw_daily(trade_date=D)：返回当日全部申万行业（实测 439 个），值一致，有批量权限。
#   - index_weekly/monthly(trade_date=)：受单次 1000 行上限截断（7 个目标指数只回 5 个）
#     → 指数不走 bulk，改逐代码并发（见 collectors/index_data.py）。
#
# 口径红线：本处换算必须与 fetch_kline / fetch_index_kline 完全一致（bit 级）。
# 异常直接抛出，由 collector 决定回退（不静默降级）。
# ============================================================
def _bulk_period_convert(df: pd.DataFrame, period: str) -> pd.DataFrame:
    """rename(trade_date->timestamps, vol->volume) + 单位换算，口径与 fetch_kline 完全一致。

    daily volume ×100、amount ×1000（手/千元 -> 股/元）；weekly / monthly 不换算
    （pro 接口本就是 股 / 元，实证见 fetch_kline 注释）。
    保留 ts_code，供 collector 按代码分组分发到各 CSV。
    """
    df = df.rename(columns={"trade_date": "timestamps", "vol": "volume"})
    df["timestamps"] = pd.to_datetime(df["timestamps"], format="%Y%m%d")
    for c in ("volume", "amount"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if period == "daily":
        if "volume" in df.columns:
            df["volume"] = df["volume"] * 100
        if "amount" in df.columns:
            df["amount"] = df["amount"] * 1000
    return df


def fetch_kline_bulk(period: str, trade_date, adjust: str = "") -> Optional[pd.DataFrame]:
    """全市场某周期在 trade_date 的 K 线（pro.{period}(trade_date=D) 单请求）。

    返回带 ts_code 的 df：ts_code + timestamps + OHLC + volume + amount（口径同 fetch_kline）。
    仅支持不复权（adjust != '' 抛 ValueError）；period 非日/周/月，或当日无 bar（非周期末
    交易日）返回 None。异常（无权限等）直接抛出，由 collector 捕获后回退逐个取数（不静默）。
    """
    if period not in DAILY_PERIODS:
        return None
    if (adjust or "") != "":
        raise ValueError("fetch_kline_bulk 仅支持不复权（adjust='')")
    _init()
    df = getattr(_pro, period)(trade_date=fmt_date(trade_date, sep=False))
    if df is None or df.empty:
        return None
    df = _bulk_period_convert(df.copy(), period)
    keep = [c for c in ["ts_code", "timestamps", "open", "high", "low", "close", "volume", "amount"]
            if c in df.columns]
    df = df[keep].sort_values("timestamps").reset_index(drop=True)
    return df if not df.empty else None


def fetch_period_snapshot_bulk(period: str, ref_date=None, adjust: str = "") -> Optional[pd.DataFrame]:
    """全市场「进行中周期」动态快照（pro.stk_weekly_monthly，更新周/月动态快照）。

    与 fetch_kline_bulk（pro.{period}(trade_date=D)，仅周期末交易日返回 bar）互补：本接口在
    周期内**每天**都返回「当周/当月截至最新」的动态 bar（随交易日推进逐日增长，周期末达全市场；
    实证 2026-10-08 周四：本周五快照已含约 2700 只当周 bar、上一完整周 5565 只），供每日流水线
    覆盖刷新当前进行中周期行，保持「每天都更新周/月数据」的行为。

    日期口径（与磁盘历史一致，勿改成 pro.weekly 的「实际最后交易日」）：
      周线 -> trade_date = ref_date 所在周的**周五日历日**（磁盘周线以周五标注，如 2026-10-02）；
      月线 -> start_date = ref_date、end_date = ref_date 所在**月末日历日**（磁盘月线以月末标注）。
    单位口径：stk_weekly_monthly 的 vol=手 -> ×100 转股、amount=千元 -> ×1000 转元（周/月线
      均如此，与旧快照及磁盘近期周/月线一致；★其 vol 单位=手，与 fetch_kline 用的
      pro.weekly/monthly（vol=股、不换算）不同，但 ×100 后同样得股，最终口径一致）。
    返回带 ts_code 的 df：ts_code + timestamps + OHLC + volume + amount。仅支持不复权
      （adjust != '' 抛 ValueError）；period 非周/月返回 None；无数据返回 None。
    """
    if period not in ("weekly", "monthly"):
        return None
    if (adjust or "") != "":
        raise ValueError("fetch_period_snapshot_bulk 仅支持不复权（adjust='')")
    _init()
    if ref_date:
        ref = pd.to_datetime(fmt_date(ref_date, sep=False), format="%Y%m%d")
    else:
        ref = pd.Timestamp(datetime.now().date())
    if period == "weekly":
        friday = ref + timedelta(days=(4 - ref.weekday()) % 7)   # 本周五（ref 为周五则当天）
        df = _pro.stk_weekly_monthly(trade_date=friday.strftime("%Y%m%d"), freq="week")
    else:
        import calendar
        month_end = ref.replace(day=calendar.monthrange(ref.year, ref.month)[1])
        df = _pro.stk_weekly_monthly(start_date=ref.strftime("%Y%m%d"),
                                     end_date=month_end.strftime("%Y%m%d"), freq="month")
    if df is None or df.empty:
        return None
    # 单位换算：vol 手->股 ×100、amount 千元->元 ×1000（周/月线一致，与周/月动态快照一致）
    df = df.rename(columns={"trade_date": "timestamps", "vol": "volume"})
    df["timestamps"] = pd.to_datetime(df["timestamps"], format="%Y%m%d")
    for c in ("volume", "amount"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if "volume" in df.columns:
        df["volume"] = df["volume"] * 100
    if "amount" in df.columns:
        df["amount"] = df["amount"] * 1000
    keep = [c for c in ["ts_code", "timestamps", "open", "high", "low", "close", "volume", "amount"]
            if c in df.columns]
    df = df[keep].sort_values("timestamps").reset_index(drop=True)
    return df if not df.empty else None


def fetch_ths_daily_bulk(trade_date) -> Optional[pd.DataFrame]:
    """全市场概念/行业指数在 trade_date 的日线（pro.ths_daily(trade_date=D) 单请求）。

    返回原始 df（含 ts_code/trade_date/OHLC/vol[/amount]），不做单位换算
    （实现 fetch_ths_daily：概念 K 线仅 rename，换算/清洗由 collector 负责）。无数据返回 None。
    """
    _init()
    df = _pro.ths_daily(trade_date=fmt_date(trade_date, sep=False))
    return None if (df is None or df.empty) else df


def fetch_sw_daily_bulk(trade_date) -> Optional[pd.DataFrame]:
    """全市场申万行业在 trade_date 的日线（pro.sw_daily(trade_date=D) 单请求）。

    返回原始 df（含 ts_code/trade_date/close/amount 等），不做单位换算（同 fetch_sw_daily）。
    无数据返回 None。
    """
    _init()
    df = _pro.sw_daily(trade_date=fmt_date(trade_date, sep=False))
    return None if (df is None or df.empty) else df


# ============================================================
# 指数 / 概念 / 行业取数（P4d）
# ============================================================
# 周期 -> pro 指数接口名
_INDEX_API = {"daily": "index_daily", "weekly": "index_weekly", "monthly": "index_monthly"}


def fetch_index_kline(ts_code, period: str = "daily", start_date=None, end_date=None):
    """指数 K 线（pro.index_daily/weekly/monthly）。

    返回 rename(trade_date->timestamps, vol->volume) + 单位换算（×100/×1000）后的 df，
    保留 pre_close/change/pct_chg；列选择/dropna/合并由 collector 负责。
    单位契约实现 download_index_data：tushare vol=手 -> ×100 转股，amount=千元 -> ×1000 转元。
    """
    _init()
    api_name = _INDEX_API.get(period)
    if api_name is None:
        return None
    start = fmt_date(start_date, sep=False) or "20100101"
    end = fmt_date(end_date, sep=False) or datetime.now().strftime("%Y%m%d")
    df = getattr(_pro, api_name)(ts_code=ts_code, start_date=start, end_date=end)
    if df is None or df.empty:
        return None
    df = df.rename(columns={"trade_date": "timestamps", "vol": "volume"})
    df["timestamps"] = pd.to_datetime(df["timestamps"], format="%Y%m%d")
    if "volume" in df.columns:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce") * 100
    if "amount" in df.columns:
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce") * 1000
    return df


def fetch_ths_index(index_type: str = "N"):
    """同花顺指数列表（pro.ths_index）。index_type: N=概念/I=行业/S=风格。返回原始 df。"""
    _init()
    return _pro.ths_index(exchange="A", type=index_type)


def fetch_ths_daily(ts_code, start_date=None, end_date=None):
    """同花顺概念/行业指数日线（pro.ths_daily）。返回原始 df（trade_date/open/.../vol/amount）。

    概念 K 线不做单位换算（实现 batch_download_all_concepts：仅 rename vol->volume）。"""
    _init()
    kwargs = {"ts_code": ts_code}
    start = fmt_date(start_date, sep=False)
    end = fmt_date(end_date, sep=False)
    if start:
        kwargs["start_date"] = start
    if end:
        kwargs["end_date"] = end
    return _pro.ths_daily(**kwargs)


def fetch_ths_member(ts_code):
    """同花顺概念成分股（pro.ths_member）。返回原始 df（ts_code/con_code/con_name/...）。"""
    _init()
    return _pro.ths_member(ts_code=ts_code)


def fetch_sw_daily(ts_code, start_date=None, end_date=None):
    """申万行业日线（pro.sw_daily）。返回原始 df（trade_date/close/amount/...）。"""
    _init()
    kwargs = {"ts_code": ts_code}
    start = fmt_date(start_date, sep=False)
    end = fmt_date(end_date, sep=False)
    if start:
        kwargs["start_date"] = start
    if end:
        kwargs["end_date"] = end
    return _pro.sw_daily(**kwargs)


def fetch_index_member_all(l1_code, is_new: str = "Y"):
    """申万行业成分（pro.index_member_all），按 L1 拉取三级归属。返回原始 df。"""
    _init()
    return _pro.index_member_all(l1_code=l1_code, is_new=is_new)


# ============================================================
# 每日指标 / 交易日历（P4e，实现 collect_daily_indicators）
# ============================================================
def fetch_daily_basic(code, start_date=None, end_date=None, fields: str = DAILY_BASIC_FIELDS):
    """每日指标（pro.daily_basic：换手率/量比/PE/PB/市值等 18 列）。

    code 可为 6 位纯数字或带市场后缀；返回按 trade_date 升序的原始 df
    （trade_date 为 YYYYMMDD 原样字符串，不转 datetime、不换算单位，与磁盘契约一致）。
    列选择/去重/落盘由 collector 负责。无数据返回 None。
    """
    _init()
    ts_code = str(code) if "." in str(code) else to_ts_code(code)
    kwargs = {"ts_code": ts_code, "fields": fields}
    start = fmt_date(start_date, sep=False)
    end = fmt_date(end_date, sep=False)
    if start:
        kwargs["start_date"] = start
    if end:
        kwargs["end_date"] = end
    df = _pro.daily_basic(**kwargs)
    if df is None or df.empty:
        return None
    return df.sort_values("trade_date").reset_index(drop=True)


def fetch_dividend(ts_code, fields: str = DIVIDEND_FIELDS):
    """分红送股（pro.dividend：13 字段，实现 download_dividend_data）。

    ts_code 可为 6 位纯数字或带市场后缀；返回原始 df（ann_date/end_date 等为 YYYYMMDD
    原样字符串，不转 datetime、不换算单位）。列选择/去重/排序/落盘由 collector 负责。
    无数据返回 None；异常直接抛出由 collector 处理（不静默降级）。
    """
    _init()
    code = str(ts_code) if "." in str(ts_code) else to_ts_code(ts_code)
    df = _pro.dividend(ts_code=code, fields=fields)
    if df is None or df.empty:
        return None
    return df


def get_latest_trade_date(max_days_back: int = 10) -> str:
    """最近交易日（向前查找，跳周末，用 pro.daily(000001.SZ) 验证是否开市）。

    实现 collect_daily_indicators.get_latest_trade_date：均失败时回退到最近非周末日。返回 YYYYMMDD。
    """
    _init()
    for i in range(max_days_back):
        check = datetime.now() - timedelta(days=i)
        if check.weekday() >= 5:
            continue
        ds = check.strftime("%Y%m%d")
        try:
            df = _pro.daily(trade_date=ds, ts_code="000001.SZ")
            if df is not None and not df.empty:
                return ds
        except Exception:
            continue
    for i in range(max_days_back):
        check = datetime.now() - timedelta(days=i)
        if check.weekday() < 5:
            return check.strftime("%Y%m%d")
    return datetime.now().strftime("%Y%m%d")

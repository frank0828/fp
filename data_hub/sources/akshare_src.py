# -*- coding: utf-8 -*-
"""
akshare 数据源（主源，免费无 token）。

能力（P3）：
  - K 线全周期：日/周/月（stock_zh_a_hist）+ 1/5/15/30/60 分钟（stock_zh_a_hist_min_em，重试 3 次）
  - 全市场代码列表 stock_list()、股票名称 stock_name()

单位契约：akshare 成交量单位=手 → ×100 转股；成交额单位=元（不变）。
复权：默认不复权（bfq.md），adjust='' 直接透传 akshare。
指数/概念/行业/热点等专用取数在 P4 对应 collector 需要时补充到本模块。
"""
from __future__ import annotations

import time
from threading import Lock
from typing import List, Optional

import pandas as pd

from .base import (
    ALL_PERIODS,
    DAILY_PERIODS,
    MINUTE_PERIODS,
    norm_code,
    fmt_date,
)

NAME = "akshare"
TIER = "primary"
NEEDS_TOKEN = False

_ak = None

# akshare 列名（中文）-> 标准英文
_HIST_RENAME = {
    "日期": "timestamps", "开盘": "open", "收盘": "close", "最高": "high",
    "最低": "low", "成交量": "volume", "成交额": "amount", "振幅": "amplitude",
    "涨跌幅": "pct_change", "涨跌额": "change", "换手率": "turnover",
}
_MIN_RENAME = {
    "时间": "timestamps", "开盘": "open", "收盘": "close", "最高": "high",
    "最低": "low", "成交量": "volume", "成交额": "amount",
}


def _import():
    """懒加载 akshare（未安装时抛 ImportError，由 is_available 捕获）"""
    global _ak
    if _ak is None:
        import akshare as ak
        _ak = ak
    return _ak


def is_available() -> bool:
    try:
        _import()
        return True
    except Exception:
        return False


def availability_note() -> str:
    return "" if is_available() else "akshare 未安装（pip install akshare）"


def supports(period: str) -> bool:
    return period in ALL_PERIODS


def fetch_kline(
    code,
    period: str = "daily",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    adjust: str = "",
) -> Optional[pd.DataFrame]:
    """获取 K 线（返回 rename + 单位换算后的原始 df，未清洗；base.normalize_kline 负责清洗）"""
    ak = _import()
    code = norm_code(code)
    adjust = adjust or ""

    if period in MINUTE_PERIODS:
        return _fetch_minute(ak, code, period, adjust)
    if period in DAILY_PERIODS:
        return _fetch_daily(ak, code, period, start_date, end_date, adjust)
    return None


def _fetch_daily(ak, code, period, start_date, end_date, adjust) -> Optional[pd.DataFrame]:
    kwargs = {"symbol": code, "period": period, "adjust": adjust}
    sd = fmt_date(start_date, sep=False)
    ed = fmt_date(end_date, sep=False)
    if sd:
        kwargs["start_date"] = sd
    if ed:
        kwargs["end_date"] = ed
    df = ak.stock_zh_a_hist(**kwargs)
    if df is None or df.empty:
        return None
    df = df.rename(columns=_HIST_RENAME)
    # 成交量：手 -> 股
    if "volume" in df.columns:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce") * 100
    return df


def _fetch_minute(ak, code, period, adjust, max_retries: int = 3) -> Optional[pd.DataFrame]:
    # stock_zh_a_hist_min_em 的 adjust：''=不复权
    em_adjust = adjust if adjust != "qfq" else ""
    for attempt in range(max_retries):
        try:
            df = ak.stock_zh_a_hist_min_em(symbol=code, period=period, adjust=em_adjust)
            if df is not None and not df.empty:
                df = df.rename(columns=_MIN_RENAME)
                if "volume" in df.columns:
                    df["volume"] = pd.to_numeric(df["volume"], errors="coerce") * 100
                return df
        except Exception:
            if attempt < max_retries - 1:
                time.sleep((attempt + 1) * 2)
    return None


# ============================================================
# 通用基础能力：列表 / 名称
# ============================================================
def stock_list() -> List[str]:
    """全市场 A 股 6 位代码列表（stock_info_a_code_name）"""
    ak = _import()
    df = ak.stock_info_a_code_name()
    if df is None or df.empty or "code" not in df.columns:
        return []
    return sorted({norm_code(x) for x in df["code"].astype(str).tolist()})


def stock_name(code) -> str:
    """股票简称（stock_individual_info_em）；失败返回 '未知股票'"""
    ak = _import()
    code = norm_code(code)
    try:
        info = ak.stock_individual_info_em(symbol=code)
        if info is not None and not info.empty:
            row = info[info["item"] == "股票简称"]
            if not row.empty:
                return str(row["value"].iloc[0])
    except Exception:
        pass
    return "未知股票"


# ============================================================
# 行业板块取数（P4d，实现 get_industry_summary / get_industry_constituents / collect_sectors）
# ============================================================
def industry_summary_ths():
    """同花顺行业板块一览（ak.stock_board_industry_summary_ths）。返回原始 df。"""
    ak = _import()
    return ak.stock_board_industry_summary_ths()


def industry_cons_em(symbol):
    """东方财富行业板块成分股（ak.stock_board_industry_cons_em）。返回原始 df。"""
    ak = _import()
    return ak.stock_board_industry_cons_em(symbol=symbol)


# ------------------------------------------------------------
# 东财 push2 clist：自建单请求版（取代 ak.stock_board_industry_name_em）
#
# 不直接用 akshare 的原因（2026-10-22 实测）：
#   1) akshare 内部用 requests.get 默认 trust_env=True → 走 Windows 系统代理，
#      上游被拒时只抛出 ProxyError，看不到真因；
#   2) akshare 走分页循环，一次采集要发 1+N 个请求，极易触发东财风控断连；
#      行业板块总数 ~86，pz=100 一个请求就能拿全。
#   本实现：显式直连 + 进程内节流 + 多边缘轮换，单请求拿全。
# ------------------------------------------------------------
_EM_PUSH2_EDGES = (
    "17.push2.eastmoney.com",
    "1.push2.eastmoney.com",
    "82.push2.eastmoney.com",
    "40.push2.eastmoney.com",
    "push2his.eastmoney.com",
)
_EM_CLIST_PATH = "/api/qt/clist/get"
_EM_UT = "bd1d9ddb04089700cf9c27f6f7426281"
_EM_INDUSTRY_FS = "m:90 t:2 f:!50"
_EM_INDUSTRY_FIELDS = "f3,f12,f14,f104,f105,f128,f140,f141"
_EM_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
_EM_MIN_INTERVAL = 1.5   # 两次东财请求的最小间隔（秒）
_EM_PAGE_EDGE_TRIES = 3  # 翻页时每页最多尝试的边缘数（首屏固定试全部）
_EM_SORT_FID = "f12"     # 按板块代码升序翻页：优先涨跌幅排序会在盘中漂移，导致跳页/重页
_EM_SORT_PO = "0"
_em_last_call = 0.0
_em_lock = Lock()


def _em_throttle() -> None:
    """进程内限速：保证两次东财请求至少间隔 _EM_MIN_INTERVAL 秒"""
    global _em_last_call
    with _em_lock:
        wait = _EM_MIN_INTERVAL - (time.time() - _em_last_call)
        if wait > 0:
            time.sleep(wait)
        _em_last_call = time.time()


def _em_clist_page(edge: str, page: int, page_size: int, fs: str, fields: str,
                   timeout: int = 15):
    """东财 clist 单页（显式直连，不读系统/环境代理）→ (rows, total)"""
    import requests

    sess = requests.Session()
    sess.trust_env = False
    try:
        resp = sess.get(
            f"https://{edge}{_EM_CLIST_PATH}",
            params={"pn": str(page), "pz": str(page_size), "po": _EM_SORT_PO, "np": "1",
                    "ut": _EM_UT, "fltt": "2", "invt": "2", "fid": _EM_SORT_FID,
                    "fs": fs, "fields": fields},
            headers={"User-Agent": _EM_UA, "Accept": "*/*"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
    finally:
        sess.close()

    data = payload.get("data") or {}
    diff = data.get("diff") or []
    rows = list(diff.values()) if isinstance(diff, dict) else list(diff)
    return rows, int(data.get("total") or 0)


def _rotate(seq, first):
    """把上次成功的边缘提到最前，其余保持原顺序"""
    ordered = [first] if first in seq else []
    ordered.extend(x for x in seq if x != first)
    return ordered


def industry_name_em(max_edges: int = 5):
    """东方财富行业板块列表（等价 ak.stock_board_industry_name_em）。

    返回列：板块名称 / 板块代码 / 涨跌幅 / 上涨家数 / 下跌家数。
    pz=100 单请求拿全（行业板块 ~86 个），命中一个可用边缘即返回；
    全部边缘失败时抛 RuntimeError，带上每个边缘的失败摘要。
    """
    edges = _EM_PUSH2_EDGES[:max(1, max_edges)]
    rows, total, errors = [], 0, []
    good_edge = None

    for edge in edges:
        try:
            _em_throttle()
            rows, total = _em_clist_page(edge, 1, 100, _EM_INDUSTRY_FS, _EM_INDUSTRY_FIELDS)
            if rows:
                good_edge = edge
                break
            errors.append(f"{edge}: 空响应")
        except Exception as e:
            errors.append(f"{edge}: {type(e).__name__}: {str(e)[:80]}")
            rows = []

    if not rows:
        raise RuntimeError("东财行业板块全部边缘失败 | " + " ; ".join(errors))

    # 兜底翻页：不盲信服务端 total（不同边缘回传不一致），按“上一页是否满页”判断
    # 是否还有下一页，最多 8 页（行业板块约 5 页）。
    # 每页允许换边缘重试（东财单边缘会间歇性 RST），最多试 _EM_PAGE_EDGE_TRIES 个。
    page = 2
    last_len = len(rows)
    while page <= 8 and last_len >= 100:
        more, page_edge = [], None
        for edge in _rotate(edges, good_edge)[:_EM_PAGE_EDGE_TRIES]:
            try:
                _em_throttle()
                more, _ = _em_clist_page(edge, page, 100, _EM_INDUSTRY_FS, _EM_INDUSTRY_FIELDS)
                page_edge = edge
                if more:
                    break
            except Exception:
                more = []
                continue
        if not more:
            break
        rows.extend(more)
        last_len = len(more)
        good_edge = page_edge or good_edge
        page += 1

    df = pd.DataFrame({
        "板块名称": [r.get("f14") for r in rows],
        "板块代码": [r.get("f12") for r in rows],
        "涨跌幅": pd.to_numeric([r.get("f3") for r in rows], errors="coerce"),
        "上涨家数": [r.get("f104") for r in rows],
        "下跌家数": [r.get("f105") for r in rows],
    })
    df = df.dropna(subset=["板块名称"])
    # 翻页期间盘中涨跌变化会让同一板块跨页重复，按代码去重（保留首次）
    df = df.drop_duplicates(subset=["板块代码"], keep="first")
    # 与 akshare 一致：按涨跌幅降序；同时透出服务端声明的总数供上游校完整性
    df = df.sort_values("涨跌幅", ascending=False, na_position="last").reset_index(drop=True)
    df.attrs["expected_total"] = total
    return df

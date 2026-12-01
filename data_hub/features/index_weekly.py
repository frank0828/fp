# -*- coding: utf-8 -*-
"""指数周线技术指标（指数周线技术指标）。

计算范围：
  - 仅处理 沪深300 / 中证500 两个指数；
  - 中证500 找 zz500_weekly.csv（磁盘不存在）→ 恒失败（半坏）；
  - 沪深300 把 MA 写进遗留文件 hs300_weekly.csv（828 行、7 base 列），与真实
    000300_weekly.csv（857 行、10 base 列）并存且已发散。

覆盖范围：
  - 覆盖 INDEX_CONFIG 全部指数，凡磁盘存在周线 CSV 者皆算
    （zzqz 中证全指周线目录为空、无数据 → 跳过）；
  - 写进真正的 {short_name}_weekly.csv（在 10 列 K 线契约后追加 5 列指标，就地）；
  - MA 口径按严格窗口计算 MA：close.rolling(window=n, min_periods=n).mean()
    —— 严格窗口，首 n-1 行为 NaN；**与个股周线 _w_ma 的 min_periods=1 不同，不可混用**；
    MA30_Slope = MA30.pct_change(periods=10) * 100（默认 fill_method，屏蔽弃用告警）。

依赖：storage 读写 + config 指数表；纯本地计算、不联网（量极小，串行即可）。
指标写回对应指数周线文件。
"""
from __future__ import annotations

import warnings
from pathlib import Path
from typing import List, Optional

import pandas as pd

from ..config import INDEX_CONFIG, INDEX_DATA_ROOT
from ..storage import paths, csv_io
from ..storage.metadata import read_metadata

# 指数指标使用 MA 周期(periods=[10, 30, 50, 100])
INDEX_MA_PERIODS = [10, 30, 50, 100]
# 磁盘追加列序（指数周线追加列顺序：MA10,MA30,MA50,MA100,MA30_Slope）
INDEX_INDICATOR_COLS = ["MA10", "MA30", "MA50", "MA100", "MA30_Slope"]


def _pct_change(s: pd.Series, periods: int = 1) -> pd.Series:
    """计算 pct_change（保留其默认 fill_method='pad' 行为），仅屏蔽弃用告警。

    与 features/weekly.py::_pct_change 口径一致：不改变计算语义，只抑制 pandas 2.x
    对 fill_method 默认值的 FutureWarning，避免刷屏。
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        return s.pct_change(periods=periods)


def compute_index_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """在指数周线 df 上计算 MA10/30/50/100 + MA30_Slope（就地口径，min_periods=n）。

    输入需含 timestamps / close；输出保留原有全部列（含指数的 pre_close/change/pct_chg），
    按 timestamps 升序，并在末尾追加/覆盖 5 个指标列。纯函数、不落盘。
    """
    out = df.copy()
    out["timestamps"] = pd.to_datetime(out["timestamps"])
    out = out.sort_values("timestamps").reset_index(drop=True)
    close = pd.to_numeric(out["close"], errors="coerce")
    for n in INDEX_MA_PERIODS:
        # 严格窗口 min_periods=n：首 n-1 行为 NaN
        out[f"MA{n}"] = close.rolling(window=n, min_periods=n).mean()
    out["MA30_Slope"] = _pct_change(out["MA30"], 10) * 100
    return out


def build_index_one(ts_code: str, verbose: bool = True, root=INDEX_DATA_ROOT) -> Optional[dict]:
    """读取单个指数周线 CSV → 计算指标 → 就地写回（追加 5 列）。

    无周线文件 / 周线为空 → 跳过并返回 None（如 zzqz 中证全指无周线数据）。
    """
    cfg = INDEX_CONFIG.get(ts_code)
    if cfg is None:
        raise ValueError(f"\u4e0d\u652f\u6301\u7684\u6307\u6570\u4ee3\u7801: {ts_code}\uff08\u53ef\u9009 {list(INDEX_CONFIG)}\uff09")
    short_name, name = cfg["short_name"], cfg["name"]
    csv_path = paths.index_csv(short_name, name, "weekly", root)
    if not Path(csv_path).exists():
        if verbose:
            print(f"  \u23ed\ufe0f [{short_name} {name}] \u65e0\u5468\u7ebf\u6587\u4ef6\uff0c\u8df3\u8fc7")
        return None
    with csv_io.transaction(csv_path):
        df = csv_io.read_kline_csv(csv_path, parse_date=False)
        if df is None or df.empty or "close" not in df.columns:
            if verbose:
                print(f"  \u23ed\ufe0f [{short_name} {name}] \u5468\u7ebf\u4e3a\u7a7a\uff0c\u8df3\u8fc7")
            return None
        n0 = len(df)
        record = read_metadata(csv_path, df.attrs["source_hash"])
        out = compute_index_indicators(df)
        csv_io.write_kline_csv(out, csv_path, period="weekly",
                              metadata_record=record if record["state"] == "complete" else None)
    if verbose:
        print(f"  \u2705 [{short_name} {name}] \u5468\u7ebf\u6307\u6807 {n0} \u884c \u2192 +{len(INDEX_INDICATOR_COLS)} \u5217"
              f"\uff08MA10/30/50/100+MA30_Slope\uff09")
    return {"code": short_name, "name": name, "rows": n0, "csv_path": str(csv_path)}


def build_all(verbose: bool = True, root=INDEX_DATA_ROOT) -> List[dict]:
    """遍历 INDEX_CONFIG 全部指数，重算周线指标（纯本地、无联网）。

    返回成功处理的指数结果列表；无周线数据者（zzqz）自动跳过、不计入。
    """
    if verbose:
        names = ", ".join(v["name"] for v in INDEX_CONFIG.values())
        print(f"\u91cd\u5efa\u6307\u6570\u5468\u7ebf\u6307\u6807\uff08{len(INDEX_CONFIG)} \u4e2a\uff09: {names}")
    results: List[dict] = []
    for ts_code in INDEX_CONFIG:
        r = build_index_one(ts_code, verbose, root)
        if r is not None:
            results.append(r)
    if verbose:
        print(f"\u6307\u6570\u5468\u7ebf\u6307\u6807\u5b8c\u6210\uff1a{len(results)}/{len(INDEX_CONFIG)} \u4e2a"
              f"\uff08\u5176\u4f59\u65e0\u5468\u7ebf\u6570\u636e\uff09")
    return results

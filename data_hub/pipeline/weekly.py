# -*- coding: utf-8 -*-
"""
每周编排（周五收盘后或周末执行）。

实现 daily_data_pipeline.run_weekly_pipeline，并纳入 data_hub 的周期策略指标重建 + 指数：
  1. 股票周线（按交易日批量 bulk-by-date）
  2. 指数日/周/月线（collect_all_indices 拉 tushare 完结周期 + 当期周/月线日线重采样，并发 workers=6）
  3. 概念列表（检测新增/移除）
  4. 概念成分股（检测变化，并发 workers=4）
  5. 每日指标补齐（换手率/量比/PE/PB 等，并发，慢）
  6. 周/月线策略指标重建（features.weekly：周线 32 + 月线 34 指标，多进程 workers=8）
  7. 指数周线指标重建（features.index_weekly：MA10/30/50/100+MA30_Slope，就地写回）
"""
from __future__ import annotations

from typing import Dict

from . import common
from ..collectors.base import as_result


def _stock_weekly(verbose: bool = True) -> bool:
    from ..collectors import stock_kline
    return as_result(stock_kline.collect_period_bulk("weekly", verbose=verbose))


def _index(verbose: bool = True) -> bool:
    """指数日/周/月线增量采集 + 当期周/月线日线重采样（与 daily 流水线同步骤）。

    - collect_all_indices：拉 tushare 已完结的日/周/月线（period='all'，并发 workers=6）。
    - synthesize_all_indices：tushare 对指数只发【已完结】周期，本周/本月 bar 拿不到；用已更新
      到最新的指数日线按 ISO 周/自然月重采样出当期 bar（口径经真实数据验证：vol=Σ日线×100、
      amt=Σ日线×1000；reconcile 绝不覆盖 tushare 完结 bar，幂等）。新周线 bar 的 MA 由第 7 步 index-feat 补。
    """
    from ..collectors import index_data
    collected = as_result(index_data.collect_all_indices(period="all", verbose=verbose, workers=6))
    if not collected:
        return collected
    return as_result([collected, index_data.synthesize_all_indices(period="weekly", verbose=verbose),
                      index_data.synthesize_all_indices(period="monthly", verbose=verbose)])


def _concept_list(verbose: bool = True) -> bool:
    from ..collectors import concept
    return as_result(concept.collect_concept_list(verbose=verbose))


def _concept_constituents(verbose: bool = True) -> bool:
    from ..collectors import concept
    return as_result(concept.collect_concept_constituents(verbose=verbose, workers=4))


def _daily_indicators(verbose: bool = True, workers: int = 8) -> bool:
    from ..collectors import daily_indicators
    return as_result(daily_indicators.collect_all(verbose=verbose, workers=workers))


def _rebuild_period_features(verbose: bool = True) -> bool:
    from ..features import weekly as fweekly
    return as_result([fweekly.build_all(period="weekly", verbose=verbose, workers=8),
                      fweekly.build_all(period="monthly", verbose=verbose, workers=8)])


def _index_features(verbose: bool = True) -> bool:
    """指数周线指标重建（MA10/30/50/100 + MA30_Slope，就地写回周线 CSV；纯本地、不联网）。

    紧跟指数采集：新采到的周线行这 5 列为 NaN，重跑即刷新（等价 CLI `index-feat`）。
    """
    from ..features import index_weekly as fiw
    return as_result(fiw.build_all(verbose=verbose))


def weekly_tasks(verbose: bool = True) -> list:
    return [
        ("股票周线（增量）", lambda: _stock_weekly(verbose)),
        ("指数日/周/月线（增量采集）", lambda: _index(verbose)),
        ("概念列表", lambda: _concept_list(verbose)),
        ("概念成分股", lambda: _concept_constituents(verbose)),
        ("每日指标（并发补齐）", lambda: _daily_indicators(verbose)),
        ("周/月线策略指标重建", lambda: _rebuild_period_features(verbose)),
        ("指数周线指标重建（MA10/30/50/100+Slope）", lambda: _index_features(verbose)),
    ]


def run_weekly(verbose: bool = True) -> Dict[str, bool]:
    """执行每周更新流水线，返回 {任务名: 是否成功}。"""
    return common.run_tasks("每周数据更新流程", weekly_tasks(verbose), verbose=verbose)

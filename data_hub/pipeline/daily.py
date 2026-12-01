# -*- coding: utf-8 -*-
"""
每日编排（交易日收盘后执行）。

实现 daily_data_pipeline.run_daily_pipeline 的任务集，并补上 data_hub 的「特征保鲜」：
  1. 股票日线（上市名单兜底建档/回补 + 全市场按日批量 + 5 富化列，富化多进程 workers=8）
  2. 周/月线每日动态快照（stk_weekly_monthly 覆盖刷新当周/当月，周内逐日更新）
  3. 日线特征 parquet 重建（增量，多进程）——保持 features 新鲜，缓解下游在线重算丢扩展列（方案 §5）
  4. 周/月线指标重建（周线 32 + 月线 34 列，多进程 workers=8）——与 weekly.py 同步骤，日线更新完即刷新周/月线指标
  5. 指数（日/周/月增量采集 → 当期周/月线日线重采样 → 周线指标重建，逐代码并发 workers=6）
  6. 概念 K 线（先刷新列表，再按交易日批量 bulk-by-date）

※ 每日模式刻意跳过「每日指标」（网络抓取，慢），留到每周/全量补齐（与旧设计一致）。
※ 步骤 4 为本地 CPU 全量重算（weekly.build_all 无增量跳过）；完整更新 full=daily+weekly 会再算一次（幂等，无副作用）。
"""
from __future__ import annotations

from typing import Dict

from . import common
from ..collectors.base import as_result


def _stock_daily(verbose: bool = True) -> bool:
    """上市名单兜底 + 日线批量采集 + 富化，三步解耦。

    兜底建档（ensure_listed_universe）先于批量：宇宙按概念成分股建立，日更只补既有目录，
    不在名单兜底里建档的新股/遗漏股会永久漏更（实测 603408 等 115 只）。

    富化是纯本地幂等计算，必须无条件执行：只要采集有任一标的主键缺失或校验失败，
    整批状态即为 partial，而 partial 的布尔值为假。若把采集结果当富化的前置条件，
    单只停牌/退市股的脏行会让全市场富化整批跳过，新增行永久残留 5 个空富化列。
    兜底结果并入整批状态：建档/回补失败同样不能被富化成功掩盖。
    """
    from ..collectors import stock_kline
    ensured = as_result(stock_kline.ensure_listed_universe(verbose=verbose))
    collected = as_result(stock_kline.collect_daily_bulk(verbose=verbose))
    enriched = as_result(stock_kline.enrich_daily_all(verbose=verbose, workers=8))
    return as_result([ensured, collected, enriched])


def _stock_period_snapshot(verbose: bool = True) -> bool:
    """周/月线每日动态快照：stk_weekly_monthly 覆盖刷新当周/当月进行中的 bar（实现旧每日更新）。

    周内每天把「本周五 / 本月末」这一行刷新到最新（值随交易日增长），保持「每天都更新
    周/月数据」的行为；历史周期补齐仍由 weekly 流水线的 collect_period_bulk 负责。
    """
    from ..collectors import stock_kline
    return as_result([stock_kline.collect_period_snapshot("weekly", verbose=verbose),
                      stock_kline.collect_period_snapshot("monthly", verbose=verbose)])


def _rebuild_daily_features(verbose: bool = True) -> bool:
    from ..features import builder
    return as_result(builder.build_all(workers=8, force=False, incremental_only=True, extended=True))


def _rebuild_period_features(verbose: bool = True) -> bool:
    """周/月线策略指标重建（周线 32 + 月线 34 列），多进程 workers=8。

    与 weekly.py 的同名步骤一致：weekly.build_all 读 CSV→算指标→写回（本地 CPU 全量，无增量跳过）。
    纳入每日后，日线更新完即刷新周/月线指标，使下游周线策略当日可用。OHLCV 不复权，与既有落盘一致。
    """
    from ..features import weekly as fweekly
    return as_result([fweekly.build_all(period="weekly", verbose=verbose, workers=8),
                      fweekly.build_all(period="monthly", verbose=verbose, workers=8)])


def _index(verbose: bool = True) -> bool:
    """指数：日/周/月增量采集 → 当期周/月线日线重采样 → 周线指标重建。

    三步解耦：采集只要有任一周期空返回或失败，整批即为 partial（布尔为假）。
    重采样与指标重建都是纯本地计算，必须无条件执行 —— 月线在当期未完结时必然返回空，
    若把它当前置条件，本周指数周线 bar 与 MA 会整体缺失，market_env 也就无从取值。
    """
    from ..collectors import index_data
    from ..features import index_weekly as fiw
    collected = as_result(index_data.collect_all_indices(period="all", verbose=verbose, workers=6))
    synthesized = as_result([index_data.synthesize_all_indices(period="weekly", verbose=verbose),
                             index_data.synthesize_all_indices(period="monthly", verbose=verbose)])
    features = as_result(fiw.build_all(verbose=verbose))
    return as_result([collected, synthesized, features])


def _concept_kline(verbose: bool = True) -> bool:
    from ..collectors import concept
    listed = as_result(concept.collect_concept_list(verbose=verbose))   # 强制刷新列表，防本地残缺漏更
    if not listed:
        return listed
    return as_result([listed, concept.collect_concept_kline_bulk(verbose=verbose)])


def daily_tasks(verbose: bool = True) -> list:
    return [
        ("股票日线（批量+富化）", lambda: _stock_daily(verbose)),
        ("周/月线每日动态快照（当周/月覆盖刷新）", lambda: _stock_period_snapshot(verbose)),
        ("日线特征重建（保鲜）", lambda: _rebuild_daily_features(verbose)),
        ("周/月线指标重建（保鲜）", lambda: _rebuild_period_features(verbose)),
        ("指数数据", lambda: _index(verbose)),
        ("概念 K 线（刷新列表+增量）", lambda: _concept_kline(verbose)),
    ]


def run_daily(verbose: bool = True) -> Dict[str, bool]:
    """执行每日更新流水线，返回 {任务名: 是否成功}。"""
    return common.run_tasks("每日数据更新流程", daily_tasks(verbose), verbose=verbose)

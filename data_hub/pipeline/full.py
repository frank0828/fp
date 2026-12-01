# -*- coding: utf-8 -*-
"""
完整编排（每日 + 每周）。实现 daily_data_pipeline.run_full_pipeline。
"""
from __future__ import annotations

from typing import Dict

from . import common
from ..collectors.base import ResultMap
from .daily import run_daily
from .weekly import run_weekly


def run_full(verbose: bool = True) -> Dict[str, bool]:
    """先每日、再每周（每周任务已含强制刷新），返回合并的 {任务名: 是否成功}。"""
    if verbose:
        common.print_header("完整数据更新流程（每日 + 每周）", "#", 90)
    results = ResultMap()
    results.update(run_daily(verbose=verbose))
    if verbose:
        print("\n" + "=" * 90)
    weekly = run_weekly(verbose=verbose)
    values = weekly.task_results if isinstance(weekly, ResultMap) else weekly
    for name, value in values.items():
        if name in results.task_results:
            results.record(name, [results.task_results[name], value])
        else:
            results.record(name, value)
    if verbose:
        common.print_header("完整更新流程结束", "#", 90)
        succ = sum(results.values())
        print(f"合计: {succ}/{len(results)} 任务成功")
    return results

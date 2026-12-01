# -*- coding: utf-8 -*-
"""
编排层：把 collectors（采集）+ features（指标）组织成可一键运行的流水线。

  daily      每日：股票日线/周月每日动态快照/日线特征保鲜/周月指标重建/指数/概念K线
  weekly     每周：股票周线/概念列表/成分股/每日指标/周月策略指标重建
  full       完整：daily + weekly
  bootstrap  全量建库（冷启动/重建）：建宇宙 + 全历史（冷启动/重建）
  scheduler  定时：auto 17:30（周五加 weekly）
  common     任务 runner + 打印格式

分层原则：pipeline 只依赖 collectors/features，不被它们反向依赖。
"""
from __future__ import annotations

from . import common
from .common import run_tasks, print_header, print_step
from .daily import run_daily, daily_tasks
from .weekly import run_weekly, weekly_tasks
from .full import run_full
from .bootstrap import run_bootstrap, bootstrap_tasks, build_universe, check_prerequisites
from .scheduler import run_auto, next_run, tick

__all__ = [
    "common",
    "run_tasks",
    "print_header",
    "print_step",
    "run_daily",
    "daily_tasks",
    "run_weekly",
    "weekly_tasks",
    "run_full",
    "run_bootstrap",
    "bootstrap_tasks",
    "build_universe",
    "check_prerequisites",
    "run_auto",
    "next_run",
    "tick",
]

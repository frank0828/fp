# -*- coding: utf-8 -*-
"""
定时编排（auto 模式）。实现 daily_data_pipeline.auto_schedule：
每个交易日 17:30 执行每日更新；周五额外执行每周更新。

为可测性拆出纯函数：
  next_run(now, hour, minute) -> datetime  （不 sleep，便于单测边界）
  tick(trigger_time)          -> dict       （执行一次：daily，周五加 weekly）
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Dict

from . import common
from .daily import run_daily
from .weekly import run_weekly

DEFAULT_HOUR = 17
DEFAULT_MINUTE = 30
FRIDAY = 4  # datetime.weekday(): 周一=0 … 周五=4


def next_run(now: datetime, hour: int = DEFAULT_HOUR,
             minute: int = DEFAULT_MINUTE) -> datetime:
    """返回下一个 (hour:minute) 触发时刻；若今日该时刻已过则顺延一天。"""
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now >= target:
        target = target + timedelta(days=1)
    return target


def tick(trigger_time: datetime, verbose: bool = True) -> Dict[str, bool]:
    """执行一次定时任务：每日更新；若触发日为周五，追加每周更新。"""
    results: Dict[str, bool] = {}
    results.update(run_daily(verbose=verbose))
    if trigger_time.weekday() == FRIDAY:
        if verbose:
            print("\n今天是周五，追加执行每周更新任务...")
        results.update(run_weekly(verbose=verbose))
    return results


def run_auto(hour: int = DEFAULT_HOUR, minute: int = DEFAULT_MINUTE,
             verbose: bool = True) -> None:
    """阻塞式定时循环（Ctrl+C 退出）。"""
    if verbose:
        common.print_header("自动定时模式", "=", 80)
        print(f"将在每个交易日 {hour:02d}:{minute:02d} 自动执行每日更新；周五追加每周更新。")
        print("按 Ctrl+C 退出。")
    try:
        while True:
            now = datetime.now()
            target = next_run(now, hour, minute)
            sleep_secs = (target - now).total_seconds()
            if verbose:
                print(f"\n下次执行: {target.strftime('%Y-%m-%d %H:%M:%S')}"
                      f"（等待 {int(sleep_secs // 3600)} 小时 {int((sleep_secs % 3600) // 60)} 分钟）")
            if sleep_secs > 0:
                time.sleep(sleep_secs)
            if verbose:
                print("\n" + "=" * 90)
                print(f"定时任务触发: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
            tick(target, verbose=verbose)
            if verbose:
                print("\n本次定时任务完成！")
    except KeyboardInterrupt:
        if verbose:
            print("\n\n已停止自动定时任务")

# -*- coding: utf-8 -*-
"""
编排层公共工具：统一的任务 runner + 打印格式（实现 daily_data_pipeline 的输出风格）。

每个 pipeline 子模块（daily/weekly/full）把「任务」表达为 (名称, 无参可调用) 列表，
交给 run_tasks 顺序执行：单任务异常被隔离（不中断整条流水线），末尾汇总成功/失败。
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Callable, Dict, List, Tuple
from ..collectors.base import as_result, ResultMap, TaskResult

Task = Tuple[str, Callable[[], bool]]


def print_header(title: str, char: str = "=", width: int = 90) -> None:
    print(f"\n{char * width}\n {title}\n{char * width}")


def print_step(i: int, total: int, desc: str) -> None:
    print(f"\n[{i}/{total}] {desc}")
    print("-" * 80)


def run_tasks(title: str, tasks: List[Task], interval: float = 1.0,
              verbose: bool = True) -> Dict[str, bool]:
    """顺序执行任务列表，返回 {任务名: 是否成功}。

    - 单任务抛异常 → 记为失败并打印栈，继续下一任务（不静默吞错）。
    - 任务返回 falsy 亦记为失败。
    """
    start = time.time()
    if verbose:
        print_header(title, "=", 90)
        print(f"执行时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    results = ResultMap()
    total = len(tasks)
    for i, (name, fn) in enumerate(tasks, 1):
        if verbose:
            print_step(i, total, name)
        try:
            result = as_result(fn())
        except Exception as exc:
            result = TaskResult("failed", total=1, failed=1,
                                message=f"任务异常: {type(exc).__name__}")
            if verbose:
                print(f"❌ {name} {result.message}")
        results.record(name, result)
        if interval and i < total:
            time.sleep(interval)
    if verbose:
        _summary(title, results, time.time() - start)
    return results


def _summary(title: str, results: Dict[str, bool], elapsed: float) -> None:
    print_header(f"{title} · 完成", "=", 90)
    print(f"总耗时: {elapsed / 60:.1f} 分钟")
    print("\n任务执行结果:")
    for name, ok in results.items():
        print(f"  [{'成功' if ok else '失败'}] {name}")
    succ = sum(results.values())
    print(f"\n统计: {succ}/{len(results)} 任务成功")

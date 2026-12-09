# -*- coding: utf-8 -*-
"""每日自动选股（autosel）。

实现《每日自动选股流程设计》的 L0~L6 八层流水线：

    L0 快照冻结 → L1 状态识别 → L2 池清洗 → L2b 板块前置
    → L3 策略路由 → L4 五维打分 → L5 输出契约 → L6 回填校准

入口：
    from autosel import run
    run(trade_date="20261202")        # 指定交易日
    run()                             # 用面板最新交易日

命令行：
    python -m autosel --date 20261202
"""
from .runner import run  # noqa: F401

__all__ = ["run"]
__version__ = "1.0.0"

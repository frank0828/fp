# -*- coding: utf-8 -*-
"""复盘平台 · 策略服务（pyapi）

只出 JSON 的后端：选股、行情、预警与实时日线 API。

启动：在本目录的上一级目录执行  python -m pyapi
"""
import os
import sys

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION_ROOT = os.path.dirname(PLATFORM_ROOT)
EXTERNAL_DATA_ROOT = os.environ.get(
    'FUPAN_DATA_ROOT', os.path.join(os.path.dirname(MIGRATION_ROOT), 'data')
)

# 外部能力目录：一律 append，禁止 insert(0)，避免与 pyapi 自身的模块名互相遮蔽
_EXTERNAL = (MIGRATION_ROOT,)


def bootstrap():
    """把外部能力目录挂进 sys.path（幂等）。"""
    for p in _EXTERNAL:
        if p not in sys.path:
            sys.path.append(p)

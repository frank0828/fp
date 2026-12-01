# -*- coding: utf-8 -*-
"""
data_hub — A 股量化数据收集核心

设计分层（单向依赖，可独立测试与拓展）：
    sources    怎么取   —— 6 数据源分级封装 + 容错降级链
    collectors 取什么   —— 个股/分钟/指数/概念/行业/指标/实时
    features   算什么   —— 28 列 base（通达信口径）+ 8 列扩展
    storage    存哪里   —— 路径解析 + CSV/parquet 读写契约
    pipeline   何时编排 —— daily / weekly / full / 定时
    cli        怎么触发 —— 统一子命令入口

约束：
    - 兼容现有数据契约（路径/文件名/列名/接口）
    - 一律不复权；数据统一落 data/，可由 FUPAN_DATA_ROOT 指定
    - 股票代码 6 位补全
"""

__version__ = "1.0.0"

# 进程级网络修正：push2.eastmoney.com 走 IPv6 会被对端断连，且系统代理会把失败
# 包装成 ProxyError。导入 data_hub 即自动生效，可用 DATA_HUB_FORCE_IPV4=0 /
# DATA_HUB_USE_SYSTEM_PROXY=1 回退（详见 net_compat.py）。
from . import net_compat as _net_compat

_net_compat.install()

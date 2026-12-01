# -*- coding: utf-8 -*-
"""
build_features —— 下游兼容入口（★关键兼容层）。

旧 build_features.py 被下游以顶层模块方式导入。

本模块提供同名同签名入口，下游将导入目录指向 data_hub 即可复用。

因下游是以“顶层模块”方式导入（sys.path 指向 data_hub 目录），相对导入会失效，
故此处先把项目根自举进 sys.path，再用绝对导入复用 features 层实现。

对外暴露（与旧版一致）：
    compute_features(df_raw)  特征计算（默认含 8 扩展列；extended=False 则严格 33 列）
    FEATURE_COLS / RAW_COLS   base 列清单
    DATA_ROOT                 数据根目录下的 stock_data
    FEATURES_SUFFIX           _daily_features.parquet
    build_one / build_all / load_features / iter_stock_folders / find_folder_by_code
"""
from __future__ import annotations

import argparse
import os
import sys

# ---- 路径自举：确保 data_hub 包可被绝对导入（兼容“顶层模块”导入方式）----
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))       # .../data_hub
_PROJECT_ROOT = os.path.dirname(_THIS_DIR)                   # 程序包根目录
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from data_hub.config import FEATURES_SUFFIX                    # noqa: E402
from data_hub.features.indicators import FEATURE_COLS, RAW_COLS  # noqa: E402
from data_hub.features.extended import EXTENDED_COLS            # noqa: E402
from data_hub.features.builder import (                         # noqa: E402
    compute_features,
    build_one,
    build_all,
    load_features,
    OUTPUT_COLS,
    BASE_OUTPUT_COLS,
    DATA_ROOT,
)
from data_hub.storage.paths import iter_stock_folders as _iter_folders, find_folder_by_code  # noqa: E402


def iter_stock_folders(data_root=DATA_ROOT):
    """兼容旧 Interface 的 (code, folder)，内部三元组不向下游泄漏。"""
    for code, _name, folder in _iter_folders(data_root):
        yield code, folder

__all__ = [
    "compute_features", "FEATURE_COLS", "RAW_COLS", "EXTENDED_COLS",
    "DATA_ROOT", "FEATURES_SUFFIX", "OUTPUT_COLS", "BASE_OUTPUT_COLS",
    "build_one", "build_all", "load_features",
    "iter_stock_folders", "find_folder_by_code", "main",
]


def main():
    """实现旧 build_features CLI：--code / --all / --incremental / --force / --workers"""
    ap = argparse.ArgumentParser(description="data_hub 指标预计算：OHLCV -> parquet")
    ap.add_argument("--code", type=str, default=None, help="单只股票 6 位代码（示例: 000001）")
    ap.add_argument("--all", action="store_true", help="全量处理 data/stock_data 下所有股票")
    ap.add_argument("--incremental", action="store_true", help="只处理 CSV 新于 parquet 的股票")
    ap.add_argument("--force", action="store_true", help="强制重算，忽略已有 parquet")
    ap.add_argument("--workers", type=int, default=8, help="并发进程数（默认 8）")
    ap.add_argument("--no-extended", action="store_true",
                    help="只写 28 列 base（严格旧契约），不追加 8 扩展列")
    args = ap.parse_args()

    extended = not args.no_extended

    if args.code:
        folder = find_folder_by_code(args.code)
        if folder is None:
            print(f"[ERR] 找不到股票目录: {args.code}")
            sys.exit(1)
        print(build_one(folder, force=args.force, extended=extended))
        return

    if args.all or args.incremental:
        build_all(workers=args.workers, force=args.force,
                  incremental_only=args.incremental and not args.force,
                  extended=extended)
        return

    ap.print_help()


if __name__ == "__main__":
    main()

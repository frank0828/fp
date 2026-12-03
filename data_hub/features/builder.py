# -*- coding: utf-8 -*-
"""
特征构建器：把不复权日线 OHLCV 计算成 base(28) + extended(8) 特征并落盘 parquet。

职责：编排 indicators（base）与 extended（扩展）两层算法，通过 storage 层读写，
提供与旧 build_features 一致的 build_one / build_all / load_features 接口。

存储位置（与旧契约完全一致）：
    data/stock_data/{code}_{name}/日线/{code}_daily_features.parquet
"""
from __future__ import annotations

import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

import pandas as pd

from ..config import STOCK_DATA_ROOT, FEATURES_SUFFIX
from ..storage import paths as P
from ..storage import csv_io, parquet_io
from .indicators import compute_base_features, FEATURE_COLS, RAW_COLS
from .extended import compute_extended_features, EXTENDED_COLS

# parquet 输出列顺序：5 OHLCV + 28 base + 8 extended（决策：同文件追加列）
OUTPUT_COLS = RAW_COLS + FEATURE_COLS + EXTENDED_COLS
# 仅 base 时的列顺序（严格对齐旧 33 列契约）
BASE_OUTPUT_COLS = RAW_COLS + FEATURE_COLS

# 兼容别名：旧 build_features.DATA_ROOT
DATA_ROOT = STOCK_DATA_ROOT


def compute_features(df_raw: pd.DataFrame, extended: bool = True) -> pd.DataFrame:
    """输入 DatetimeIndex 的 OHLCV 帧，返回带全部特征列的 DataFrame。

    extended=True（默认）：OHLCV + 28 base + 8 extended（决策：30 列为准 + 补独有）
    extended=False：OHLCV + 28 base（严格实现旧 build_features.compute_features 输出）

    下游按列名取值，扩展列为纯增量，不影响 base 契约。
    """
    df = compute_base_features(df_raw)
    if extended:
        df = compute_extended_features(df)
    return df


def build_one(folder, force: bool = False, extended: bool = True) -> dict:
    """单股计算并写 parquet。返回 {'code','ok','skip','rows','elapsed'[,'err']}"""
    t0 = time.perf_counter()
    folder = Path(folder)
    csv_path = P.resolve_daily_csv(folder)
    if csv_path is None:
        # 目录存在但还没采集到日线（新股/退市/停牌未建档）：无数据可算，按跳过处理，
        # 不能算失败，否则少量脏目录会让整批构建中途失败。
        return {'code': folder.name, 'ok': True, 'skip': True, 'rows': 0,
                'elapsed': time.perf_counter() - t0, 'err': 'no_daily_csv'}

    code6 = P.normalize_code(csv_path.name.split('_')[0])
    pq_path = csv_path.parent / f'{code6}{FEATURES_SUFFIX}'

    # 增量判断：parquet 不旧于 csv 则跳过
    cols = OUTPUT_COLS if extended else BASE_OUTPUT_COLS
    if not force and parquet_io.is_fresh(pq_path, csv_path, cols):
        return {'code': code6, 'ok': True, 'skip': True, 'rows': 0,
                'elapsed': time.perf_counter() - t0}

    try:
        source_hash = csv_io.fingerprint(csv_path)
        df_raw = csv_io.load_ohlcv(csv_path)  # 仅 OHLCV，date 索引
        if df_raw.empty:
            return {'code': code6, 'ok': False, 'skip': False, 'rows': 0,
                    'elapsed': time.perf_counter() - t0, 'err': 'empty_csv'}
        df_feat = compute_features(df_raw, extended=extended)
        cols = OUTPUT_COLS if extended else BASE_OUTPUT_COLS
        n_cols = parquet_io.write_features(df_feat, pq_path, cols,
                                           source_path=csv_path, source_hash=source_hash)
        return {'code': code6, 'ok': True, 'skip': False, 'rows': len(df_feat),
                'cols': n_cols, 'elapsed': time.perf_counter() - t0}
    except Exception as e:
        return {'code': code6, 'ok': False, 'skip': False, 'rows': 0,
                'elapsed': time.perf_counter() - t0, 'err': str(e)[:200]}


def _worker(args):
    folder_str, force, extended = args
    return build_one(Path(folder_str), force=force, extended=extended)


def build_all(workers: int = 8, force: bool = False,
              incremental_only: bool = False, extended: bool = True,
              root=None, limit=None) -> dict:
    """批量处理 data/stock_data 下全部股票（多进程）"""
    folders = [folder for _, _, folder in P.iter_stock_folders(root or DATA_ROOT)]
    if limit is not None:
        folders = folders[:limit]
    total = len(folders)
    if total == 0:
        print('[WARN] 未在 data/stock_data 下发现任何股票目录')
        return {'total': 0, 'ok': 0, 'fail': 1, 'status': 'blocked', 'errors': ['no_targets']}

    mode = '增量' if (incremental_only or not force) else '强制全量'
    print(f'[INFO] 发现 {total} 只股票 | 并发 {workers} 进程 | 模式: {mode} | 扩展列: {extended}')
    t0 = time.perf_counter()
    tasks = [(str(f), force, extended) for f in folders]

    ok = skip = fail = 0
    last_log = time.perf_counter()
    errors = []

    with ProcessPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(_worker, t) for t in tasks]
        for i, fut in enumerate(as_completed(futures), 1):
            r = fut.result()
            if r.get('skip'):
                skip += 1
            elif r.get('ok'):
                ok += 1
            else:
                fail += 1
                if len(errors) < 20:
                    errors.append((r.get('code'), r.get('err')))
            now = time.perf_counter()
            if now - last_log > 2.0 or i == total:
                elapsed = now - t0
                rate = i / elapsed if elapsed > 0 else 0
                eta = (total - i) / rate if rate > 0 else 0
                print(f'  [{i}/{total}] 成功 {ok}  跳过 {skip}  失败 {fail}  '
                      f'速率 {rate:.1f} 股/秒  ETA {eta:.0f}s')
                last_log = now

    elapsed = time.perf_counter() - t0
    print(f'\n[DONE] 总耗时 {elapsed/60:.2f} 分钟 | 成功 {ok}  跳过 {skip}  失败 {fail}  总计 {total}')
    if errors:
        print('\n[FAIL 前 20 条错误示例]')
        for code, err in errors:
            print(f'  {code}  {err}')
    return {'total': total, 'ok': ok, 'skip': skip, 'fail': fail,
            'elapsed': elapsed, 'errors': errors}


def load_features(code: str, auto_build: bool = True,
                  extended: bool = True, root=None) -> Optional[pd.DataFrame]:
    """供下游/回测层直接调用：优先读 parquet；缺失且 auto_build 时现算并写缓存。

    返回 DataFrame（索引=date，列=OHLCV + 特征），找不到股票返回 None。
    与旧 build_features.load_features 行为一致（扩展列为增量）。
    """
    folder = P.find_folder_by_code(code, root=root or DATA_ROOT)
    if folder is None:
        return None
    csv_path = P.resolve_daily_csv(folder)
    code6 = P.normalize_code(code)
    pq_path = folder / P.PERIOD_FOLDER_MAP['daily'] / f'{code6}{FEATURES_SUFFIX}'

    cols = OUTPUT_COLS if extended else BASE_OUTPUT_COLS
    fresh = csv_path is not None and parquet_io.is_fresh(pq_path, csv_path, cols)
    df_pq = parquet_io.read_features(pq_path)
    if fresh and df_pq is not None:
        df_pq.attrs['quality'] = 'verified'
        return df_pq
    if not auto_build:
        if df_pq is not None:
            df_pq.attrs['quality'] = 'unverified_or_stale'
            df_pq.attrs['missing_columns'] = sorted(set(cols) - set(df_pq.columns))
        return df_pq
    if csv_path is None:
        return None
    result = build_one(folder, force=True, extended=extended)
    if not result['ok']:
        raise RuntimeError(result.get('err', '特征构建失败'))
    result_frame = parquet_io.read_features(pq_path)
    if result_frame is not None:
        result_frame.attrs['quality'] = 'verified'
    return result_frame

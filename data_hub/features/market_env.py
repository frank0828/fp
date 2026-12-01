# -*- coding: utf-8 -*-
"""市场环境标注。

基于沪深300 / 中证500周线的 MA10 与 MA30 生成四态 market_env，
按日期左连接写入个股周线 CSV。已有指标直接复用，缺失时按收盘价计算。
追加一列后为 40 列，仅在显式调用时追加 market_env。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Lock
from typing import List, Optional

import pandas as pd

from ..config import STOCK_DATA_ROOT, INDEX_DATA_ROOT
from ..storage import paths, csv_io

# 市场环境 4 态命名（按四态规则计算）
ENV_BULL_BULL = "\u6caa\u6df1300\u725b+\u4e2d\u8bc1500\u725b"
ENV_BULL_BEAR = "\u6caa\u6df1300\u725b+\u4e2d\u8bc1500\u718a"
ENV_BEAR_BULL = "\u6caa\u6df1300\u718a+\u4e2d\u8bc1500\u725b"
ENV_BEAR_BEAR = "\u6caa\u6df1300\u718a+\u4e2d\u8bc1500\u718a"

# 判牛熊所用指数：键 -> (short_name, index_name)（使用沪深300 / 中证500）
_ENV_INDEX = {
    "hs300": ("000300", "\u6caa\u6df1300"),
    "zz500": ("000905", "\u4e2d\u8bc1500"),
}
# 追加列名
MARKET_ENV_COL = "market_env"


def _load_index_ma(short_name: str, index_name: str, root=INDEX_DATA_ROOT) -> pd.DataFrame:
    """读单个指数周线 → [timestamps(datetime), MA10, MA30]。

    计算规则：MA10/MA30 列不存在才用 min_periods=1 重算；存在则直接复用（data_hub 为严格窗口 MA）。
    """
    csv_path = paths.index_csv(short_name, index_name, "weekly", root)
    if not Path(csv_path).exists():
        raise FileNotFoundError(f"\u6307\u6570\u5468\u7ebf\u4e0d\u5b58\u5728: {csv_path}")
    df = csv_io.read_kline_csv(csv_path, parse_date=False)
    if df is None or df.empty or "close" not in df.columns:
        raise ValueError(f"\u6307\u6570\u5468\u7ebf\u4e3a\u7a7a/\u65e0 close: {csv_path}")
    df = df.copy()
    df["timestamps"] = pd.to_datetime(df["timestamps"])
    df = df.sort_values("timestamps").reset_index(drop=True)
    if "MA10" not in df.columns:
        df["MA10"] = df["close"].rolling(window=10, min_periods=1).mean()
    if "MA30" not in df.columns:
        df["MA30"] = df["close"].rolling(window=30, min_periods=1).mean()
    return df[["timestamps", "MA10", "MA30"]]


def _classify(hs_bull, zz_bull) -> Optional[str]:
    """4 态牛熊判定（逐字按四态规则计算）。"""
    if pd.isna(hs_bull) or pd.isna(zz_bull):
        return None
    if hs_bull and zz_bull:
        return ENV_BULL_BULL
    if hs_bull and not zz_bull:
        return ENV_BULL_BEAR
    if (not hs_bull) and zz_bull:
        return ENV_BEAR_BULL
    return ENV_BEAR_BEAR


def load_market_env(verbose: bool = True, root=INDEX_DATA_ROOT) -> pd.DataFrame:
    """合成市场环境时间序列 [timestamps, market_env]（沪深300 × 中证500，4 态）。"""
    hs = _load_index_ma(*_ENV_INDEX["hs300"], root)
    zz = _load_index_ma(*_ENV_INDEX["zz500"], root)
    df_env = pd.merge(hs, zz, on="timestamps", suffixes=("_hs300", "_zz500"))
    hs_bull = df_env["MA10_hs300"] > df_env["MA30_hs300"]
    zz_bull = df_env["MA10_zz500"] > df_env["MA30_zz500"]
    df_env[MARKET_ENV_COL] = [_classify(h, z) for h, z in zip(hs_bull, zz_bull)]
    out = df_env[["timestamps", MARKET_ENV_COL]].copy()
    if verbose:
        print(f"\u2705 \u5e02\u573a\u73af\u5883\u5e8f\u5217\u5408\u6210: {len(out)} \u5468"
              f"\uff08{out['timestamps'].min().date()} ~ {out['timestamps'].max().date()}\uff09")
        vc = out[MARKET_ENV_COL].value_counts()
        for env, cnt in vc.items():
            print(f"   {env}: {cnt} \u5468 ({cnt / len(out) * 100:.1f}%)")
    return out


def annotate_one(
    code,
    name: Optional[str] = None,
    df_env: Optional[pd.DataFrame] = None,
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    index_root=INDEX_DATA_ROOT,
) -> dict:
    """为单只股票周线 CSV 追加/覆盖 market_env 列（就地写回，幂等）。

    :return: {ok, code, name, rows, annotated, skipped, message, csv_path}
    """
    code6 = paths.normalize_code(code)
    if name is None:
        from ..collectors import base as cbase
        name = cbase.resolve_name(code6, root, use_source=False)
    weekly = paths.kline_csv(code6, name, "weekly", root)
    res = {"ok": False, "code": code6, "name": name, "rows": 0,
           "annotated": 0, "skipped": False, "message": "", "csv_path": str(weekly)}

    if not Path(weekly).exists():
        res["skipped"] = True
        res["message"] = "\u65e0\u5468\u7ebf\u6587\u4ef6"
        return res

    if df_env is None:
        df_env = load_market_env(verbose=False, root=index_root)

    df = csv_io.read_kline_csv(weekly, parse_date=False)
    if df is None or df.empty or "timestamps" not in df.columns:
        res["skipped"] = True
        res["message"] = "\u5468\u7ebf\u4e3a\u7a7a/\u65e0 timestamps"
        return res

    # 幂等：先删已有 market_env（修正源脚本重复运行产生 market_env_x/_y 的缺陷）
    if MARKET_ENV_COL in df.columns:
        df = df.drop(columns=[MARKET_ENV_COL])

    df["_ts"] = pd.to_datetime(df["timestamps"], errors="coerce")
    env = df_env.copy()
    env["_ts"] = pd.to_datetime(env["timestamps"], errors="coerce")
    merged = pd.merge(df, env[["_ts", MARKET_ENV_COL]], on="_ts", how="left")
    merged = merged.drop(columns=["_ts"])

    annotated = int(merged[MARKET_ENV_COL].notna().sum())
    csv_io.write_kline_csv(merged, weekly, period="weekly")
    res.update(ok=True, rows=len(merged), annotated=annotated,
               message=f"\u6807\u6ce8 {annotated}/{len(merged)} \u884c")
    if verbose:
        print(f"  \u2705 [{code6} {name}] market_env {res['message']}")
    return res


def annotate_all(
    verbose: bool = True,
    root=STOCK_DATA_ROOT,
    index_root=INDEX_DATA_ROOT,
    workers: int = 8,
    limit: Optional[int] = None,
) -> dict:
    """遍历磁盘全部股票目录，为周线 CSV 标注 market_env（df_env 只算一次，全体复用）。

    :return: {total, success, skipped, fail, results}
    """
    df_env = load_market_env(verbose=verbose, root=index_root)
    folders = list(paths.iter_stock_folders(root))
    if limit:
        folders = folders[:limit]
    total = len(folders)
    if verbose:
        print(f"\u5f00\u59cb\u6807\u6ce8\u4e2a\u80a1\u5468\u7ebf\u5e02\u573a\u73af\u5883\uff1a{total} \u53ea | \u5e76\u53d1 {workers}")

    results: List[dict] = []
    lock = Lock()
    done = [0]

    def _task(code, name):
        try:
            r = annotate_one(code, name, df_env=df_env, verbose=False,
                             root=root, index_root=index_root)
        except Exception as e:
            r = {"ok": False, "code": code, "name": name, "skipped": False,
                 "message": f"\u5f02\u5e38: {str(e)[:60]}"}
        with lock:
            done[0] += 1
            if verbose and (done[0] % 200 == 0 or done[0] == total):
                print(f"  \u8fdb\u5ea6 {done[0]}/{total}")
        return r

    if workers and workers > 1 and total > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_task, c, n) for c, n, _f in folders]
            for f in as_completed(futures):
                results.append(f.result())
    else:
        for c, n, _f in folders:
            results.append(_task(c, n))

    success = sum(1 for x in results if x.get("ok"))
    skipped = sum(1 for x in results if x.get("skipped"))
    fail = total - success - skipped
    if verbose:
        print(f"\u5e02\u573a\u73af\u5883\u6807\u6ce8\u5b8c\u6210\uff1a\u6210\u529f {success} / \u8df3\u8fc7 {skipped}\uff08\u65e0\u5468\u7ebf\uff09/ \u5931\u8d25 {fail} / \u603b\u8ba1 {total}")
    return {"total": total, "success": success, "skipped": skipped, "fail": fail, "results": results}

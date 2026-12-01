"""
全量建库编排（冷启动 / 重建库）。

执行顺序：概念 → 构建股票宇宙 → 个股日/周/月线全历史 → 指数全历史
→ 行业 → 分红。数据源由 data_hub 统一管理。
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

from . import common
from ..config import (
    DATA_DIR,
    ENV_PATH,
    STOCK_DATA_ROOT,
    INDEX_DATA_ROOT,
    CONCEPT_DATA_ROOT,
    INDUSTRY_ROOT,
    THS_INDUSTRY_ROOT,
    CSV_ENCODING,
    DIVIDEND_DEFAULT_YEARS,
    BOOTSTRAP_STOCK_START,
)
from ..storage import paths


# ============================================================
# 前置检查
# ============================================================
def check_prerequisites(verbose: bool = True) -> bool:
    """前置检查（实现三变体的 check_prerequisites / ensure_dirs）。

    - token：env.get_tushare_token()，无则返回 False（中止，不静默降级）；
    - 目录：DATA_DIR + 各数据根 mkdir(parents, exist_ok)；
    - sw_industry_list.csv 缺失 → 仅警告（申万 K线/成分会被采集器诚实跳过，不中止）。
    """
    from ..sources import env
    if verbose:
        common.print_header("全量建库 · 前置检查", "=", 90)
    tok = env.get_tushare_token()
    if not tok:
        print(f"\u274c \u672a\u914d\u7f6e Tushare token\uff08.env={ENV_PATH}\uff09")
        return False
    if verbose:
        print(f"\u2705 Tushare token: {tok[:6]}\u2026")
    for d in (DATA_DIR, STOCK_DATA_ROOT, INDEX_DATA_ROOT,
              CONCEPT_DATA_ROOT, INDUSTRY_ROOT, THS_INDUSTRY_ROOT):
        Path(d).mkdir(parents=True, exist_ok=True)
    if verbose:
        print(f"\u2705 \u6570\u636e\u6839\u76ee\u5f55: {DATA_DIR}")
        sw_list = paths.sw_industry_list_csv(INDUSTRY_ROOT)
        if not sw_list.exists():
            print(f"\u26a0\ufe0f  \u7533\u4e07\u884c\u4e1a\u5217\u8868\u7f3a\u5931: {sw_list}")
            print("   \u2192 \u7533\u4e07 K\u7ebf/\u6210\u5206\u6b65\u9aa4\u5c06\u88ab\u8df3\u8fc7\uff08data_hub \u53ea\u8bfb\u8be5\u6587\u4ef6\uff0c\u4e0d\u751f\u6210\uff09")
    return True


# ============================================================
# 步骤 2：股票宇宙（data_hub 独缺的「建目录」能力）
# ============================================================
def _safe_name(name) -> str:
    """清洗股票名用于目录名，与既有 {code}_{name} 结构兼容。

    / \\ → _；删除 * ? " < > |。保证新建目录名与既有 {code}_{name} 结构兼容。
    """
    s = str(name)
    s = s.replace("/", "_").replace("\\", "_")
    for ch in ("*", "?", '"', "<", ">", "|"):
        s = s.replace(ch, "")
    return s


def build_universe(
    verbose: bool = True,
    limit: Optional[int] = None,
    root=STOCK_DATA_ROOT,
    concept_root=CONCEPT_DATA_ROOT,
) -> List[Tuple[str, str]]:
    """从概念成分股构建股票宇宙并建立缺失目录（实现 download_concepts_and_create_folders）。

    读 concept_data_new/constituents/*.csv 的 con_code/con_name → 唯一 {code6: name}；
    已有目录的股票复用其既有目录名（保证与磁盘 {code}_{name} 一致，绝不产生重复目录），
    新股用清洗后的 con_name 建 {code6}_{safe_name}/ + 日线/周线/月线 空目录。
    :param limit: 仅约束「新建目录」数量上限（None=不限；既有目录始终纳入返回值）
    返回 [(code6, name)] 全宇宙（既有 + 新建），供报告 / 测试断言。
    """
    cons_dir = paths.concept_constituents_dir(concept_root)
    universe: Dict[str, str] = {}
    if cons_dir.exists():
        frames: List[pd.DataFrame] = []
        for csv_path in sorted(cons_dir.glob("*.csv")):
            try:
                df = pd.read_csv(csv_path, dtype=str, encoding=CSV_ENCODING)
            except Exception:
                continue
            if "con_code" not in df.columns or "con_name" not in df.columns:
                continue
            frames.append(df[["con_code", "con_name"]])
        if frames:
            allc = pd.concat(frames, ignore_index=True)
            allc = allc.dropna(subset=["con_code", "con_name"])
            allc["con_code"] = allc["con_code"].str.strip()
            allc["con_name"] = allc["con_name"].str.strip()
            allc = allc[(allc["con_code"] != "") & (allc["con_name"] != "")]
            allc["code6"] = allc["con_code"].str.split(".").str[0].str.zfill(6)
            # 仅保留 A 股 6 位纯数字代码：同花顺概念成分股含美股（WHLR.O/PLTR.O 等 .O/.N/.A 后缀），
            # split+zfill 会产出 '00WHLR' 之类脏码（实测占唯一码 4007/9638），若不过滤会建出垃圾目录、
            # 且 collect_one 对美股码只拿到空数据。A 股代码恒为 6 位数字，此过滤不误伤任何 A 股。
            allc = allc[allc["code6"].str.fullmatch(r"\d{6}", na=False)]
            # 每码取首个非空名（sorted 文件序 drop_duplicates keep=first，等价 setdefault）
            allc = allc.drop_duplicates(subset=["code6"], keep="first")
            universe = dict(zip(allc["code6"], allc["con_name"]))
    if verbose:
        print(f"概念成分股去重得到股票宇宙: {len(universe)} 只")

    # 既有目录名优先（一致性）；新股建目录
    existing = {code: name for code, name, _f in paths.iter_stock_folders(root)}
    created = 0
    result: List[Tuple[str, str]] = []
    for code6, nm in sorted(universe.items()):
        if code6 in existing:
            result.append((code6, existing[code6]))
            continue
        if limit is not None and created >= limit:
            continue
        safe = _safe_name(nm)
        try:
            paths.stock_folder(code6, safe, root).mkdir(parents=True, exist_ok=True)
            for period in ("daily", "weekly", "monthly"):
                paths.period_dir(code6, safe, period, root).mkdir(parents=True, exist_ok=True)
            created += 1
            result.append((code6, safe))
        except Exception as e:
            if verbose:
                print(f"  \u26a0\ufe0f \u5efa\u76ee\u5f55\u5931\u8d25 {code6}_{safe}: {str(e)[:60]}")
    if verbose:
        print(f"\u2705 \u65b0\u5efa\u80a1\u7968\u76ee\u5f55 {created} \u4e2a\uff1b\u5b87\u5b99\u5408\u8ba1 {len(result)} \u53ea\uff08\u65e2\u6709 {len(existing)}\uff09")
    return result


# ============================================================
# 各步骤（无参可调用，交给 run_tasks）
# ============================================================
def _concept_step(verbose: bool = True) -> bool:
    """概念：列表 + 成分股 + K线（逐个：无本地文件走全量 CONCEPT_DEFAULT_START）。"""
    from ..collectors import concept
    concept.collect_concept_list(index_type="ALL", verbose=verbose)
    concept.collect_concept_constituents(verbose=verbose, workers=4)
    concept.collect_concept_kline(verbose=verbose)
    return True


def _stock_kline_full(
    verbose: bool = True,
    start_date: str = BOOTSTRAP_STOCK_START,
    limit: Optional[int] = None,
    root=STOCK_DATA_ROOT,
) -> bool:
    """个股日/周/月线全历史：遍历磁盘目录，逐周期 collect_one(start_date, incremental=False)。

    日线含 15 列契约 + 5 富化列（enrich）；周/月线只写 base7（策略指标由 features 层追加）。
    串行（与 collect_all 一致），全量建库本就耗时数小时，稳健优先于并发。
    """
    from ..collectors import stock_kline
    folders = list(paths.iter_stock_folders(root))
    if limit:
        folders = folders[:limit]
    total = len(folders)
    if verbose:
        print(f"\u4e2a\u80a1\u5168\u5386\u53f2 K \u7ebf\uff1a{total} \u53ea \u00d7 3 \u5468\u671f\uff08\u8d77\u70b9 {start_date}\uff09")
    for period in ("daily", "weekly", "monthly"):
        ok = 0
        for i, (code, name, _f) in enumerate(folders, 1):
            r = stock_kline.collect_one(code, name, period, start_date=start_date,
                                        end_date=None, incremental=False,
                                        enrich=(period == "daily"), verbose=False, root=root)
            if r.ok:
                ok += 1
            if verbose and (i % 200 == 0 or i == total):
                print(f"  {period}: {i}/{total} \u6210\u529f {ok}")
    return True


def _index_step(verbose: bool = True) -> bool:
    """指数全历史：collect_all_indices(period='all')，空文件自动走 INDEX_DEFAULT_START 全量。"""
    from ..collectors import index_data
    index_data.collect_all_indices(period="all", verbose=verbose, workers=6)
    return True


def _industry_step(verbose: bool = True) -> bool:
    """行业：申万（依赖只读 sw_industry_list.csv，缺失时采集器自身诚实报错）+ 同花顺 + 板块。"""
    from ..collectors import industry
    industry.collect_sw_constituents(verbose=verbose)
    industry.collect_sw_kline(level="all", verbose=verbose)
    industry.collect_ths_industry_summary(verbose=verbose)
    industry.collect_ths_industry_constituents(verbose=verbose)
    industry.collect_sector_boards(verbose=verbose)
    return True


def _dividend_step(verbose: bool = True, limit: Optional[int] = None) -> bool:
    """分红全历史：dividend.collect_all（近 DIVIDEND_DEFAULT_YEARS 年，遍历磁盘目录覆写）。"""
    from ..collectors import dividend
    dividend.collect_all(limit=limit, verbose=verbose, workers=4, delay=0.3,
                         years=DIVIDEND_DEFAULT_YEARS)
    return True


def bootstrap_tasks(
    verbose: bool = True,
    start_date: str = BOOTSTRAP_STOCK_START,
    limit: Optional[int] = None,
) -> list:
    """全量建库任务列表 [(名称, 无参可调用)]，交给 common.run_tasks 顺序执行。"""
    return [
        ("\u6982\u5ff5\uff08\u5217\u8868+\u6210\u5206\u80a1+K\u7ebf\uff09", lambda: _concept_step(verbose)),
        ("\u6784\u5efa\u80a1\u7968\u5b87\u5b99\uff08\u5efa\u76ee\u5f55\uff09",
         lambda: len(build_universe(verbose=verbose, limit=limit)) > 0),
        ("\u4e2a\u80a1\u65e5/\u5468/\u6708\u7ebf\uff08\u5168\u5386\u53f2\uff09",
         lambda: _stock_kline_full(verbose, start_date, limit)),
        ("\u6307\u6570\uff08\u5168\u5386\u53f2\uff09", lambda: _index_step(verbose)),
        ("\u884c\u4e1a\uff08\u7533\u4e07+\u540c\u82b1\u987a+\u677f\u5757\uff09", lambda: _industry_step(verbose)),
        ("\u5206\u7ea2\uff08\u5168\u5386\u53f2\uff09", lambda: _dividend_step(verbose, limit)),
    ]


def run_bootstrap(
    verbose: bool = True,
    yes: bool = False,
    start_date: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, bool]:
    """全量建库主入口，返回 {任务名: 是否成功}。

    :param yes: True 跳过交互确认（供 bat / 非交互环境）
    :param start_date: 个股全历史起点，缺省 BOOTSTRAP_STOCK_START（20100101）
    :param limit: 仅采前 N 只股票（测试用；None=全量）
    """
    common.print_header("\u5168\u91cf\u5efa\u5e93\u7f16\u6392\uff08\u51b7\u542f\u52a8 / \u91cd\u5efa\uff09", "#", 90)
    if not check_prerequisites(verbose):
        if verbose:
            print("\u274c \u524d\u7f6e\u68c0\u67e5\u672a\u901a\u8fc7\uff0c\u5df2\u4e2d\u6b62")
        return {}
    start_date = start_date or BOOTSTRAP_STOCK_START
    if not yes:
        print("\n\u5373\u5c06\u6267\u884c\uff1a\u6982\u5ff5 \u2192 \u5efa\u5b87\u5b99 \u2192 \u4e2a\u80a1\u5168\u5386\u53f2 \u2192 \u6307\u6570 \u2192 \u884c\u4e1a \u2192 \u5206\u7ea2")
        print(f"  \u4e2a\u80a1\u5168\u5386\u53f2\u8d77\u70b9: {start_date}")
        print(f"  \u80a1\u7968\u76ee\u5f55: {STOCK_DATA_ROOT}")
        print("\u26a0\ufe0f  \u9996\u6b21\u5168\u91cf\u53ef\u80fd\u8017\u65f6\u6570\u5c0f\u65f6\uff0c\u8bf7\u786e\u4fdd\u7f51\u7edc\u4e0e token \u7a33\u5b9a\u3002")
        try:
            choice = input("\u662f\u5426\u5f00\u59cb\uff1f(y/n): ").strip().lower()
        except EOFError:
            choice = "n"
        if choice != "y":
            print("\u5df2\u53d6\u6d88")
            return {}
    return common.run_tasks("\u5168\u91cf\u5efa\u5e93\u6d41\u7a0b",
                            bootstrap_tasks(verbose, start_date, limit),
                            verbose=verbose)

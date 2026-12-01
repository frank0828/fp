# -*- coding: utf-8 -*-
"""
统一路径解析：个股 K 线 / 特征 parquet / 每日指标的落盘位置。

唯一定义，消除旧代码 4 种路径风格混用。全部函数返回 pathlib.Path，
路径规则统一，保证下游兼容：

    data/stock_data/{code}_{name}/{日线|周线|月线|N分钟线}/{code}_{period}.csv
    data/stock_data/{code}_{name}/日线/{code}_daily_features.parquet
    data/stock_data/{code}_{name}/日线/{code}_daily_indicators.csv
"""
from __future__ import annotations

import re
from .. import securities
from pathlib import Path
from typing import Iterator, Optional, Tuple

from ..config import (
    STOCK_DATA_ROOT,
    PERIOD_FOLDER_MAP,
    FEATURES_SUFFIX,
    DAILY_INDICATORS_SUFFIX,
    INDEX_DATA_ROOT,
    CONCEPT_DATA_ROOT,
    INDUSTRY_ROOT,
    SW_INDUSTRY_SUBDIR,
    SW_INDUSTRY_LIST_FILE,
    REALTIME_OUT_SUBDIR,
    DIVIDEND_CSV_NAME,
)

# 目录名形如 "000001_平安银行"
FOLDER_RE = re.compile(r"^(\d{6})_(.+)$")


def normalize_code(code) -> str:
    """股票代码统一 6 位补全（规则 codename.md：000001 而非 1）"""
    return securities.normalize_code(code)


def stock_folder(code, name, root: Path = STOCK_DATA_ROOT) -> Path:
    """股票目录：{root}/{code}_{name}"""
    return Path(root) / f"{normalize_code(code)}_{name}"


def period_dir(code, name, period: str = "daily", root: Path = STOCK_DATA_ROOT) -> Path:
    """某周期子目录：{stock_folder}/{日线|周线|...}"""
    folder = PERIOD_FOLDER_MAP.get(period, period)
    return stock_folder(code, name, root) / folder


def kline_csv(code, name, period: str = "daily", root: Path = STOCK_DATA_ROOT) -> Path:
    """日/周/月线 CSV：{code}_{period}.csv（如 000001_daily.csv / 000001_weekly.csv / 000001_monthly.csv）
    ⚠️ 分钟线请用 minute_csv（文件名规则不同：{period}min/{prefix}{code}.csv）。"""
    return period_dir(code, name, period, root) / f"{normalize_code(code)}_{period}.csv"


def market_prefix(code) -> str:
    """沪深京市场前缀（股票市场前缀）：sh/sz/bj"""
    return securities.market_prefix(code)


def minute_dir(code, name, period: str = "5", root: Path = STOCK_DATA_ROOT) -> Path:
    """分钟目录：{stock_folder}/{period}min（如 .../000001_平安银行/5min）"""
    return period_dir(code, name, period, root)


def minute_csv(code, name, period: str = "5", root: Path = STOCK_DATA_ROOT) -> Path:
    """分钟 CSV：{period}min/{prefix}{code}.csv（如 5min/sz000001.csv）
    分钟文件命名契约（文件名带市场前缀，非 {code}_{period}.csv）。"""
    prefix = market_prefix(code)
    return period_dir(code, name, period, root) / f"{prefix}{normalize_code(code)}.csv"


def daily_csv(code, name, root: Path = STOCK_DATA_ROOT) -> Path:
    """日线主 CSV：{code}_daily.csv"""
    return kline_csv(code, name, "daily", root)


def features_parquet(code, name, root: Path = STOCK_DATA_ROOT) -> Path:
    """特征 parquet：{code}_daily_features.parquet（存于 日线 目录）"""
    return period_dir(code, name, "daily", root) / f"{normalize_code(code)}{FEATURES_SUFFIX}"


def daily_indicators_csv(code, name, root: Path = STOCK_DATA_ROOT) -> Path:
    """每日指标 CSV：{code}_daily_indicators.csv（存于 日线 目录）"""
    return period_dir(code, name, "daily", root) / f"{normalize_code(code)}{DAILY_INDICATORS_SUFFIX}"


def dividend_csv(code, name, root: Path = STOCK_DATA_ROOT) -> Path:
    """分红 CSV：{stock_folder}/dividend.csv（存于个股目录根部，非周期子目录）。

    实现 download_dividend_data.save_stock_dividend 的落盘位置（原脚本存纯 code 目录，
    data_hub 统一为 {code}_{name}；实证磁盘无历史 dividend.csv，路径切换无损）。
    """
    return stock_folder(code, name, root) / DIVIDEND_CSV_NAME


def realtime_synth_csv(code, name, root: Path = STOCK_DATA_ROOT) -> Path:
    """实时合成日线：{stock_folder}/日线_实时/{prefix}{code}_daily_rt.csv
    实时合成日线输出路径（文件名带市场前缀，与分钟线同风格）。"""
    prefix = market_prefix(code)
    return stock_folder(code, name, root) / REALTIME_OUT_SUBDIR / f"{prefix}{normalize_code(code)}_daily_rt.csv"


def iter_stock_folders(root: Path = STOCK_DATA_ROOT) -> Iterator[Tuple[str, str, Path]]:
    """生成器：(code, name, folder_path)，仅匹配 {6位数字}_{名称} 结构的目录"""
    root = Path(root)
    if not root.exists():
        return
    for p in sorted(root.iterdir()):
        if not p.is_dir():
            continue
        m = FOLDER_RE.match(p.name)
        if m:
            yield m.group(1), m.group(2), p


def find_folder_by_code(code, root: Path = STOCK_DATA_ROOT) -> Optional[Path]:
    """按 6 位代码查找股票目录，找不到返回 None"""
    code6 = normalize_code(code)
    for c, _name, folder in iter_stock_folders(root):
        if c == code6:
            return folder
    return None


def split_folder_name(folder_name: str) -> Optional[Tuple[str, str]]:
    """从目录名解析 (code, name)，不合法返回 None"""
    m = FOLDER_RE.match(folder_name)
    if m:
        return m.group(1), m.group(2)
    return None


def resolve_daily_csv(folder: Path) -> Optional[Path]:
    """在给定股票目录内定位 {code}_daily.csv（排除 _daily_indicators.csv）

    按目录解析日线文件：不依赖目录名解析，
    直接在 日线 子目录里 glob，容错目录名不规范的情况。
    """
    folder = Path(folder)
    daily_dir = folder / PERIOD_FOLDER_MAP["daily"]
    if not daily_dir.exists():
        return None
    for p in daily_dir.glob("*_daily.csv"):
        if p.name.endswith(DAILY_INDICATORS_SUFFIX):
            continue
        return p
    return None


# ============================================================
# 指数路径（实现 download_index_data：index_data/{short_name}_{name}/{周期}/）
# ============================================================
def index_dir(short_name, index_name, root: Path = INDEX_DATA_ROOT) -> Path:
    """指数目录：{root}/{short_name}_{index_name}（如 000300_沪深300）"""
    return Path(root) / f"{short_name}_{index_name}"


def index_csv(short_name, index_name, period: str = "daily", root: Path = INDEX_DATA_ROOT) -> Path:
    """指数 K 线 CSV：{short_name}_{name}/{日线|周线|月线}/{short_name}_{period}.csv"""
    folder = PERIOD_FOLDER_MAP.get(period, period)
    return index_dir(short_name, index_name, root) / folder / f"{short_name}_{period}.csv"


# ============================================================
# 概念路径（实现 batch_download_all_concepts：concept_data_new/）
# ============================================================
def concept_list_csv(root: Path = CONCEPT_DATA_ROOT) -> Path:
    """概念列表汇总：concept_data_new/concept_list.csv"""
    return Path(root) / "concept_list.csv"


def concept_kline_csv(safe_name, concept_code, root: Path = CONCEPT_DATA_ROOT) -> Path:
    """概念 K 线：concept_data_new/{safe_name}_{concept_code}_daily.csv"""
    return Path(root) / f"{safe_name}_{concept_code}_daily.csv"


def concept_constituents_csv(safe_name, concept_code, root: Path = CONCEPT_DATA_ROOT) -> Path:
    """概念成分股：concept_data_new/constituents/{safe_name}_{concept_code}_constituents.csv"""
    return Path(root) / "constituents" / f"{safe_name}_{concept_code}_constituents.csv"


def concept_constituents_dir(root: Path = CONCEPT_DATA_ROOT) -> Path:
    """概念成分股目录：concept_data_new/constituents"""
    return Path(root) / "constituents"


# ============================================================
# 行业路径（实现 update_sw_*：industry_data/sw_industry/）
# ============================================================
def sw_industry_dir(root: Path = INDUSTRY_ROOT) -> Path:
    """申万行业目录：industry_data/sw_industry"""
    return Path(root) / SW_INDUSTRY_SUBDIR


def sw_industry_list_csv(root: Path = INDUSTRY_ROOT) -> Path:
    """申万行业列表输入文件（只读）：industry_data/sw_industry/sw_industry_list.csv"""
    return sw_industry_dir(root) / SW_INDUSTRY_LIST_FILE


def sw_kline_csv(code_num, root: Path = INDUSTRY_ROOT) -> Path:
    """申万行业 K 线：industry_data/sw_industry/{code_num}_daily.csv"""
    return sw_industry_dir(root) / f"{code_num}_daily.csv"


def sw_constituents_csv(suffix: str = "all", root: Path = INDUSTRY_ROOT) -> Path:
    """申万成分：industry_data/sw_industry/sw_constituents_{all|L1|L2|L3}.csv"""
    return sw_industry_dir(root) / f"sw_constituents_{suffix}.csv"

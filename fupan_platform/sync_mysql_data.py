import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from filelock import FileLock, Timeout
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
PACKAGE_ROOT = HERE.parent
sys.path.append(str(PACKAGE_ROOT))

from pyapi import db  # noqa: E402

BUILDER_VERSION = 1
INDEX_NAMES = {
    "000001.SH": ("000001", "上证指数"),
    "000300.SH": ("000300", "沪深300"),
    "000905.SH": ("000905", "中证500"),
    "000852.SH": ("000852", "中证1000"),
    "399001.SZ": ("399001", "深证成指"),
    "399006.SZ": ("399006", "创业板指"),
}
SW_MAP_DATE = "20260319"
# 退出码：3 表示每日更新正在跑、拿不到锁；启动脚本据此给出可操作的提示。
LOCK_BUSY_EXIT = 3
MYSQL_DISABLED_EXIT = 4

# ---- 增量 / 全量混合同步 ----
# 交易日只导出游标之后新增/变化的数据，周末与节假日全量重导做兜底修复。
# 实测远程 MariaDB 行传输约 800 行/秒，每天全量重拉历史几百万行要 2 小时以上。
CURSOR_NAME = "fupan_sync_cursor.json"
CURSOR_VERSION = 1
# 周线/月线的当期 K 线每天都会被改写（trade_date 是周期末交易日，可能晚于今天），
# 所以各周期都往前多取几天覆盖最近一根 K 线的修订。
DELTA_MARGIN_DAYS = {"daily": 1, "weekly": 10, "monthly": 10, "sector": 1}
# 距上次同步太久说明中间漏跑过多天，改走全量兜底
MAX_DELTA_GAP_DAYS = 45
# 同花顺成分股变化板块占比超过该阈值时改为全量重写
THS_MEMBER_CHANGE_THRESHOLD = 0.3
CSV_WORKERS = max(1, min(8, os.cpu_count() or 1))
STOCK_COLUMNS = [
    "timestamps", "open", "high", "low", "close", "volume", "amount",
    "pre_close", "change", "pct_chg",
]
INDEX_COLUMNS = [
    "timestamps", "open", "high", "low", "close", "pre_close",
    "change", "pct_chg", "volume", "amount",
]
THS_SECTOR_COLUMNS = [
    "trade_time", "open", "high", "low", "close", "volume", "amount",
    "pre_close", "avg_price", "change", "pct_change", "turnover_rate",
]
SW_SECTOR_COLUMNS = ["trade_date", "close", "amount"]
THS_MEMBER_COLUMNS = ["ts_code", "con_code", "con_name"]
SW_MEMBER_COLUMNS = ["level", "index_code", "industry_name", "con_code", "con_name", "in_date", "out_date"]


def chunks(values, size=200):
    values = list(values)
    for start in range(0, len(values), size):
        yield values[start:start + size]


def safe_name(value):
    return re.sub(r'[\\/:*?"<>|]', "_", str(value or "")).strip() or "未知"


def data_root() -> Path:
    return Path(os.environ.get("FUPAN_DATA_ROOT", str(PACKAGE_ROOT.parent / "data"))).resolve()


def replace_with_retry(temp: Path, target: Path, attempts: int = 6):
    """Windows 上目标 CSV 可能被杀毒/门户短暂占用，os.replace 抛 WinError 32/5，稍等重试。"""
    for attempt in range(attempts):
        try:
            os.replace(temp, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.15 * (attempt + 1))


def write_csv(df: pd.DataFrame, path: Path, columns=None, date_formats=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    if columns is not None:
        out = out.reindex(columns=columns)
    for column, fmt in (date_formats or {}).items():
        if column in out.columns:
            out[column] = pd.to_datetime(out[column], errors="coerce").dt.strftime(fmt)
    # 临时文件名带进程号：进程池并行时即使两路偶发写到同一目标，也不会抢同一个 .tmp
    temp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    out.to_csv(temp, index=False, encoding="utf-8-sig")
    replace_with_retry(temp, path)


def stock_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df.rename(columns={"trade_date": "timestamps"}).copy()
    out["timestamps"] = pd.to_datetime(out["timestamps"], errors="coerce").dt.strftime("%Y-%m-%d")
    return out.sort_values("timestamps")


def parse_day(value):
    if not value:
        return None
    ts = pd.to_datetime(value, errors="coerce")
    return None if pd.isna(ts) else ts.date()


def shift_day(day: date, days: int) -> str:
    return (day - timedelta(days=days)).strftime("%Y%m%d")


def cursor_path(root: Path) -> Path:
    return root / "_meta" / CURSOR_NAME


def load_cursor(root: Path) -> dict:
    path = cursor_path(root)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_cursor(root: Path, cursor: dict):
    path = cursor_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(cursor, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def is_trading_day(day: date) -> bool:
    """按交易日历判断是否开市（比星期几更准，覆盖节假日、调休）。"""
    df = db.query_df(
        "SELECT is_open FROM trade_calendar WHERE exchange=%s AND cal_date=%s",
        ("SSE", day),
    )
    if df.empty:
        return False
    value = pd.to_numeric(df.iloc[0]["is_open"], errors="coerce")
    return bool(pd.notna(value) and int(value) == 1)


def local_stock_file_count(root: Path) -> int:
    stock_root = root / "stock_data"
    if not stock_root.exists():
        return 0
    return sum(1 for _ in stock_root.glob("*/*/*_daily.csv"))


def can_incremental(root: Path, cursor: dict, health: dict):
    """判断游标与本地数据是否足以支撑增量导出，返回 (是否可用, 原因)。"""
    if not cursor:
        return False, "没有增量游标（首次同步），执行全量"
    if int(cursor.get("builder_version") or 0) != BUILDER_VERSION:
        return False, "构建版本已变化，执行全量"
    if int(cursor.get("limit") or 0) != 0:
        return False, "游标来自 --limit 测试，执行全量"
    dates = cursor.get("dates") or {}
    required = ("stock_daily", "stock_weekly", "stock_monthly", "sector_ths", "sector_sw")
    missing = [key for key in required if parse_day(dates.get(key)) is None]
    if missing:
        return False, "游标缺少日期（%s），执行全量" % ", ".join(missing)
    expected_files = int(cursor.get("stock_files") or 0)
    actual_files = local_stock_file_count(root)
    if expected_files <= 0 or actual_files < expected_files * 0.95:
        return False, "本地行情 CSV 数量异常（%d/%d），执行全量" % (actual_files, expected_files)
    db_daily = parse_day(health.get("stock_last_date"))
    cur_daily = parse_day(dates["stock_daily"])
    if db_daily is None or cur_daily is None or db_daily < cur_daily:
        return False, "数据库最新交易日（%s）早于本地游标（%s），执行全量" % (
            health.get("stock_last_date"), dates["stock_daily"]
        )
    gap = (db_daily - cur_daily).days
    if gap > MAX_DELTA_GAP_DAYS:
        return False, "距上次同步已 %d 天（超过 %d 天），执行全量兜底" % (gap, MAX_DELTA_GAP_DAYS)
    db_sector = parse_day(health.get("sector_last_date"))
    cur_sector = parse_day(dates["sector_ths"])
    if db_sector is not None and cur_sector is not None and db_sector < cur_sector:
        return False, "数据库板块日线早于本地游标，执行全量"
    return True, "自 %s 起增量（库内最新 %s）" % (dates["stock_daily"], health.get("stock_last_date"))


def resolve_mode(args, root: Path, cursor: dict, health: dict):
    """「交易日增量 + 周末/节假日全量」模式决策，返回 (mode, 原因)。"""
    if args.limit:
        return "full", "带 --limit 的测试运行强制全量"
    if args.mode == "full":
        return "full", "命令行指定 --mode full"
    if args.mode == "incremental":
        ok, reason = can_incremental(root, cursor, health)
        return ("incremental", reason) if ok else ("full", reason)
    if not is_trading_day(date.today()):
        return "full", "今天非交易日（周末/节假日），执行全量兜底"
    ok, reason = can_incremental(root, cursor, health)
    return ("incremental", reason) if ok else ("full", reason)


def merge_csv_file(path: Path, incoming: pd.DataFrame, columns, key: str, date_format: str, keep_existing: bool = True):
    """把新增行合并进已有 CSV：按 key 去重保留新值并升序排列，写临时文件后原子替换。"""
    out = incoming.copy()
    if keep_existing and path.exists():
        try:
            existing = pd.read_csv(path, encoding="utf-8-sig", dtype={key: str})
        except pd.errors.EmptyDataError:
            existing = None
        if existing is not None and not existing.empty:
            out = pd.concat([existing, out], ignore_index=True)
    if key in out.columns:
        out[key] = pd.to_datetime(out[key], errors="coerce").dt.strftime(date_format)
        out = out.dropna(subset=[key]).drop_duplicates(key, keep="last").sort_values(key)
    write_csv(out, path, columns=columns)


def merge_csv_job(job):
    """进程池任务入口（顶层函数，Windows spawn 才能 pickle）。"""
    path_str, incoming, columns, key, date_format, keep_existing = job
    try:
        merge_csv_file(Path(path_str), incoming, columns, key, date_format, keep_existing)
    except Exception as exc:  # noqa: BLE001
        return "%s: %s: %s" % (path_str, type(exc).__name__, exc)
    return None


def run_merge_jobs(jobs, label: str, workers: int = 1) -> int:
    if not jobs:
        return 0
    errors = []
    if workers > 1 and len(jobs) > 8:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for err in pool.map(merge_csv_job, jobs, chunksize=16):
                if err:
                    errors.append(err)
    else:
        for job in jobs:
            err = merge_csv_job(job)
            if err:
                errors.append(err)
    if errors:
        raise RuntimeError("%s 写入失败 %d 个：%s" % (label, len(errors), "; ".join(errors[:5])))
    return len(jobs)


def stock_file_path(stock_root: Path, code: str, name: str, period: str, folder: str) -> Path:
    short = code.split(".")[0]
    return stock_root / ("%s_%s" % (short, safe_name(name))) / folder / ("%s_%s.csv" % (short, period))


def stock_merge_job(path: Path, group: pd.DataFrame, keep_existing: bool):
    return (str(path), group.copy(), STOCK_COLUMNS, "timestamps", "%Y-%m-%d", keep_existing)


def group_stock_frames(stock_root: Path, security: dict[str, str], df: pd.DataFrame, period: str, folder: str):
    """按输出文件路径归并行情。库内同一短码可能并存多个交易所后缀（如 900936.BJ/.SH/.SZ），
    它们会落到同一个 CSV；必须合并成一个任务，否则并行写同一文件会抢 .tmp 互相踩踏。"""
    grouped: dict[Path, list] = {}
    for code, group in df.groupby("ts_code", sort=False):
        name = security.get(code, code.split(".")[0])
        path = stock_file_path(stock_root, code, name, period, folder)
        grouped.setdefault(path, []).append((code, group))
    out = []
    for path, items in grouped.items():
        codes = [code for code, _ in items]
        if len(items) == 1:
            data = items[0][1]
        else:
            data = pd.concat([group for _, group in items], ignore_index=True)
            if "timestamps" in data.columns:
                data = data.drop_duplicates("timestamps", keep="last").sort_values("timestamps")
        out.append((path, data, codes))
    return out


def export_stocks(root: Path, security: dict[str, str], limit: int = 0, skip_periods=(), starts=None, workers: int = 1):
    stock_root = root / "stock_data"
    periods = (
        ("stock_daily", "daily", "日线"),
        ("stock_weekly", "weekly", "周线"),
        ("stock_monthly", "monthly", "月线"),
    )
    starts = starts or {}
    for table, period, folder in periods:
        if period in skip_periods:
            continue
        start = starts.get(period)
        if start:
            export_stock_delta(root, table, period, folder, security, start, workers)
            continue
        codes_df = db.query_df("SELECT DISTINCT ts_code FROM `%s` ORDER BY ts_code" % table)
        codes = codes_df["ts_code"].tolist() if not codes_df.empty else []
        if limit:
            codes = codes[:limit]
        total = 0
        for part_no, code_chunk in enumerate(chunks(codes), 1):
            df = stock_frame(db.read_kline(table, code_chunk))
            jobs = [
                stock_merge_job(path, data, keep_existing=False)
                for path, data, _ in group_stock_frames(stock_root, security, df, period, folder)
            ]
            total += run_merge_jobs(jobs, table, workers)
            print("[%s] %d/%d codes, %d files" % (table, part_no, (len(codes) + 199) // 200, total), flush=True)


def export_stock_delta(root: Path, table: str, period: str, folder: str, security: dict[str, str], start: str, workers: int = 1):
    """只拉 start 之后的新数据并合并进已有 CSV；本地缺文件的代码按全量历史补齐。"""
    stock_root = root / "stock_data"
    began = time.monotonic()
    df = stock_frame(db.read_kline(table, start_date=start))
    if df.empty:
        print("[%s] 增量（自 %s）无新数据" % (table, start), flush=True)
        return 0
    jobs = []
    missing_codes = []
    for path, data, codes in group_stock_frames(stock_root, security, df, period, folder):
        if path.exists():
            jobs.append(stock_merge_job(path, data, keep_existing=True))
        else:
            missing_codes.extend(codes)
    written = run_merge_jobs(jobs, table, workers)
    if missing_codes:
        for code_chunk in chunks(missing_codes, 200):
            hist = stock_frame(db.read_kline(table, code_chunk))
            hist_jobs = [
                stock_merge_job(path, data, keep_existing=False)
                for path, data, _ in group_stock_frames(stock_root, security, hist, period, folder)
            ]
            written += run_merge_jobs(hist_jobs, table, workers)
    print("[%s] 增量导出：%d 行 / %d 文件（自 %s，含补齐 %d 只），耗时 %.1fs" % (
        table, len(df), written, start, len(missing_codes), time.monotonic() - began), flush=True)
    return written


def export_indices(root: Path):
    index_root = root / "index_data"
    periods = (
        ("index_daily", "daily", "日线"),
        ("index_weekly", "weekly", "周线"),
        ("index_monthly", "monthly", "月线"),
    )
    for table, period, folder in periods:
        codes = list(INDEX_NAMES)
        for code_chunk in chunks(codes, 20):
            df = stock_frame(db.read_kline(table, code_chunk))
            for code, group in df.groupby("ts_code", sort=False):
                short, name = INDEX_NAMES[code]
                columns = [
                    "timestamps", "open", "high", "low", "close", "pre_close",
                    "change", "pct_chg", "volume", "amount",
                ]
                write_csv(
                    group,
                    index_root / ("%s_%s" % (short, name)) / folder / ("%s_%s.csv" % (short, period)),
                    columns=columns,
                )
        print("[%s] %d indices" % (table, len(codes)), flush=True)


def sector_daily_path(root: Path, source: str, code: str, name: str) -> Path:
    if source == "sw":
        return root / "industry_data" / "sw_industry" / ("%s_daily.csv" % code.split(".")[0])
    return root / "ths_industry_data" / ("%s_%s_daily.csv" % (safe_name(name), code))


def sector_frame(group: pd.DataFrame, source: str) -> pd.DataFrame:
    if source == "sw":
        out = group[["trade_date", "close", "amount"]].copy()
        out["trade_date"] = pd.to_datetime(out["trade_date"], errors="coerce").dt.strftime("%Y%m%d")
        return out
    out = group.rename(columns={"trade_date": "trade_time"})[THS_SECTOR_COLUMNS].copy()
    out["trade_time"] = pd.to_datetime(out["trade_time"], errors="coerce").dt.strftime("%Y-%m-%d")
    return out


def sector_merge_job(path: Path, group: pd.DataFrame, source: str, keep_existing: bool):
    key = "trade_date" if source == "sw" else "trade_time"
    date_format = "%Y%m%d" if source == "sw" else "%Y-%m-%d"
    columns = SW_SECTOR_COLUMNS if source == "sw" else THS_SECTOR_COLUMNS
    return (str(path), sector_frame(group, source), columns, key, date_format, keep_existing)


def export_sectors(root: Path, limit: int = 0, starts=None, workers: int = 1) -> dict:
    """导出板块清单与板块日线，返回 {source: 最新交易日}。"""
    catalog = db.read_sectors()
    if catalog.empty:
        raise RuntimeError("MariaDB sector 表为空")
    if limit:
        catalog = pd.concat([
            catalog[catalog["source"] == "ths"].head(limit),
            catalog[catalog["source"] == "sw"].head(limit),
        ], ignore_index=True)
    sector_names = {row.ts_code: row.name for row in catalog.itertuples()}
    concept_root = root / "concept_data_new"
    sw_root = root / "industry_data" / "sw_industry"

    ths_catalog = catalog[catalog["source"] == "ths"].copy()
    sw_catalog = catalog[catalog["source"] == "sw"].copy()
    if not ths_catalog.empty:
        ths_out = ths_catalog.rename(columns={"ts_code": "ts_code", "name": "name", "member_count": "count"})
        ths_out["exchange"] = ths_out["exchange"].fillna("")
        ths_out["list_date"] = pd.to_datetime(ths_out["list_date"], errors="coerce").dt.strftime("%Y%m%d").fillna("")
        ths_out["type"] = ths_out["sector_type"].fillna("")
        ths_out["index_type"] = ""
        write_csv(
            ths_out,
            concept_root / "concept_list.csv",
            columns=["ts_code", "name", "count", "exchange", "list_date", "type", "index_type"],
        )
    if not sw_catalog.empty:
        sw_out = sw_catalog.rename(columns={"ts_code": "index_code", "name": "industry_name"})
        write_csv(
            sw_out,
            sw_root / "sw_industry_list.csv",
            columns=["index_code", "industry_name", "level", "parent_code"],
        )
        for level in ("L1", "L2", "L3"):
            level_df = sw_out[sw_out["level"] == level]
            write_csv(
                level_df,
                root / "industry_data" / ("sw_industry_%s_%s.csv" % (level, SW_MAP_DATE)),
                columns=["index_code", "industry_name", "level"],
            )

    maxima = {}
    starts = starts or {}
    for source in ("ths", "sw"):
        source_codes = catalog.loc[catalog["source"] == source, "ts_code"].tolist()
        start = starts.get(source)
        if start:
            maxima[source] = export_sector_delta(root, source, sector_names, start, workers)
            continue
        latest = None
        for code_chunk in chunks(source_codes, 200):
            df = db.read_sector_daily(code_chunk, source=source)
            if not df.empty:
                chunk_max = pd.Timestamp(df["trade_date"].max())
                if pd.notna(chunk_max) and (latest is None or chunk_max > latest):
                    latest = chunk_max
            jobs = []
            for code, group in df.groupby("ts_code", sort=False):
                path = sector_daily_path(root, source, code, sector_names.get(code, code))
                jobs.append(sector_merge_job(path, group, source, keep_existing=False))
            run_merge_jobs(jobs, "sector_daily:%s" % source, workers)
        maxima[source] = latest.strftime("%Y-%m-%d") if latest is not None else None
        print("[sector_daily:%s] %d codes" % (source, len(source_codes)), flush=True)
    return maxima


def export_sector_delta(root: Path, source: str, sector_names: dict, start: str, workers: int = 1):
    """只拉 start 之后的板块日线并合并；本地缺文件的板块按全量历史补齐。返回最新交易日。"""
    began = time.monotonic()
    df = db.read_sector_daily(source=source, start_date=start)
    if df.empty:
        print("[sector_daily:%s] 增量（自 %s）无新数据" % (source, start), flush=True)
        return None
    latest = pd.Timestamp(df["trade_date"].max())
    jobs = []
    missing_codes = []
    for code, group in df.groupby("ts_code", sort=False):
        path = sector_daily_path(root, source, code, sector_names.get(code, code))
        if path.exists():
            jobs.append(sector_merge_job(path, group, source, keep_existing=True))
        else:
            missing_codes.append(code)
    written = run_merge_jobs(jobs, "sector_daily:%s" % source, workers)
    if missing_codes:
        for code_chunk in chunks(missing_codes, 200):
            hist = db.read_sector_daily(code_chunk, source=source)
            hist_jobs = []
            for code, group in hist.groupby("ts_code", sort=False):
                path = sector_daily_path(root, source, code, sector_names.get(code, code))
                hist_jobs.append(sector_merge_job(path, group, source, keep_existing=False))
            written += run_merge_jobs(hist_jobs, "sector_daily:%s" % source, workers)
    print("[sector_daily:%s] 增量导出：%d 行 / %d 文件（自 %s，含补齐 %d 个板块），耗时 %.1fs" % (
        source, len(df), written, start, len(missing_codes), time.monotonic() - began), flush=True)
    return latest.strftime("%Y-%m-%d")


def write_ths_member_files(ths: pd.DataFrame, names: dict, concept_dir: Path) -> int:
    count = 0
    for sector_code, group in ths.groupby("sector_code", sort=False):
        name = safe_name(names.get(sector_code, sector_code))
        out = group.rename(columns={"member_name": "con_name"})
        out["con_code"] = out["ts_code"]
        write_csv(
            out,
            concept_dir / ("%s_%s_constituents.csv" % (name, sector_code)),
            columns=THS_MEMBER_COLUMNS,
        )
        count += 1
    print("[ths_member] %d sectors" % count, flush=True)
    return count


def write_sw_member_files(root: Path, sw: pd.DataFrame, names: dict, sw_dir: Path):
    if sw.empty:
        return
    sw = sw.copy()
    sw["index_code"] = sw["sector_code"]
    sw["industry_name"] = sw["sector_code"].map(names).fillna(sw["sector_code"])
    sw["con_code"] = sw["ts_code"]
    sw["con_name"] = sw["member_name"]
    write_csv(sw, sw_dir / "sw_constituents_all.csv", columns=SW_MEMBER_COLUMNS)
    for level in ("L1", "L2", "L3"):
        write_csv(
            sw[sw["level"] == level],
            sw_dir / ("sw_constituents_%s.csv" % level),
            columns=SW_MEMBER_COLUMNS,
        )
    l1 = sw[sw["level"] == "L1"].drop_duplicates("ts_code", keep="first")
    industry_map = pd.DataFrame({
        "代码": l1["ts_code"].str.split(".").str[0],
        "行业名称": l1["industry_name"],
    })
    write_csv(
        industry_map,
        root / "industry_data" / ("股票所属行业_%s.csv" % SW_MAP_DATE),
        columns=["代码", "行业名称"],
    )
    print("[sw_member] %d rows" % len(sw), flush=True)


def latest_member_snapshots() -> dict:
    df = db.query_df(
        "SELECT "
        "(SELECT MAX(snapshot_date) FROM sector_member WHERE source='ths') AS ths, "
        "(SELECT MAX(snapshot_date) FROM sector_member WHERE source='sw') AS sw"
    )
    out = {}
    if df.empty:
        return out
    row = df.iloc[0]
    for source in ("ths", "sw"):
        value = row[source]
        out[source] = None if pd.isna(value) else pd.Timestamp(value).date()
    return out


def ths_member_sigs(snapshot: date) -> dict:
    """服务端聚合算出每个同花顺板块的成分股指纹：指纹没变的板块不必重拉成员。"""
    conn = db.connection()
    with conn.cursor() as cur:
        cur.execute("SET SESSION group_concat_max_len = 1048576")
    df = db.query_df(
        "SELECT sector_code, MD5(GROUP_CONCAT(ts_code ORDER BY ts_code SEPARATOR ',')) AS sig "
        "FROM sector_member WHERE source='ths' AND snapshot_date=%s GROUP BY sector_code",
        (snapshot.strftime("%Y%m%d"),),
    )
    sigs = {}
    for row in df.itertuples():
        sig = row.sig
        if isinstance(sig, (bytes, bytearray)):
            sig = sig.decode("utf-8", "ignore")
        sigs[str(row.sector_code)] = str(sig)
    return sigs


def export_members(root: Path, limit: int = 0, incremental: bool = False, previous_sigs=None, snapshots=None):
    catalog = db.read_sectors()
    names = {row.ts_code: row.name for row in catalog.itertuples()}
    concept_dir = root / "concept_data_new" / "constituents"
    sw_dir = root / "industry_data" / "sw_industry"
    snapshots = snapshots or latest_member_snapshots()
    ths_snapshot = snapshots.get("ths")

    if incremental and not limit and ths_snapshot is not None:
        sigs = ths_member_sigs(ths_snapshot)
        old_sigs = previous_sigs or {}
        changed = []
        for code, sig in sigs.items():
            path = concept_dir / ("%s_%s_constituents.csv" % (safe_name(names.get(code, code)), code))
            if old_sigs.get(code) != sig or not path.exists():
                changed.append(code)
        if sigs and len(changed) <= int(len(sigs) * THS_MEMBER_CHANGE_THRESHOLD):
            print("[ths_member] 增量刷新：%d/%d 个板块成分有变化" % (len(changed), len(sigs)), flush=True)
            if changed:
                ths = db.read_sector_members(sector_codes=changed, source="ths", snapshot_date=ths_snapshot)
                write_ths_member_files(ths, names, concept_dir)
            # 申万成员总量小（约 1.7 万行），且要拼多份汇总文件，直接整份刷新
            sw = db.read_sector_members(source="sw")
            if sw.empty:
                raise RuntimeError("MariaDB sector_member 表为空")
            write_sw_member_files(root, sw, names, sw_dir)
            return sigs
        print("[ths_member] 变化板块占比过高（%d/%d），改为全量刷新" % (len(changed), len(sigs)), flush=True)

    if limit:
        keep = []
        for source in ("ths", "sw"):
            keep.extend(catalog.loc[catalog["source"] == source, "ts_code"].head(limit))
        members = db.read_sector_members(sector_codes=keep)
    else:
        members = db.read_sector_members()
    if members.empty:
        raise RuntimeError("MariaDB sector_member 表为空")
    ths = members[members["source"] == "ths"].copy()
    write_ths_member_files(ths, names, concept_dir)
    sw = members[members["source"] == "sw"].copy()
    write_sw_member_files(root, sw, names, sw_dir)
    return ths_member_sigs(ths_snapshot) if ths_snapshot is not None and not limit else {}


def run_builder(script: str, args, env):
    command = [sys.executable, str(HERE / "jrsds_xuangu" / script)] + list(args)
    print("[build] %s %s" % (script, " ".join(args)), flush=True)
    subprocess.run(command, cwd=str(HERE / "jrsds_xuangu"), env=env, check=True)


# 允许少量个股因脏数据/空 CSV 失败，超过阈值才中断整轮构建
BUILD_FAIL_TOLERANCE = 0.01
BUILD_FAIL_MIN = 20


def check_build_fail(name, result, total):
    """个股级失败不直接中断整轮构建，否则少数脏数据会让面板/快照/推荐全部停更。"""
    fail = int(result.get("fail") or 0)
    if not fail:
        return 0
    total = int(total or 0) or fail
    detail = "; ".join("%s(%s)" % (code, err) for code, err in (result.get("errors") or [])[:10])
    limit = max(BUILD_FAIL_MIN, int(total * BUILD_FAIL_TOLERANCE))
    if fail > limit:
        raise RuntimeError(
            "%s失败 %d/%d 只，超过容错阈值 %d：%s" % (name, fail, total, limit, detail)
        )
    print("[WARN] %s有 %d/%d 只失败（阈值 %d），已跳过并继续构建：%s" % (name, fail, total, limit, detail), flush=True)
    return fail


def build_artifacts(root: Path, years: float, limit: int):
    os.environ["FUPAN_DATA_ROOT"] = str(root)
    env = os.environ.copy()
    env["FUPAN_DATA_ROOT"] = str(root)
    env["PYTHONUTF8"] = "1"

    from data_hub.collectors.stock_kline import enrich_daily_all  # noqa: E402
    from data_hub.features.builder import build_all  # noqa: E402

    stock_root = str(root / "stock_data")
    enrich_result = enrich_daily_all(root=stock_root, workers=8, verbose=True)
    feature_result = build_all(root=stock_root, workers=8, force=False)
    total = int(feature_result.get("total") or 0)
    check_build_fail("日线增强", enrich_result, total)
    check_build_fail("特征计算", feature_result, total)

    panel_args = ["--root", str(root), "--years", str(years)]
    if limit:
        panel_args += ["--limit", str(limit)]
    run_builder("jrsds_build_panel.py", panel_args, env)
    run_builder(
        "jrsds_build_snapshot.py",
        ["--root", str(root), "--out", str(HERE / "jrsds_xuangu" / "snapshot.js")],
        env,
    )
    run_builder("jrsds_build_members.py", ["--root", str(root)], env)
    run_builder("jrsds_build_sectors.py", [], env)
    run_builder("jrsds_build_series.py", [], env)
    run_builder("jrsds_build_index_series.py", [], env)
    return {"enrich": enrich_result, "feature": feature_result}


def make_cache_key(health: dict, years: float, limit: int) -> str:
    raw = "|".join([
        str(BUILDER_VERSION),
        str(health.get("stock_last_date") or ""),
        str(health.get("sector_last_date") or ""),
        str(health.get("member_last_date") or ""),
        str(health.get("index_last_date") or ""),
        str(years),
        str(limit),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def extract_cache_archive(conn, cache_key: str, row, root: Path):
    meta_dir = root / "_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="fupan_cache_", suffix=".tar.gz", dir=meta_dir, delete=False) as fh:
        archive_path = Path(fh.name)
    digest = hashlib.sha256()
    written = 0
    try:
        with conn.cursor() as cur, archive_path.open("wb") as out:
            for chunk_no in range(int(row["chunks"])):
                cur.execute(
                    "SELECT data, sha256 FROM fupan_cache_chunk "
                    "WHERE cache_key = %s AND artifact = %s AND chunk_no = %s",
                    (cache_key, row["artifact"], chunk_no),
                )
                chunk = cur.fetchone()
                if not chunk:
                    raise RuntimeError("缓存分块缺失：%s#%d" % (row["artifact"], chunk_no))
                data = chunk["data"]
                if hashlib.sha256(data).hexdigest() != chunk["sha256"]:
                    raise RuntimeError("缓存分块校验失败：%s#%d" % (row["artifact"], chunk_no))
                out.write(data)
                digest.update(data)
                written += len(data)
        if written != int(row["size"]) or digest.hexdigest() != row["sha256"]:
            raise RuntimeError("缓存压缩包校验失败：%s" % row["artifact"])

        count = 0
        with tarfile.open(archive_path, "r:gz") as tar:
            for member in tar:
                rel = Path(member.name)
                if rel.is_absolute() or ".." in rel.parts:
                    raise RuntimeError("非法缓存路径：%s" % member.name)
                if any(part.startswith(("_stale_", "_legacy_")) for part in rel.parts):
                    continue
                if rel.parts and rel.parts[0] == "stock_data":
                    base = root.resolve()
                    target = root / rel
                elif rel.parts and rel.parts[0] == "jrsds_xuangu":
                    base = HERE.resolve()
                    target = HERE / rel
                else:
                    raise RuntimeError("非法缓存路径：%s" % member.name)
                if not target.resolve().is_relative_to(base):
                    raise RuntimeError("缓存路径越界：%s" % member.name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    raise RuntimeError("非法缓存文件类型：%s" % member.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(prefix=target.name + ".", suffix=".download", dir=target.parent, delete=False) as out:
                    temp = Path(out.name)
                    try:
                        src = tar.extractfile(member)
                        with src:
                            shutil.copyfileobj(src, out)
                    except Exception:
                        out.close()
                        temp.unlink(missing_ok=True)
                        raise
                try:
                    os.replace(temp, target)
                except Exception:
                    temp.unlink(missing_ok=True)
                    raise
                count += 1
        print("已下载并解压计算缓存：%d files" % count, flush=True)
    finally:
        archive_path.unlink(missing_ok=True)


def download_cache(root: Path, cache_key: str) -> bool:
    conn = db.connection()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT files, size FROM fupan_cache_package WHERE cache_key = %s",
            (cache_key,),
        )
        package = cur.fetchone()
        if not package:
            return False
        cur.execute(
            "SELECT artifact, size, sha256, chunks FROM fupan_cache_manifest "
            "WHERE cache_key = %s ORDER BY artifact",
            (cache_key,),
        )
        rows = cur.fetchall()
    if not rows or len(rows) != int(package["files"]):
        return False
    if sum(int(row["size"]) for row in rows) != int(package["size"]):
        return False

    if rows[0]["artifact"] == "cache.tar.gz":
        if len(rows) != 1:
            raise RuntimeError("缓存压缩包清单异常")
        extract_cache_archive(conn, cache_key, rows[0], root)
        return True

    allowed_roots = (root.resolve(), (HERE / "jrsds_xuangu").resolve())
    for row in rows:
        rel = Path(row["artifact"])
        if rel.parts and rel.parts[0] == "stock_data":
            target = root / rel
        elif rel.parts and rel.parts[0] == "jrsds_xuangu":
            target = HERE / "jrsds_xuangu" / Path(*rel.parts[1:])
        else:
            raise RuntimeError("非法缓存路径：%s" % row["artifact"])
        resolved = target.resolve()
        if not any(resolved.is_relative_to(base) for base in allowed_roots):
            raise RuntimeError("缓存路径越界：%s" % row["artifact"])
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".download")
        digest = hashlib.sha256()
        written = 0
        with conn.cursor() as cur, temp.open("wb") as fh:
            for chunk_no in range(int(row["chunks"])):
                cur.execute(
                    "SELECT data, sha256 FROM fupan_cache_chunk "
                    "WHERE cache_key = %s AND artifact = %s AND chunk_no = %s",
                    (cache_key, row["artifact"], chunk_no),
                )
                chunk = cur.fetchone()
                if not chunk:
                    raise RuntimeError("缓存分块缺失：%s#%d" % (row["artifact"], chunk_no))
                data = chunk["data"]
                if hashlib.sha256(data).hexdigest() != chunk["sha256"]:
                    raise RuntimeError("缓存分块校验失败：%s#%d" % (row["artifact"], chunk_no))
                fh.write(data)
                digest.update(data)
                written += len(data)
        if written != int(row["size"]) or digest.hexdigest() != row["sha256"]:
            temp.unlink(missing_ok=True)
            raise RuntimeError("缓存文件校验失败：%s" % row["artifact"])
        os.replace(temp, target)
    print("已下载计算缓存：%d files" % len(rows), flush=True)
    return True


def write_sync_manifest(path: Path, current: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(
        json.dumps({"sync": current, "built_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(temp, path)


def required_artifacts():
    xuangu = HERE / "jrsds_xuangu"
    return [
        xuangu / "snapshot.js",
        xuangu / "sectors.js",
        xuangu / "block_members.json",
        xuangu / "index_series.json",
        xuangu / "panel" / "_meta.json",
        xuangu / "panel" / "series.bin",
        xuangu / "panel" / "series_meta.json",
        xuangu / "panel" / "index_series.json",
    ]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ensure", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--years", type=float, default=10.0)
    parser.add_argument("--mode", choices=("auto", "incremental", "full"), default="auto",
                        help="auto=交易日增量/周末节假日全量；incremental=尽量增量；full=强制全量")
    args = parser.parse_args()

    if not db.mysql_enabled():
        print("FUPAN_DATA_SOURCE 不是 mysql，跳过数据库同步。", file=sys.stderr, flush=True)
        return MYSQL_DISABLED_EXIT
    if args.limit < 0:
        parser.error("--limit 不能小于 0")
    if args.years <= 0:
        parser.error("--years 必须大于 0")

    root = data_root()
    root.mkdir(parents=True, exist_ok=True)
    if os.environ.get("FUPAN_SYNC_LOCK_HELD") == "1":
        return sync_from_mysql(root, args)
    # 锁覆盖整个同步过程：原先 acquire 后放在 with 里 return，退出 with 即释放，
    # 等于只做了 1 秒探测，同步期间每日更新仍可并发写入。
    lock = FileLock(str(root / "_meta" / "fupan_daily_update.lock"))
    try:
        lock.acquire(timeout=1)
    except Timeout:
        print(
            "每日更新（daily_update.py）正在运行，本次跳过数据库同步。\n"
            "请等它跑完，或先结束那个 python 进程，再启动平台。",
            file=sys.stderr,
            flush=True,
        )
        return LOCK_BUSY_EXIT
    try:
        return sync_from_mysql(root, args)
    finally:
        lock.release()


def table_latest_dates() -> dict:
    df = db.query_df(
        "SELECT "
        "(SELECT MAX(trade_date) FROM stock_daily) AS stock_daily, "
        "(SELECT MAX(trade_date) FROM stock_weekly) AS stock_weekly, "
        "(SELECT MAX(trade_date) FROM stock_monthly) AS stock_monthly, "
        "(SELECT MAX(trade_date) FROM index_daily) AS index_daily"
    )
    dates = {}
    if not df.empty:
        row = df.iloc[0]
        for key in ("stock_daily", "stock_weekly", "stock_monthly", "index_daily"):
            value = row[key]
            dates[key] = None if pd.isna(value) else pd.Timestamp(value).strftime("%Y-%m-%d")
    return dates


def sync_from_mysql(root: Path, args):
    health = db.health()
    manifest_path = root / "_meta" / "fupan_mysql_sync.json"
    manifest = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    current = {
        "builder_version": BUILDER_VERSION,
        "stock_last_date": health.get("stock_last_date"),
        "sector_last_date": health.get("sector_last_date"),
        "member_last_date": health.get("member_last_date"),
        "index_last_date": health.get("index_last_date"),
        "years": args.years,
        "limit": args.limit,
    }
    artifacts_ok = all(path.exists() for path in required_artifacts())
    if args.ensure and not args.force and manifest.get("sync") == current and artifacts_ok:
        print("MariaDB 数据未变化，平台缓存已是最新：%s" % manifest_path)
        return

    cursor = load_cursor(root)
    mode, reason = resolve_mode(args, root, cursor, health)
    print("同步模式：%s（%s）" % ("增量" if mode == "incremental" else "全量", reason), flush=True)

    delta_starts = None
    sector_starts = None
    member_prev_sigs = {}
    if mode == "incremental":
        dates = cursor.get("dates") or {}
        delta_starts = {
            key: shift_day(parse_day(dates["stock_%s" % key]), DELTA_MARGIN_DAYS[key])
            for key in ("daily", "weekly", "monthly")
        }
        sector_starts = {
            source: shift_day(parse_day(dates["sector_%s" % source]), DELTA_MARGIN_DAYS["sector"])
            for source in ("ths", "sw")
        }
        member_prev_sigs = (cursor.get("member_sigs") or {}).get("ths") or {}

    cache_key = make_cache_key(health, args.years, args.limit)
    cache_ready = False
    if not args.force:
        try:
            cache_ready = download_cache(root, cache_key)
        except Exception as exc:
            print("计算缓存不可用，将执行本地构建：%s: %s" % (type(exc).__name__, exc), flush=True)
    if cache_ready and not all(path.exists() for path in required_artifacts()):
        print("计算缓存缺少平台产物，将执行本地构建。", flush=True)
        cache_ready = False

    snapshots = latest_member_snapshots()
    security_df = db.read_security()
    security = dict(zip(security_df["ts_code"], security_df["name"]))
    if cache_ready:
        export_stocks(
            root, security, limit=args.limit, skip_periods=("daily",),
            starts=delta_starts, workers=CSV_WORKERS,
        )
    else:
        export_stocks(root, security, limit=args.limit, starts=delta_starts, workers=CSV_WORKERS)
    export_indices(root)
    sector_maxima = export_sectors(root, limit=args.limit, starts=sector_starts, workers=CSV_WORKERS)
    member_sigs = export_members(
        root, limit=args.limit, incremental=(mode == "incremental"),
        previous_sigs=member_prev_sigs, snapshots=snapshots,
    )

    latest = table_latest_dates()
    prev_dates = cursor.get("dates") or {}
    cursor_dates = {
        "stock_daily": latest.get("stock_daily"),
        "stock_weekly": latest.get("stock_weekly"),
        "stock_monthly": latest.get("stock_monthly"),
        "index_daily": latest.get("index_daily"),
    }
    for source in ("ths", "sw"):
        cursor_dates["sector_%s" % source] = (sector_maxima or {}).get(source) or prev_dates.get("sector_%s" % source)
    for source in ("ths", "sw"):
        snapshot = snapshots.get(source)
        cursor_dates["member_%s" % source] = snapshot.isoformat() if snapshot else prev_dates.get("member_%s" % source)
    save_cursor(root, {
        "version": CURSOR_VERSION,
        "builder_version": BUILDER_VERSION,
        "mode": mode,
        "reason": reason,
        "synced_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "limit": args.limit,
        "dates": cursor_dates,
        "stock_files": local_stock_file_count(root),
        "member_sigs": {"ths": member_sigs},
    })
    print("同步游标已更新：%s" % cursor_path(root), flush=True)

    if cache_ready:
        write_sync_manifest(manifest_path, current)
        print("MariaDB 同步完成（已跳过特征和面板重算）：%s" % manifest_path)
        return

    if not args.skip_build:
        build_artifacts(root, args.years, args.limit)
        write_sync_manifest(manifest_path, current)
        print("MariaDB 同步完成：%s" % manifest_path)


if __name__ == "__main__":
    raise SystemExit(main())

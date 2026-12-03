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


def chunks(values, size=200):
    values = list(values)
    for start in range(0, len(values), size):
        yield values[start:start + size]


def safe_name(value):
    return re.sub(r'[\\/:*?"<>|]', "_", str(value or "")).strip() or "未知"


def data_root() -> Path:
    return Path(os.environ.get("FUPAN_DATA_ROOT", str(PACKAGE_ROOT.parent / "data"))).resolve()


def write_csv(df: pd.DataFrame, path: Path, columns=None, date_formats=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    if columns is not None:
        out = out.reindex(columns=columns)
    for column, fmt in (date_formats or {}).items():
        if column in out.columns:
            out[column] = pd.to_datetime(out[column], errors="coerce").dt.strftime(fmt)
    temp = path.with_name(path.name + ".tmp")
    out.to_csv(temp, index=False, encoding="utf-8-sig")
    os.replace(temp, path)


def stock_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df.rename(columns={"trade_date": "timestamps"}).copy()
    out["timestamps"] = pd.to_datetime(out["timestamps"], errors="coerce").dt.strftime("%Y-%m-%d")
    return out.sort_values("timestamps")


def export_stocks(root: Path, security: dict[str, str], limit: int = 0, skip_periods=()):
    stock_root = root / "stock_data"
    periods = (
        ("stock_daily", "daily", "日线"),
        ("stock_weekly", "weekly", "周线"),
        ("stock_monthly", "monthly", "月线"),
    )
    for table, period, folder in periods:
        if period in skip_periods:
            continue
        codes_df = db.query_df("SELECT DISTINCT ts_code FROM `%s` ORDER BY ts_code" % table)
        codes = codes_df["ts_code"].tolist() if not codes_df.empty else []
        if limit:
            codes = codes[:limit]
        total = 0
        for part_no, code_chunk in enumerate(chunks(codes), 1):
            df = stock_frame(db.read_kline(table, code_chunk))
            for code, group in df.groupby("ts_code", sort=False):
                name = safe_name(security.get(code, code.split(".")[0]))
                columns = [
                    "timestamps", "open", "high", "low", "close", "volume", "amount",
                    "pre_close", "change", "pct_chg",
                ]
                path = stock_root / ("%s_%s" % (code.split(".")[0], name)) / folder / ("%s_%s.csv" % (code.split(".")[0], period))
                if path.exists():
                    existing = pd.read_csv(path, encoding="utf-8-sig", dtype={"timestamps": str})
                    group = pd.concat([existing, group], ignore_index=True)
                    group["timestamps"] = pd.to_datetime(group["timestamps"], errors="coerce").dt.strftime("%Y-%m-%d")
                    group = group.dropna(subset=["timestamps"]).drop_duplicates("timestamps", keep="last").sort_values("timestamps")
                write_csv(group, path, columns=columns)
                total += 1
            print("[%s] %d/%d codes, %d files" % (table, part_no, (len(codes) + 199) // 200, total), flush=True)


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


def export_sectors(root: Path, limit: int = 0):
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
    ths_root = root / "ths_industry_data"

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

    for source in ("ths", "sw"):
        source_codes = catalog.loc[catalog["source"] == source, "ts_code"].tolist()
        for code_chunk in chunks(source_codes, 200):
            df = db.read_sector_daily(code_chunk, source=source)
            for code, group in df.groupby("ts_code", sort=False):
                name = safe_name(sector_names.get(code, code))
                if source == "sw":
                    short = code.split(".")[0]
                    out = group.rename(columns={"trade_date": "trade_date"})[["trade_date", "close", "amount"]].copy()
                    out["trade_date"] = pd.to_datetime(out["trade_date"], errors="coerce").dt.strftime("%Y%m%d")
                    path = sw_root / ("%s_daily.csv" % short)
                else:
                    out = group.rename(columns={"trade_date": "trade_time"})[
                        ["trade_time", "open", "high", "low", "close", "volume", "amount",
                         "pre_close", "avg_price", "change", "pct_change", "turnover_rate"]
                    ].copy()
                    out["trade_time"] = pd.to_datetime(out["trade_time"], errors="coerce").dt.strftime("%Y-%m-%d")
                    path = ths_root / ("%s_%s_daily.csv" % (name, code))
                write_csv(out, path)
        print("[sector_daily:%s] %d codes" % (source, len(source_codes)), flush=True)


def export_members(root: Path, limit: int = 0):
    if limit:
        catalog = db.read_sectors()
        keep = []
        for source in ("ths", "sw"):
            keep.extend(catalog.loc[catalog["source"] == source, "ts_code"].head(limit))
        members = db.read_sector_members(sector_codes=keep)
    else:
        members = db.read_sector_members()
    if members.empty:
        raise RuntimeError("MariaDB sector_member 表为空")
    catalog = db.read_sectors()
    names = {row.ts_code: row.name for row in catalog.itertuples()}
    concept_dir = root / "concept_data_new" / "constituents"
    sw_dir = root / "industry_data" / "sw_industry"

    ths = members[members["source"] == "ths"].copy()
    for sector_code, group in ths.groupby("sector_code", sort=False):
        name = safe_name(names.get(sector_code, sector_code))
        out = group.rename(columns={"ts_code": "ts_code", "member_name": "con_name"})
        out["con_code"] = out["ts_code"]
        write_csv(
            out,
            concept_dir / ("%s_%s_constituents.csv" % (name, sector_code)),
            columns=["ts_code", "con_code", "con_name"],
        )
    print("[ths_member] %d sectors" % ths["sector_code"].nunique(), flush=True)

    sw = members[members["source"] == "sw"].copy()
    if not sw.empty:
        sw["index_code"] = sw["sector_code"]
        sw["industry_name"] = sw["sector_code"].map(names).fillna(sw["sector_code"])
        sw["con_code"] = sw["ts_code"]
        sw["con_name"] = sw["member_name"]
        columns = ["level", "index_code", "industry_name", "con_code", "con_name", "in_date", "out_date"]
        write_csv(sw, sw_dir / "sw_constituents_all.csv", columns=columns)
        for level in ("L1", "L2", "L3"):
            write_csv(
                sw[sw["level"] == level],
                sw_dir / ("sw_constituents_%s.csv" % level),
                columns=columns,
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

    security_df = db.read_security()
    security = dict(zip(security_df["ts_code"], security_df["name"]))
    if cache_ready:
        export_stocks(root, security, limit=args.limit, skip_periods=("daily",))
    else:
        export_stocks(root, security, limit=args.limit)
    export_indices(root)
    export_sectors(root, limit=args.limit)
    export_members(root, limit=args.limit)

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

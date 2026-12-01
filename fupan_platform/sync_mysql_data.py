import argparse
import json
import os
import re
import subprocess
import sys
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


def export_stocks(root: Path, security: dict[str, str], limit: int = 0):
    stock_root = root / "stock_data"
    periods = (
        ("stock_daily", "daily", "日线"),
        ("stock_weekly", "weekly", "周线"),
        ("stock_monthly", "monthly", "月线"),
    )
    for table, period, folder in periods:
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
                write_csv(
                    group,
                    stock_root / ("%s_%s" % (code.split(".")[0], name)) / folder / ("%s_%s.csv" % (code.split(".")[0], period)),
                    columns=columns,
                )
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


def build_artifacts(root: Path, years: float, limit: int):
    os.environ["FUPAN_DATA_ROOT"] = str(root)
    env = os.environ.copy()
    env["FUPAN_DATA_ROOT"] = str(root)
    env["PYTHONUTF8"] = "1"

    from data_hub.features.enhancer import enrich_daily_all  # noqa: E402
    from data_hub.features.builder import build_all  # noqa: E402

    stock_root = str(root / "stock_data")
    enrich_daily_all(root=stock_root, workers=8, verbose=True)
    build_all(root=stock_root, workers=8, force=False)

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


def required_artifacts():
    xuangu = HERE / "jrsds_xuangu"
    return [
        xuangu / "snapshot.js",
        xuangu / "sectors.js",
        xuangu / "block_members.json",
        xuangu / "index_series.json",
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
    parser.add_argument("--years", type=float, default=3.0)
    args = parser.parse_args()

    if not db.mysql_enabled():
        print("FUPAN_DATA_SOURCE 不是 mysql，跳过数据库同步。")
        return

    root = data_root()
    root.mkdir(parents=True, exist_ok=True)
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
        "years": args.years,
        "limit": args.limit,
    }
    artifacts_ok = all(path.exists() for path in required_artifacts())
    if args.ensure and not args.force and manifest.get("sync") == current and artifacts_ok:
        print("MariaDB 数据未变化，平台缓存已是最新：%s" % manifest_path)
        return

    security_df = db.read_security()
    security = dict(zip(security_df["ts_code"], security_df["name"]))
    export_stocks(root, security, limit=args.limit)
    export_indices(root)
    export_sectors(root, limit=args.limit)
    export_members(root, limit=args.limit)

    if not args.skip_build:
        build_artifacts(root, args.years, args.limit)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        temp = manifest_path.with_name(manifest_path.name + ".tmp")
        temp.write_text(
            json.dumps({"sync": current, "built_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp, manifest_path)
        print("MariaDB 同步完成：%s" % manifest_path)


if __name__ == "__main__":
    main()

import argparse
import hashlib
import os
import re
import tarfile
import tempfile
from pathlib import Path

from pyapi import db
from sync_mysql_data import HERE, data_root, make_cache_key

ARCHIVE_NAME = "cache.tar.gz"


def ensure_tables():
    conn = db.connection()
    with conn.cursor() as cur:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fupan_cache_manifest ("
            "cache_key VARCHAR(64) NOT NULL,"
            "artifact VARCHAR(512) NOT NULL,"
            "size BIGINT NOT NULL,"
            "sha256 CHAR(64) NOT NULL,"
            "chunks INT NOT NULL,"
            "updated_at DATETIME NOT NULL,"
            "PRIMARY KEY (cache_key, artifact)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fupan_cache_package ("
            "cache_key VARCHAR(64) NOT NULL,"
            "files INT NOT NULL,"
            "size BIGINT NOT NULL,"
            "updated_at DATETIME NOT NULL,"
            "PRIMARY KEY (cache_key)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fupan_cache_chunk ("
            "cache_key VARCHAR(64) NOT NULL,"
            "artifact VARCHAR(512) NOT NULL,"
            "chunk_no INT NOT NULL,"
            "data LONGBLOB NOT NULL,"
            "sha256 CHAR(64) NOT NULL,"
            "PRIMARY KEY (cache_key, artifact, chunk_no)"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
        )
    conn.commit()


def iter_files(root: Path, artifact_root: Path):
    stock_root = root / "stock_data"
    for pattern in ("*_daily.csv", "*_daily_indicators.csv", "*_daily_features.parquet"):
        for path in stock_root.rglob(pattern):
            yield path, Path("stock_data") / path.relative_to(stock_root)

    fixed = ("snapshot.js", "sectors.js", "block_members.json", "index_series.json", "series.json")
    for name in fixed:
        path = artifact_root / name
        if path.exists():
            yield path, Path("jrsds_xuangu") / name
    panel = artifact_root / "panel"
    if panel.exists():
        panel_files = {"_meta.json", "series.bin", "series_meta.json", "index_series.json"}
        for path in panel.rglob("*"):
            rel = path.relative_to(panel)
            if not path.is_file():
                continue
            if len(rel.parts) == 1 and rel.name in panel_files:
                yield path, Path("jrsds_xuangu") / "panel" / rel
            elif (
                len(rel.parts) == 2
                and rel.parts[0].startswith("ym=")
                and re.fullmatch(r"part-\d+\.parquet", rel.name)
            ):
                yield path, Path("jrsds_xuangu") / "panel" / rel


def file_hash(path: Path):
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def create_archive(files, archive_path: Path):
    with tarfile.open(archive_path, "w:gz", compresslevel=1) as tar:
        for path, artifact in files:
            tar.add(path, arcname=artifact.as_posix(), recursive=False)


def upload_archive(cur, conn, cache_key: str, path: Path, chunk_size: int):
    conn.ping(reconnect=True)
    size, digest = file_hash(path)
    chunks = (size + chunk_size - 1) // chunk_size
    cur.execute(
        "SELECT size, sha256, chunks FROM fupan_cache_manifest WHERE cache_key = %s AND artifact = %s",
        (cache_key, ARCHIVE_NAME),
    )
    existing = cur.fetchone()
    reusable = bool(
        existing
        and int(existing["size"]) == size
        and existing["sha256"] == digest
        and int(existing["chunks"]) == chunks
    )
    if not reusable:
        cur.execute(
            "DELETE FROM fupan_cache_chunk WHERE cache_key = %s AND artifact = %s",
            (cache_key, ARCHIVE_NAME),
        )
        cur.execute(
            "DELETE FROM fupan_cache_manifest WHERE cache_key = %s AND artifact = %s",
            (cache_key, ARCHIVE_NAME),
        )
        cur.execute(
            "INSERT INTO fupan_cache_manifest (cache_key, artifact, size, sha256, chunks, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, NOW())",
            (cache_key, ARCHIVE_NAME, size, digest, chunks),
        )
        conn.commit()

    with path.open("rb") as fh:
        for chunk_no in range(chunks):
            conn.ping(reconnect=True)
            block = fh.read(chunk_size)
            chunk_hash = hashlib.sha256(block).hexdigest()
            cur.execute(
                "SELECT sha256 FROM fupan_cache_chunk "
                "WHERE cache_key = %s AND artifact = %s AND chunk_no = %s",
                (cache_key, ARCHIVE_NAME, chunk_no),
            )
            current = cur.fetchone()
            if current and current["sha256"] == chunk_hash:
                continue
            cur.execute(
                "INSERT INTO fupan_cache_chunk (cache_key, artifact, chunk_no, data, sha256) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE data = VALUES(data), sha256 = VALUES(sha256)",
                (cache_key, ARCHIVE_NAME, chunk_no, block, chunk_hash),
            )
            if chunk_no % 50 == 0:
                conn.commit()
                print("[archive] %d/%d chunks" % (chunk_no + 1, chunks), flush=True)
    conn.commit()
    return not reusable, size, chunks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root")
    parser.add_argument("--artifact-root")
    parser.add_argument("--years", type=float, default=10.0)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--chunk-mb", type=int, default=8)
    parser.add_argument("--max-files", type=int, default=0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.chunk_mb < 1:
        parser.error("--chunk-mb 必须大于 0")
    if args.max_files < 0:
        parser.error("--max-files 不能小于 0")
    if args.years <= 0:
        parser.error("--years 必须大于 0")
    if args.limit < 0:
        parser.error("--limit 不能小于 0")
    if not db.mysql_enabled():
        raise RuntimeError("FUPAN_DATA_SOURCE 不是 mysql")
    root = Path(args.data_root).resolve() if args.data_root else data_root()
    artifact_root = Path(args.artifact_root).resolve() if args.artifact_root else HERE / "jrsds_xuangu"
    chunk_size = args.chunk_mb * 1024 * 1024
    if chunk_size > 8 * 1024 * 1024:
        raise ValueError("分块不能超过 8 MB")

    health = db.health()
    cache_key = make_cache_key(health, args.years, args.limit)
    files = list(iter_files(root, artifact_root))
    if args.max_files:
        files = files[:args.max_files]
    if not files:
        raise RuntimeError("没有找到可上传的计算产物")
    if not args.max_files:
        required = [
            artifact_root / "snapshot.js",
            artifact_root / "sectors.js",
            artifact_root / "block_members.json",
            artifact_root / "index_series.json",
            artifact_root / "panel" / "_meta.json",
            artifact_root / "panel" / "series.bin",
            artifact_root / "panel" / "series_meta.json",
            artifact_root / "panel" / "index_series.json",
        ]
        missing = [str(path) for path in required if not path.is_file()]
        if missing:
            raise RuntimeError("上传前缺少必需产物：%s" % ", ".join(missing))
        daily_files = list((root / "stock_data").rglob("*_daily.csv"))
        if not daily_files:
            raise RuntimeError("上传前没有找到任何个股日线文件")
        incomplete = []
        for path in daily_files:
            feature = path.with_name(path.name.replace("_daily.csv", "_daily_features.parquet"))
            indicator = path.with_name(path.name.replace("_daily.csv", "_daily_indicators.csv"))
            if not feature.is_file() or not indicator.is_file():
                incomplete.append(path.parent.parent.name)
        if incomplete:
            raise RuntimeError("上传前个股计算文件不完整：%s" % ", ".join(incomplete[:20]))

    total_size = sum(path.stat().st_size for path, _ in files)
    print("cache_key=%s members=%d raw_size=%.2f GB" % (cache_key, len(files), total_size / 1024 / 1024 / 1024), flush=True)
    if args.dry_run:
        for path, artifact in files[:20]:
            print("%s <- %s" % (artifact.as_posix(), path), flush=True)
        return

    ensure_tables()
    conn = db.connection()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM fupan_cache_package WHERE cache_key = %s", (cache_key,))
    conn.commit()

    meta_dir = root / "_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    archive_path = meta_dir / ("fupan_cache_%s_%s.tar.gz" % (cache_key, args.max_files or "full"))
    fingerprint_path = archive_path.with_name(archive_path.name + ".json")
    fingerprint = hashlib.sha256("\n".join(
        "%s|%d|%d" % (artifact.as_posix(), path.stat().st_size, path.stat().st_mtime_ns)
        for path, artifact in files
    ).encode("utf-8")).hexdigest()
    reusable_archive = False
    if archive_path.exists() and fingerprint_path.exists():
        reusable_archive = fingerprint_path.read_text(encoding="utf-8").strip() == fingerprint
    completed = False
    try:
        if not reusable_archive:
            with tempfile.NamedTemporaryFile(prefix="fupan_cache_", suffix=".tar.gz", dir=meta_dir, delete=False) as fh:
                building_path = Path(fh.name)
            try:
                print("creating archive...", flush=True)
                create_archive(files, building_path)
                os.replace(building_path, archive_path)
                fingerprint_path.write_text(fingerprint, encoding="utf-8")
            finally:
                building_path.unlink(missing_ok=True)
        else:
            print("reusing archive: %s" % archive_path, flush=True)
        archive_size = archive_path.stat().st_size
        print("archive_size=%.2f GB" % (archive_size / 1024 / 1024 / 1024), flush=True)
        with conn.cursor() as cur:
            changed, uploaded_size, chunks = upload_archive(cur, conn, cache_key, archive_path, chunk_size)
        if not args.max_files:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO fupan_cache_package (cache_key, files, size, updated_at) "
                    "VALUES (%s, %s, %s, NOW()) "
                    "ON DUPLICATE KEY UPDATE files = VALUES(files), size = VALUES(size), updated_at = VALUES(updated_at)",
                    (cache_key, 1, uploaded_size),
                )
            conn.commit()
        completed = True
        print("upload complete: changed=%s chunks=%d" % (changed, chunks), flush=True)
    finally:
        if completed:
            archive_path.unlink(missing_ok=True)
            fingerprint_path.unlink(missing_ok=True)
        elif archive_path.exists():
            print("archive kept for retry: %s" % archive_path, flush=True)


if __name__ == "__main__":
    main()

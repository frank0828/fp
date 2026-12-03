import os
import threading
import time
from pathlib import Path

import pandas as pd
import pymysql
from dotenv import load_dotenv

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PACKAGE_ROOT / ".env")

KLINE_TABLES = {
    "stock_daily": "stock_daily",
    "stock_weekly": "stock_weekly",
    "stock_monthly": "stock_monthly",
    "index_daily": "index_daily",
    "index_weekly": "index_weekly",
    "index_monthly": "index_monthly",
    "sector_daily": "sector_daily",
}

_local = threading.local()

# 连接自愈：每日更新会持有一个连接两小时以上，MariaDB 的 wait_timeout 或中间的
# NAT/防火墙会把它偷偷断开，表现为 (2006, 'MySQL server has gone away') 或
# SSLEOFError: EOF occurred in violation of protocol。
_IDLE_PING_SECONDS = 30.0
_DISCONNECT_CODES = {2006, 2013, 2055}


def data_source() -> str:
    value = os.getenv("FUPAN_DATA_SOURCE", "").strip().lower()
    if value:
        return value
    return "mysql" if os.getenv("MYSQL_HOST", "").strip() else "files"


def mysql_enabled() -> bool:
    return data_source() == "mysql"


def _connect():
    required = ("MYSQL_HOST", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DATABASE")
    missing = [name for name in required if not os.getenv(name, "").strip()]
    if missing:
        raise RuntimeError("缺少 MariaDB 配置：%s" % ", ".join(missing))
    return pymysql.connect(
        host=os.environ["MYSQL_HOST"].strip(),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=os.environ["MYSQL_USER"].strip(),
        password=os.environ["MYSQL_PASSWORD"],
        database=os.environ["MYSQL_DATABASE"].strip(),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
        connect_timeout=8,
        read_timeout=120,
        write_timeout=30,
    )


def connection():
    conn = getattr(_local, "conn", None)
    if conn is None or not conn.open:
        conn = _connect()
        _local.conn = conn
        _local.last_used = 0.0
    return _guard(conn)


def is_disconnect_error(exc) -> bool:
    """判断异常是否属于“连接已被服务端断开”，值得重连重试一次。"""
    args = getattr(exc, "args", ())
    if args and args[0] in _DISCONNECT_CODES:
        return True
    text = str(exc).lower()
    if "gone away" in text or "lost connection" in text:
        return True
    return "ssl" in text and "eof" in text


def reset():
    """丢弃当前线程的连接，下次取用时重新建立。"""
    conn = getattr(_local, "conn", None)
    _local.conn = None
    _local.last_used = 0.0
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def _guard(conn):
    """空闲久了先探活；服务端已断开就由 pymysql 原地重连。

    只在空闲超过 _IDLE_PING_SECONDS 时才 ping，密集查询不会多出往返开销。
    """
    now = time.monotonic()
    if now - getattr(_local, "last_used", 0.0) > _IDLE_PING_SECONDS:
        try:
            conn.ping(reconnect=True)
        except Exception:
            reset()
            conn = _connect()
            _local.conn = conn
    _local.last_used = now
    return conn


def query_df(sql: str, params=None) -> pd.DataFrame:
    for attempt in (0, 1):
        conn = connection()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params or ())
                rows = cur.fetchall()
                columns = [item[0] for item in cur.description] if cur.description else []
            return pd.DataFrame(rows, columns=columns)
        except Exception as exc:
            # 查询发出瞬间发现连接已断：丢掉旧连接再试一次，而不是让整轮更新失败。
            if attempt or not is_disconnect_error(exc):
                raise
            reset()
    return pd.DataFrame()


def _date_value(value) -> str:
    if value is None or value == "":
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    return text.replace("-", "").replace("/", "")[:8]


def _placeholders(values) -> tuple[str, tuple]:
    values = tuple(values)
    return ", ".join(["%s"] * len(values)), values


def _normalize_dates(df: pd.DataFrame, columns) -> pd.DataFrame:
    for column in columns:
        if column in df.columns:
            df[column] = pd.to_datetime(df[column], errors="coerce")
    return df


def _normalize_numbers(df: pd.DataFrame) -> pd.DataFrame:
    for column in (
        "open", "high", "low", "close", "pre_close", "change", "pct_chg",
        "pct_change", "avg_price", "volume", "amount", "turnover_rate",
        "total_mv", "float_mv",
    ):
        if column in df.columns:
            df[column] = pd.to_numeric(df[column], errors="coerce")
    if "volume" in df.columns:
        df["volume"] = df["volume"].round().astype("Int64")
    return df


def read_kline(table: str, ts_codes=None, start_date=None, end_date=None, limit=None) -> pd.DataFrame:
    if table not in KLINE_TABLES:
        raise ValueError("不支持的行情表：%s" % table)
    clauses = []
    params = []
    if ts_codes:
        codes = tuple(str(code) for code in ts_codes)
        marks, values = _placeholders(codes)
        clauses.append("ts_code IN (%s)" % marks)
        params.extend(values)
    start = _date_value(start_date)
    end = _date_value(end_date)
    if start:
        clauses.append("trade_date >= %s")
        params.append(start)
    if end:
        clauses.append("trade_date <= %s")
        params.append(end)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    sql = "SELECT * FROM `%s`%s ORDER BY ts_code, trade_date" % (table, where)
    if limit is not None:
        sql += " LIMIT %s"
        params.append(int(limit))
    df = query_df(sql, tuple(params))
    return _normalize_numbers(_normalize_dates(df, ("trade_date",)))


def read_security(ts_codes=None) -> pd.DataFrame:
    clauses = []
    params = []
    if ts_codes:
        marks, values = _placeholders(tuple(str(code) for code in ts_codes))
        clauses.append("ts_code IN (%s)" % marks)
        params.extend(values)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    df = query_df("SELECT * FROM security%s ORDER BY ts_code" % where, tuple(params))
    return _normalize_dates(df, ("list_date", "delist_date"))


def read_sectors(source=None, sector_type=None) -> pd.DataFrame:
    clauses = []
    params = []
    if source:
        clauses.append("source = %s")
        params.append(source)
    if sector_type:
        clauses.append("sector_type = %s")
        params.append(sector_type)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    df = query_df("SELECT * FROM sector%s ORDER BY source, ts_code" % where, tuple(params))
    return _normalize_dates(df, ("list_date",))


def read_sector_daily(ts_codes=None, source=None, start_date=None, end_date=None) -> pd.DataFrame:
    clauses = []
    params = []
    if ts_codes:
        marks, values = _placeholders(tuple(str(code) for code in ts_codes))
        clauses.append("ts_code IN (%s)" % marks)
        params.extend(values)
    if source:
        clauses.append("source = %s")
        params.append(source)
    start = _date_value(start_date)
    end = _date_value(end_date)
    if start:
        clauses.append("trade_date >= %s")
        params.append(start)
    if end:
        clauses.append("trade_date <= %s")
        params.append(end)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    df = query_df("SELECT * FROM sector_daily%s ORDER BY ts_code, trade_date" % where, tuple(params))
    return _normalize_numbers(_normalize_dates(df, ("trade_date",)))


def read_sector_members(
    sector_codes=None,
    ts_codes=None,
    source=None,
    snapshot_date=None,
) -> pd.DataFrame:
    clauses = []
    params = []
    if sector_codes:
        marks, values = _placeholders(tuple(str(code) for code in sector_codes))
        clauses.append("sector_code IN (%s)" % marks)
        params.extend(values)
    if ts_codes:
        marks, values = _placeholders(tuple(str(code) for code in ts_codes))
        clauses.append("ts_code IN (%s)" % marks)
        params.extend(values)
    if source:
        clauses.append("source = %s")
        params.append(source)
    snapshot = _date_value(snapshot_date)
    if snapshot:
        clauses.append("snapshot_date = %s")
        params.append(snapshot)
    else:
        sources = (source,) if source else ("ths", "sw")
        marks = []
        for item in sources:
            latest = query_df(
                "SELECT snapshot_date FROM sector_member WHERE source = %s ORDER BY snapshot_date DESC LIMIT 1",
                (item,),
            )
            if latest.empty:
                continue
            marks.append("(source = %s AND snapshot_date = %s)")
            params.extend((item, latest.iloc[0]["snapshot_date"]))
        if not marks:
            clauses.append("1 = 0")
        else:
            clauses.append("(" + " OR ".join(marks) + ")")
    where = " WHERE " + " AND ".join(clauses)
    df = query_df(
        "SELECT * FROM sector_member%s ORDER BY source, sector_code, ts_code" % where,
        tuple(params),
    )
    return _normalize_dates(df, ("in_date", "out_date", "snapshot_date"))


def latest_trade_date(table: str) -> pd.Timestamp | None:
    if table not in KLINE_TABLES:
        raise ValueError("不支持的行情表：%s" % table)
    df = query_df("SELECT MAX(trade_date) AS trade_date FROM `%s`" % table)
    if df.empty or pd.isna(df.iloc[0]["trade_date"]):
        return None
    return pd.Timestamp(df.iloc[0]["trade_date"])


def health() -> dict:
    df = query_df(
        "SELECT "
        "(SELECT COUNT(*) FROM security) AS security, "
        "(SELECT COUNT(*) FROM stock_daily) AS stock_daily, "
        "(SELECT COUNT(*) FROM index_daily) AS index_daily, "
        "(SELECT COUNT(*) FROM sector) AS sector, "
        "(SELECT COUNT(*) FROM sector_daily) AS sector_daily, "
        "(SELECT COUNT(*) FROM sector_member) AS sector_member, "
        "(SELECT MAX(trade_date) FROM stock_daily) AS stock_last_date, "
        "(SELECT MAX(trade_date) FROM sector_daily) AS sector_last_date, "
        "(SELECT MAX(snapshot_date) FROM sector_member) AS member_last_date, "
        "(SELECT MAX(trade_date) FROM index_daily) AS index_last_date"
    )
    row = df.iloc[0].to_dict() if not df.empty else {}
    if row.get("stock_last_date") is not None:
        row["stock_last_date"] = pd.Timestamp(row["stock_last_date"]).strftime("%Y-%m-%d")
    if row.get("sector_last_date") is not None:
        row["sector_last_date"] = pd.Timestamp(row["sector_last_date"]).strftime("%Y-%m-%d")
    if row.get("member_last_date") is not None:
        row["member_last_date"] = pd.Timestamp(row["member_last_date"]).strftime("%Y-%m-%d")
    if row.get("index_last_date") is not None:
        row["index_last_date"] = pd.Timestamp(row["index_last_date"]).strftime("%Y-%m-%d")
    return row

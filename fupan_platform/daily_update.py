import argparse
import json
import logging
import os
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pandas as pd
from filelock import FileLock, Timeout

HERE = Path(__file__).resolve().parent
PACKAGE_ROOT = HERE.parent
sys.path.insert(0, str(PACKAGE_ROOT))

from pyapi import db  # noqa: E402
from data_hub.config import DAILY_BASIC_FIELDS, DAILY_INDICATOR_COLS, CSV_ENCODING, INDEX_CONFIG  # noqa: E402
from data_hub.sources.tushare_src import pro_api  # noqa: E402
from sync_mysql_data import BUILDER_VERSION, build_artifacts, data_root, required_artifacts, write_sync_manifest  # noqa: E402

KLINE_COLS = [
    "ts_code", "trade_date", "open", "high", "low", "close",
    "pre_close", "change", "pct_chg", "volume", "amount",
]
SECURITY_COLS = [
    "ts_code", "symbol", "name", "area", "industry", "cnspell", "market",
    "list_date", "delist_date", "list_status",
]
CALENDAR_COLS = ["exchange", "cal_date", "is_open", "pretrade_date"]
SECTOR_COLS = [
    "ts_code", "name", "sector_type", "exchange", "list_date", "member_count",
    "source", "level", "parent_code",
]
SECTOR_DAILY_COLS = [
    "ts_code", "trade_date", "open", "high", "low", "close", "pre_close",
    "avg_price", "change", "pct_change", "volume", "amount", "turnover_rate",
    "total_mv", "float_mv", "source",
]
MEMBER_COLS = [
    "sector_code", "ts_code", "member_name", "in_date", "out_date", "is_new",
    "level", "l1_code", "l2_code", "l3_code", "source", "snapshot_date",
]
THS_TYPES = {"N": "概念指数", "I": "行业指数", "S": "风格指数", "R": "地区指数", "TH": "城市指数"}
THS_PREFIX = {"TH": "703"}
THS_EXCLUDE = {"991001", "886088", "886097", "886103", "886104", "886106", "886107", "886109", "886110"}
# Tushare 部分接口有“每日调用次数”上限（如 ths_member 10000 次/天），命中后重试毫无意义
QUOTA_WORDS = ("次/天", "次每天", "每日调用", "当日调用", "今日调用", "每日次数")
# 成分股采集连续失败达到该次数即停止该来源，保留已写入数据，次日续传
MEMBER_FAILURE_LIMIT = 20


class TushareQuotaExceeded(RuntimeError):
    """Tushare 接口当日额度用尽（如 10000 次/天），需等次日额度刷新。"""


class TushareClient:
    def __init__(self):
        self.pro = pro_api()
        self.last_call = 0.0

    def call(self, api, interval=0.15, **params):
        last_error = None
        for attempt in range(1, 6):
            wait = interval - (time.monotonic() - self.last_call)
            if wait > 0:
                time.sleep(wait)
            self.last_call = time.monotonic()
            try:
                df = getattr(self.pro, api)(**params)
                return pd.DataFrame() if df is None else df.copy()
            except Exception as exc:
                last_error = exc
                message = str(exc)
                if any(word in message for word in ("权限", "积分", "参数", "token", "Token")):
                    raise
                # 每日额度用尽：等 65 秒再试 5 次也不可能恢复，直接抛出由调用方降级处理
                if any(word in message for word in QUOTA_WORDS):
                    raise TushareQuotaExceeded(
                        "Tushare %s 当日调用额度已用尽（%s），需等次日额度刷新" % (api, message[:180])
                    )
                if any(word in message for word in ("频率", "限频", "每分钟", "最多访问", "200次/分钟", "429")):
                    logging.warning("Tushare %s 触发限流，65 秒后重试（%s/5）", api, attempt)
                    time.sleep(65)
                    continue
                logging.warning("Tushare %s 第 %s 次调用失败：%s", api, attempt, message[:180])
                time.sleep(2 ** attempt)
        raise RuntimeError("Tushare %s 重试 5 次后仍失败：%s" % (api, last_error))


def as_date(value):
    return pd.to_datetime(value, format="%Y%m%d", errors="coerce").dt.date


def normalize_kline(df, period="daily", index=False, snapshot=False):
    if df.empty:
        return pd.DataFrame(columns=KLINE_COLS)
    out = df.copy()
    out["trade_date"] = as_date(out["trade_date"].astype(str))
    out = out.rename(columns={"vol": "volume"})
    for col in ("open", "high", "low", "close", "pre_close", "change", "pct_chg", "volume", "amount"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    if period == "daily" or snapshot or index:
        if "volume" in out.columns:
            out["volume"] = out["volume"] * 100
        if "amount" in out.columns:
            out["amount"] = out["amount"] * 1000
    out = out.reindex(columns=KLINE_COLS).dropna(subset=["ts_code", "trade_date"])
    return out.drop_duplicates(["ts_code", "trade_date"], keep="last")


def normalize_sector_daily(df, source):
    if df.empty:
        return pd.DataFrame(columns=SECTOR_DAILY_COLS)
    out = df.copy()
    out["trade_date"] = as_date(out["trade_date"].astype(str))
    out = out.rename(columns={"vol": "volume"})
    for col in ("open", "high", "low", "close", "pre_close", "avg_price", "change", "pct_change", "volume", "amount", "turnover_rate", "total_mv", "float_mv"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    if source == "ths":
        out["amount"] = float("nan")
    out["source"] = source
    return out.reindex(columns=SECTOR_DAILY_COLS).dropna(subset=["ts_code", "trade_date"]).drop_duplicates(["ts_code", "trade_date"], keep="last")


def upsert_df(conn, table, columns, df, key_cols, commit=True):
    if df.empty:
        return 0
    out = df.reindex(columns=columns).copy()
    for col in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[col]):
            out[col] = out[col].dt.date
    out = out.astype(object).where(pd.notna(out), None)
    names = ", ".join("`%s`" % col for col in columns)
    placeholders = ", ".join(["%s"] * len(columns))
    updates = ", ".join("`%s`=VALUES(`%s`)" % (col, col) for col in columns if col not in key_cols)
    sql = "INSERT INTO `%s` (%s) VALUES (%s) ON DUPLICATE KEY UPDATE %s" % (table, names, placeholders, updates)
    rows = list(out.itertuples(index=False, name=None))
    for attempt in (0, 1):
        # conn 参数是历史遗留：统一取 db 的连接，空闲过久会先探活再重连。
        live = db.connection()
        try:
            with live.cursor() as cur:
                cur.executemany(sql, rows)
            if commit:
                live.commit()
            return len(rows)
        except Exception as exc:
            # 长时间写入期间连接被服务端断开（2006/SSLEOFError）时重连重试一次。
            if attempt or not db.is_disconnect_error(exc):
                raise
            db.reset()
    return len(rows)


def update_calendar_and_security(client, conn, today):
    start = (today - timedelta(days=400)).strftime("%Y%m%d")
    end = (today + timedelta(days=400)).strftime("%Y%m%d")
    frames = []
    for exchange in ("SSE", "SZSE", "BSE"):
        df = client.call("trade_cal", exchange=exchange, start_date=start, end_date=end)
        if not df.empty:
            frames.append(df)
    if not frames:
        raise RuntimeError("Tushare 交易日历返回为空")
    calendar = pd.concat(frames, ignore_index=True)
    calendar["cal_date"] = as_date(calendar["cal_date"].astype(str))
    calendar["pretrade_date"] = as_date(calendar["pretrade_date"].astype(str))
    calendar["is_open"] = pd.to_numeric(calendar["is_open"], errors="coerce").astype("Int64")
    calendar = calendar.reindex(columns=CALENDAR_COLS).drop_duplicates(["exchange", "cal_date"], keep="last")
    count = upsert_df(conn, "trade_calendar", CALENDAR_COLS, calendar, ("exchange", "cal_date"))

    security = client.call("stock_basic", exchange="", list_status="L,D", fields=",".join(SECURITY_COLS))
    if security.empty:
        raise RuntimeError("Tushare 股票列表返回为空")
    for col in ("list_date", "delist_date"):
        if col in security.columns:
            security[col] = as_date(security[col].astype(str))
    security = security.reindex(columns=SECURITY_COLS).drop_duplicates("ts_code", keep="last")
    count += upsert_df(conn, "security", SECURITY_COLS, security, ("ts_code",))
    logging.info("参考数据更新完成：calendar=%d security=%d", len(calendar), len(security))
    return count


def update_sector_catalog(client, conn):
    ths_frames = []
    for code, label in THS_TYPES.items():
        df = client.call("ths_index", exchange="A", type=code)
        if df.empty:
            continue
        prefix = THS_PREFIX.get(code)
        if prefix:
            df = df[df["ts_code"].astype(str).str.startswith(prefix)].copy()
        bare = df["ts_code"].astype(str).str.split(".").str[0]
        df = df[~bare.isin(THS_EXCLUDE)].copy()
        df = df.rename(columns={"count": "member_count", "type": "ths_type"})
        df["sector_type"] = label
        df["source"] = "ths"
        df["level"] = code
        df["list_date"] = as_date(df["list_date"].astype(str))
        ths_frames.append(df)
    if not ths_frames:
        raise RuntimeError("Tushare 同花顺板块列表返回为空")
    ths = pd.concat(ths_frames, ignore_index=True).drop_duplicates("ts_code", keep="last")

    sw_frames = []
    for level in ("L1", "L2", "L3"):
        df = client.call("index_classify", level=level, src="SW2021")
        if df.empty:
            continue
        df = df.rename(columns={"index_code": "ts_code", "industry_name": "name"})
        df["source"] = "sw"
        df["sector_type"] = "申万行业"
        df["level"] = level
        df["exchange"] = "SW"
        df["list_date"] = pd.NaT
        df["member_count"] = pd.NA
        sw_frames.append(df)
    if not sw_frames:
        raise RuntimeError("Tushare 申万板块列表返回为空")
    sw = pd.concat(sw_frames, ignore_index=True).drop_duplicates("ts_code", keep="last")
    # 同花顺/申万各自有整列缺失的字段（如 member_count、list_date），统一转 object 再 concat
    ths_part = ths.reindex(columns=SECTOR_COLS).astype(object)
    sw_part = sw.reindex(columns=SECTOR_COLS).astype(object)
    sectors = pd.concat([ths_part, sw_part], ignore_index=True)
    sectors = sectors.drop_duplicates("ts_code", keep="last")
    count = upsert_df(conn, "sector", SECTOR_COLS, sectors, ("ts_code",))
    logging.info("板块列表更新完成：ths=%d sw=%d", len(ths), len(sw))
    return sectors, count


def period_end_trade_date(conn, start, end):
    df = db.query_df(
        "SELECT MAX(cal_date) AS cal_date FROM trade_calendar "
        "WHERE exchange=%s AND is_open=1 AND cal_date BETWEEN %s AND %s",
        ("SSE", start, end),
    )
    if df.empty or pd.isna(df.iloc[0]["cal_date"]):
        raise RuntimeError("交易日历缺少区间：%s ~ %s" % (start, end))
    return pd.Timestamp(df.iloc[0]["cal_date"]).strftime("%Y%m%d")


def validate_tushare_permissions(client, conn, trade_date):
    ref = pd.Timestamp(trade_date)
    week_start = (ref - timedelta(days=ref.weekday())).strftime("%Y%m%d")
    week_end = (ref + timedelta(days=6 - ref.weekday())).strftime("%Y%m%d")
    week_end_trade_date = period_end_trade_date(conn, week_start, week_end)
    try:
        client.call("stk_weekly_monthly", trade_date=week_end_trade_date, freq="week")
    except Exception as exc:
        if any(word in str(exc) for word in ("权限", "积分")):
            raise RuntimeError("每日更新需要 Tushare stk_weekly_monthly 接口权限，用于刷新当前周/月线；请确认账号积分和接口权限") from exc
        raise


def tail_published(client, trade_date):
    """检查某个交易日各表是否都已发布，返回 (是否就绪, 缺失的表名)。

    盘中或数据延迟时，Tushare 各接口发布时间并不一致（常见：个股日线已出、
    同花顺/申万板块日线还没出）。只看日线会把一半数据写进库，因此按表逐个确认。
    """
    checks = (
        ("个股日线", lambda: client.call("daily", trade_date=trade_date)),
        ("每日指标", lambda: client.call("daily_basic", trade_date=trade_date, fields=DAILY_BASIC_FIELDS)),
        ("同花顺板块日线", lambda: client.call("ths_daily", trade_date=trade_date)),
        ("申万板块日线", lambda: client.call("sw_daily", trade_date=trade_date)),
    )
    for name, fetch in checks:
        df = fetch()
        if df is None or df.empty:
            return False, name
    return True, ""


def update_klines(client, conn, dates):
    total = 0
    effective = []
    last = len(dates) - 1
    for idx, trade_date in enumerate(dates):
        daily = normalize_kline(client.call("daily", trade_date=trade_date), "daily")
        if daily.empty:
            if idx == last:
                # 当日收盘前（或 Tushare 尚未发布）取不到数据属正常情况：
                # 跳过该日，下次运行由 lookback 补回，不中断整次更新。
                logging.warning("Tushare 个股日线在 %s 返回为空（尚未发布），本次跳过该日", trade_date)
                break
            raise RuntimeError("Tushare 个股日线在 %s 返回为空，可能尚未发布" % trade_date)
        effective.append(trade_date)
        total += upsert_df(conn, "stock_daily", KLINE_COLS, daily, ("ts_code", "trade_date"))

        weekly = normalize_kline(client.call("weekly", trade_date=trade_date), "weekly")
        total += upsert_df(conn, "stock_weekly", KLINE_COLS, weekly, ("ts_code", "trade_date"))
        monthly = normalize_kline(client.call("monthly", trade_date=trade_date), "monthly")
        total += upsert_df(conn, "stock_monthly", KLINE_COLS, monthly, ("ts_code", "trade_date"))

        ref = pd.Timestamp(trade_date)
        week_start = (ref - timedelta(days=ref.weekday())).strftime("%Y%m%d")
        week_end = (ref + timedelta(days=6 - ref.weekday())).strftime("%Y%m%d")
        week_end_trade_date = period_end_trade_date(conn, week_start, week_end)
        week_snapshot = normalize_kline(client.call("stk_weekly_monthly", trade_date=week_end_trade_date, freq="week"), "weekly", snapshot=True)
        if week_snapshot.empty:
            raise RuntimeError("Tushare 周线快照在 %s 返回为空" % week_end_trade_date)
        total += upsert_df(conn, "stock_weekly", KLINE_COLS, week_snapshot, ("ts_code", "trade_date"))
        month_start = ref.replace(day=1).strftime("%Y%m%d")
        month_end = (ref + pd.offsets.MonthEnd(0)).strftime("%Y%m%d")
        month_end_trade_date = period_end_trade_date(conn, month_start, month_end)
        month_snapshot = normalize_kline(client.call("stk_weekly_monthly", start_date=month_start, end_date=month_end_trade_date, freq="month"), "monthly", snapshot=True)
        if month_snapshot.empty:
            raise RuntimeError("Tushare 月线快照在 %s 返回为空" % month_end_trade_date)
        total += upsert_df(conn, "stock_monthly", KLINE_COLS, month_snapshot, ("ts_code", "trade_date"))

        ths = normalize_sector_daily(client.call("ths_daily", trade_date=trade_date), "ths")
        if ths.empty:
            raise RuntimeError("Tushare 同花顺板块日线在 %s 返回为空" % trade_date)
        total += upsert_df(conn, "sector_daily", SECTOR_DAILY_COLS, ths, ("ts_code", "trade_date"))
        sw = normalize_sector_daily(client.call("sw_daily", trade_date=trade_date), "sw")
        if sw.empty:
            raise RuntimeError("Tushare 申万板块日线在 %s 返回为空" % trade_date)
        total += upsert_df(conn, "sector_daily", SECTOR_DAILY_COLS, sw, ("ts_code", "trade_date"))
        logging.info("K线更新 %s：daily=%d weekly=%d monthly=%d ths=%d sw=%d", trade_date, len(daily), len(weekly), len(monthly), len(ths), len(sw))

    if not effective:
        raise RuntimeError("最近的交易日（%s）行情均未发布，请收盘后再运行" % ", ".join(dates))
    start = min(effective)
    end = max(effective)
    for ts_code in INDEX_CONFIG:
        for period in ("daily", "weekly", "monthly"):
            df = client.call("index_%s" % period, ts_code=ts_code, start_date=start, end_date=end)
            normalized = normalize_kline(df, period, index=True)
            if period == "daily":
                if normalized.empty:
                    raise RuntimeError("Tushare 指数日线 %s 在 %s ~ %s 返回为空" % (ts_code, start, end))
                returned_dates = {pd.Timestamp(value).strftime("%Y%m%d") for value in normalized["trade_date"]}
                missing_dates = sorted(set(effective) - returned_dates)
                if missing_dates:
                    raise RuntimeError("Tushare 指数日线 %s 缺少日期：%s" % (ts_code, ", ".join(missing_dates)))
            total += upsert_df(conn, "index_%s" % period, KLINE_COLS, normalized, ("ts_code", "trade_date"))
            logging.info("指数更新 %s %s：%d", ts_code, period, len(normalized))
    return total, effective


def member_progress_path(root):
    return root / "_meta" / "sector_member_progress.json"


def load_member_progress(root, snapshot):
    """载入当日成分股快照进度；日期变了自动清零，相当于每天一份新快照。"""
    path = member_progress_path(root)
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    if str(data.get("snapshot_date", "")) != snapshot.isoformat():
        data = {}
    return {
        "snapshot_date": snapshot.isoformat(),
        "ths": set(data.get("ths") or ()),
        "sw": set(data.get("sw") or ()),
    }


def save_member_progress(root, progress):
    path = member_progress_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "snapshot_date": progress["snapshot_date"],
        "ths": sorted(progress["ths"]),
        "sw": sorted(progress["sw"]),
    }
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def update_sector_members(client, conn, sectors, root, limit=0):
    """刷新成分股快照，返回 (写入行数, 是否全部完成)。

    Tushare ths_member / index_member_all 都有每日调用上限（如 10000 次/天），
    额度用尽后重试不可能成功。因此这里按“尽力而为 + 断点续传”处理：
    - 每个板块处理完就记入 _meta/sector_member_progress.json，每 50 个提交一次；
      同日重跑只补未处理的板块，不重复消耗额度；
    - 额度用尽或连续失败过多时只停该类板块的采集，保留已写入数据并返回完成=False，
      由调用方继续后续导出/构建，而不是整次每日更新失败。
    """
    snapshot = date.today()
    progress = load_member_progress(root, snapshot)
    ths_catalog = sectors.loc[sectors["source"] == "ths"]
    sw_catalog = sectors.loc[sectors["source"] == "sw"]
    if limit:
        ths_catalog = ths_catalog.head(limit)
        sw_catalog = sw_catalog.head(limit)

    total = collect_ths_members(client, conn, ths_catalog, root, progress, snapshot)
    total += collect_sw_members(client, conn, sw_catalog, root, progress, snapshot)

    ths_codes = {str(code) for code in ths_catalog["ts_code"].tolist()}
    sw_codes = {str(code) for code in sw_catalog["ts_code"].tolist()}
    complete = ths_codes.issubset(progress["ths"]) and sw_codes.issubset(progress["sw"])
    logging.info(
        "成分股快照更新结束：snapshot=%s rows=%d 全部完成=%s（ths %d/%d，sw %d/%d）",
        snapshot, total, "是" if complete else "否",
        len(ths_codes & progress["ths"]), len(ths_codes), len(sw_codes & progress["sw"]), len(sw_codes),
    )
    return total, complete


def collect_ths_members(client, conn, catalog, root, progress, snapshot):
    codes = [str(code) for code in catalog["ts_code"].tolist()]
    pending = [code for code in codes if code not in progress["ths"]]
    if len(pending) < len(codes):
        logging.info("同花顺成分股续传：当日已完成 %d/%d，本次需处理 %d 个", len(codes) - len(pending), len(codes), len(pending))
    total = 0
    failures = 0
    for idx, sector_code in enumerate(pending, 1):
        try:
            df = client.call("ths_member", ts_code=sector_code, interval=0.31)
        except TushareQuotaExceeded as exc:
            logging.warning("Tushare ths_member 当日额度用尽，停止同花顺成分股采集，剩余 %d 个板块待次日续传：%s", len(pending) - idx + 1, exc)
            break
        except Exception as exc:
            failures += 1
            logging.warning("Tushare ths_member %s 采集失败（连续 %d 次）：%s", sector_code, failures, str(exc)[:150])
            if failures >= MEMBER_FAILURE_LIMIT:
                logging.warning("同花顺成分股连续失败 %d 次，停止采集，剩余板块待下次续传", failures)
                break
            continue
        failures = 0
        if not df.empty:
            out = pd.DataFrame({
                "sector_code": sector_code,
                "ts_code": df.get("con_code", pd.Series(dtype="object")),
                "member_name": df.get("con_name", pd.Series(dtype="object")),
                "in_date": as_date(df["in_date"].astype(str)) if "in_date" in df else pd.NaT,
                "out_date": as_date(df["out_date"].astype(str)) if "out_date" in df else pd.NaT,
                "is_new": df.get("is_new", pd.Series("Y", index=df.index)),
                "level": "THS",
                "source": "ths",
                "snapshot_date": snapshot,
            })
            out = out.reindex(columns=MEMBER_COLS).drop_duplicates(["sector_code", "ts_code", "snapshot_date"], keep="last")
            total += upsert_df(conn, "sector_member", MEMBER_COLS, out, ("sector_code", "ts_code", "snapshot_date"), commit=False)
        progress["ths"].add(sector_code)
        if idx % 50 == 0:
            conn.commit()
            save_member_progress(root, progress)
            logging.info("同花顺成分股进度 %d/%d（当日累计 %d/%d）", idx, len(pending), len(progress["ths"]), len(codes))
    conn.commit()
    save_member_progress(root, progress)
    return total


def collect_sw_members(client, conn, catalog, root, progress, snapshot):
    rows = list(catalog.itertuples(index=False))
    pending = [row for row in rows if str(row.ts_code) not in progress["sw"]]
    if len(pending) < len(rows):
        logging.info("申万成分股续传：当日已完成 %d/%d，本次需处理 %d 个", len(rows) - len(pending), len(rows), len(pending))
    total = 0
    failures = 0
    for idx, row in enumerate(pending, 1):
        sector_code = str(row.ts_code)
        level = str(row.level)
        param = {"L1": "l1_code", "L2": "l2_code", "L3": "l3_code"}.get(level)
        if not param:
            progress["sw"].add(sector_code)
            continue
        try:
            df = client.call("index_member_all", interval=0.4, **{param: sector_code, "is_new": "Y"})
        except TushareQuotaExceeded as exc:
            logging.warning("Tushare index_member_all 当日额度用尽，停止申万成分股采集，剩余 %d 个板块待次日续传：%s", len(pending) - idx + 1, exc)
            break
        except Exception as exc:
            failures += 1
            logging.warning("Tushare index_member_all %s 采集失败（连续 %d 次）：%s", sector_code, failures, str(exc)[:150])
            if failures >= MEMBER_FAILURE_LIMIT:
                logging.warning("申万成分股连续失败 %d 次，停止采集，剩余板块待下次续传", failures)
                break
            continue
        failures = 0
        if not df.empty:
            df = df[df[param].astype(str) == sector_code].copy()
        if not df.empty:
            out = pd.DataFrame({
                "sector_code": sector_code,
                "ts_code": df["ts_code"],
                "member_name": df["name"],
                "in_date": as_date(df["in_date"].astype(str)),
                "out_date": as_date(df["out_date"].astype(str)),
                "is_new": df["is_new"],
                "level": level,
                "l1_code": df.get("l1_code"),
                "l2_code": df.get("l2_code"),
                "l3_code": df.get("l3_code"),
                "source": "sw",
                "snapshot_date": snapshot,
            })
            out = out.reindex(columns=MEMBER_COLS).drop_duplicates(["sector_code", "ts_code", "snapshot_date"], keep="last")
            total += upsert_df(conn, "sector_member", MEMBER_COLS, out, ("sector_code", "ts_code", "snapshot_date"), commit=False)
        progress["sw"].add(sector_code)
        if idx % 50 == 0:
            conn.commit()
            save_member_progress(root, progress)
            logging.info("申万成分股进度 %d/%d（当日累计 %d/%d）", idx, len(pending), len(progress["sw"]), len(rows))
    conn.commit()
    save_member_progress(root, progress)
    return total


def fetch_daily_indicators(client, dates):
    frames = []
    for trade_date in dates:
        df = client.call("daily_basic", trade_date=trade_date, fields=DAILY_BASIC_FIELDS)
        if df.empty:
            raise RuntimeError("Tushare 每日指标在 %s 尚未发布或返回为空" % trade_date)
        frames.append(df)
    if not frames:
        raise RuntimeError("Tushare 每日指标全部为空，请收盘后再运行")
    incoming = pd.concat(frames, ignore_index=True)
    incoming["trade_date"] = incoming["trade_date"].astype(str)
    return incoming.reindex(columns=DAILY_INDICATOR_COLS).drop_duplicates(["ts_code", "trade_date"], keep="last")


def _merge_indicator_job(job):
    path_str, incoming = job
    path = Path(path_str)
    try:
        existing = None
        if path.exists():
            existing = pd.read_csv(path, encoding=CSV_ENCODING, dtype={"trade_date": str})
        merged = incoming
        if existing is not None and not existing.empty:
            merged = pd.concat([existing, incoming], ignore_index=True)
        merged = merged.copy()
        merged["trade_date"] = merged["trade_date"].astype(str)
        merged = merged.drop_duplicates("trade_date", keep="last").sort_values("trade_date")
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
        merged.to_csv(temp, index=False, encoding=CSV_ENCODING)
        for attempt in range(6):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.15 * (attempt + 1))
    except Exception as exc:  # noqa: BLE001
        return "%s: %s: %s" % (path_str, type(exc).__name__, exc)
    return None


def merge_daily_indicators(incoming, root):
    stock_root = root / "stock_data"
    paths = {}
    for path in stock_root.rglob("*_daily_indicators.csv"):
        paths[path.name.split("_daily_indicators.csv", 1)[0]] = path
    daily_paths = {}
    for path in stock_root.rglob("*_daily.csv"):
        daily_paths[path.name.split("_daily.csv", 1)[0]] = path

    grouped = {}
    for code, group in incoming.groupby("ts_code", sort=False):
        code6 = str(code).split(".")[0]
        grouped.setdefault(code6, []).append(group)

    jobs = []
    for code6, groups in grouped.items():
        path = paths.get(code6)
        if path is None:
            daily_path = daily_paths.get(code6)
            if daily_path is None:
                continue
            path = daily_path.with_name(code6 + "_daily_indicators.csv")
        # 同一短码多后缀（脏数据）落到同一个文件，合并去重后只写一次
        data = groups[0] if len(groups) == 1 else pd.concat(groups, ignore_index=True)
        jobs.append((str(path), data.copy()))

    updated = 0
    errors = []
    workers = max(1, min(8, os.cpu_count() or 1))
    if workers > 1 and len(jobs) > 32:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for err in pool.map(_merge_indicator_job, jobs, chunksize=16):
                if err:
                    errors.append(err)
                else:
                    updated += 1
    else:
        for job in jobs:
            err = _merge_indicator_job(job)
            if err:
                errors.append(err)
            else:
                updated += 1
    if errors:
        raise RuntimeError("每日指标写入失败 %d 个：%s" % (len(errors), "; ".join(errors[:5])))
    logging.info("每日指标更新完成：files=%d", updated)
    return updated


def trading_dates(conn, today, lookback_days):
    latest = db.latest_trade_date("stock_daily")
    if latest is None:
        raise RuntimeError("MariaDB stock_daily 为空，请先完成初始数据导入")
    start = max(today - timedelta(days=lookback_days), pd.Timestamp(latest).date() - timedelta(days=10))
    calendar = db.query_df(
        "SELECT cal_date FROM trade_calendar WHERE exchange=%s AND is_open=1 AND cal_date BETWEEN %s AND %s ORDER BY cal_date",
        ("SSE", start, today),
    )
    dates = [pd.Timestamp(value).strftime("%Y%m%d") for value in calendar["cal_date"].tolist()]
    if not dates:
        raise RuntimeError("没有需要更新的交易日")
    return dates, pd.Timestamp(latest).strftime("%Y-%m-%d")


def setup_logging(root):
    meta = root / "_meta"
    meta.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    file_handler = RotatingFileHandler(meta / "fupan_daily_update.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.handlers[:] = [stream, file_handler]


def finish_build(root, years, limit, status):
    """重算全部本地产物并回写同步清单；抓取导出与“仅重算”续跑共用。"""
    logging.info("重算日线特征、历史面板、快照、板块、成员和公式序列")
    build_stats = build_artifacts(root, years, limit)
    if build_stats:
        status["build_fail"] = {
            "enrich": int(build_stats.get("enrich", {}).get("fail") or 0),
            "feature": int(build_stats.get("feature", {}).get("fail") or 0),
        }
    missing = [str(path) for path in required_artifacts() if not path.exists()]
    if missing:
        raise RuntimeError("构建后缺少产物：%s" % ", ".join(missing))
    health = db.health()
    write_sync_manifest(root / "_meta" / "fupan_mysql_sync.json", {
        "builder_version": BUILDER_VERSION,
        "stock_last_date": health.get("stock_last_date"),
        "sector_last_date": health.get("sector_last_date"),
        "member_last_date": health.get("member_last_date"),
        "index_last_date": health.get("index_last_date"),
        "years": years,
        "limit": limit,
    })
    status["stock_last_date"] = health.get("stock_last_date")
    status["sector_last_date"] = health.get("sector_last_date")
    status["member_last_date"] = health.get("member_last_date")
    status["index_last_date"] = health.get("index_last_date")


def run_autosel(root, trade_date, status):
    """每日更新的最后一环：自动选股（L0~L6）。

    走到这里数据已经全部落地，选股失败只记告警并写进状态文件，
    不回滚、不阻断主流程 —— 数据更新的价值远大于当天的一份名单。
    """
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    try:
        logging.info("开始自动选股：%s", trade_date or "面板最新交易日")
        from autosel import run as autosel_run
        from autosel.report import resonance_groups
        result = autosel_run(trade_date)
        state = result.get("state") or {}
        # 公式共振清单：「主信号 · 防过热+加速」/「五项共振选股」与策略选股页同源，
        # 单独落一份 markdown，每日更新完直接打开就能看
        resonance = resonance_groups(result)
        status["autosel"] = {
            "status": result.get("status"),
            "trade_date": result.get("trade_date"),
            "state": state.get("state_cn"),
            "score": state.get("score"),
            "confidence": state.get("confidence"),
            "picks": len(result.get("picks") or []),
            "watch": len(result.get("watch") or []),
            "resonance": {key: len(rows) for key, rows in resonance.items()},
            "reason": result.get("reason") or result.get("error"),
            "report": (result.get("paths") or {}).get("latest_html"),
            "resonance_md": (result.get("paths") or {}).get("resonance_md"),
        }
        logging.info("自动选股完成：%s（%s / %s 分），推荐 %d 只，观察池 %d 只",
                     result.get("status"), state.get("state_cn"), state.get("score"),
                     status["autosel"]["picks"], status["autosel"]["watch"])
        logging.info("公式共振清单：双公式 %d 只、仅主信号 %d 只、仅五项共振 %d 只 → %s",
                     len(resonance["both"]), len(resonance["main"]),
                     len(resonance["five"]), status["autosel"].get("resonance_md"))
        return result
    except Exception as exc:  # noqa: BLE001
        logging.warning("自动选股失败（不影响本轮数据更新）：%s", exc)
        logging.debug(traceback.format_exc())
        status["autosel"] = {"status": "error", "error": str(exc)}
        return None


def send_autosel_email(result, status):
    """把自动选股结果发邮件给配置的收件人（每日更新最后一环之后）。

    邮件通知未启用 / 未配置时记 skipped；发送失败只告警并写入 status，
    绝不影响本轮数据更新。
    """
    try:
        from pyapi.services import autosel_mail
        if result is None:
            info = status.get("autosel") or {}
            payload = {
                "trade_date": info.get("trade_date"),
                "status": "error",
                "status_text": "执行失败",
                "error": info.get("error") or info.get("reason") or "自动选股执行失败",
                "picks": [],
                "watch": [],
                "state": {},
            }
        else:
            payload = result
        logging.info("准备发送自动选股邮件通知")
        res = autosel_mail.send_report(payload)
        if res.get("skipped"):
            status["mail"] = {"status": "skipped", "reason": res.get("reason")}
            logging.info("跳过自动选股邮件通知：%s", res.get("reason"))
        elif res.get("ok"):
            status["mail"] = {
                "status": "sent",
                "to": res.get("to"),
                "subject": res.get("subject"),
                "elapsed": res.get("elapsed"),
            }
            logging.info("自动选股邮件已发送：%s（耗时 %ss）",
                         res.get("subject"), res.get("elapsed"))
        else:
            status["mail"] = {"status": "error", "error": res.get("error")}
            logging.warning("自动选股邮件发送失败（不影响本轮数据更新）：%s", res.get("error"))
        return res
    except Exception as exc:  # noqa: BLE001
        logging.warning("自动选股邮件通知失败（不影响本轮数据更新）：%s", exc)
        logging.debug(traceback.format_exc())
        status["mail"] = {"status": "error", "error": str(exc)}
        return None


def refresh_yinyangpu(status):
    """重算阴阳谱，把结果刷到当前日线的最新交易日。

    阴阳谱是落盘快照（数据目录/yinyangpu_results/latest.json），不随日线更新自动刷新，
    以前只能在页面上手动点「计算阴阳谱」，导致“当前读数”长期停在旧交易日。
    这里在日更末尾显式重算一次；失败只告警，页面仍可手动计算。
    """
    try:
        from pyapi.services import yinyangpu
        data = yinyangpu.compute_sync(yinyangpu.disk_window())
        status["yinyangpu"] = {
            "window": data.get("window"),
            "data_date": data.get("data_date"),
            "stock_count": data.get("stock_count"),
            "date_count": data.get("date_count"),
            "elapsed_seconds": data.get("elapsed_seconds"),
        }
        logging.info("阴阳谱刷新完成：窗口 %s 日、读数 %s、%s 只、%s 个交易日、耗时 %ss",
                     data.get("window"), data.get("data_date"), data.get("stock_count"),
                     data.get("date_count"), data.get("elapsed_seconds"))
        return data
    except Exception as exc:  # noqa: BLE001
        logging.warning("阴阳谱刷新失败（可在页面手动计算阴阳谱）：%s", exc)
        status["yinyangpu"] = {"error": str(exc)}
        return None


def refresh_scanners(status):
    """把「手动扫描」类结果追到当前日线：星空图、形态选股。

    这两份结果和阴阳谱一样是落盘快照（starsky_results/、pattern_results/ 的
    latest.json），日更只更新日线不重算它们，页面就会长期停在旧交易日。
    这里按上次用的板块/模板重算一次并等它算完；没有历史结果或失败只告警。
    """
    try:
        from pyapi.services import pattern, starsky
    except Exception as exc:  # noqa: BLE001
        status["scanners"] = {"error": str(exc)}
        logging.warning("扫描类结果追平跳过（导入失败）：%s", exc)
        return
    out = {}
    for name, fn in (("starsky", starsky.refresh_sync), ("pattern", pattern.refresh_sync)):
        try:
            out[name] = fn()
            logging.info("扫描结果追平 %s：%s", name, out[name])
        except Exception as exc:  # noqa: BLE001
            out[name] = {"error": str(exc)}
            logging.warning("扫描结果追平 %s 失败（不影响本轮数据更新）：%s", name, exc)
    status["scanners"] = out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--lookback-days", type=int, default=10)
    parser.add_argument("--years", type=float, default=10.0)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--skip-members", action="store_true", help="跳过成分股快照更新（Tushare 额度用尽时使用）")
    parser.add_argument("--resume-from-build", action="store_true", help="跳过行情抓取/成分股/导出，直接用本地数据重算产物")
    parser.add_argument("--skip-autosel", action="store_true", help="跳过最后一环的自动选股")
    parser.add_argument("--skip-scanners", action="store_true", help="跳过星空图/形态选股的结果追平")
    parser.add_argument("--skip-refdata", action="store_true", help="跳过龙虎榜/两融/解禁等参考数据刷新")
    args = parser.parse_args()
    if args.lookback_days < 1:
        parser.error("--lookback-days 必须大于 0")
    if args.years <= 0:
        parser.error("--years 必须大于 0")
    if args.limit < 0:
        parser.error("--limit 不能小于 0")

    root = data_root()
    root.mkdir(parents=True, exist_ok=True)
    setup_logging(root)
    status_path = root / "_meta" / "fupan_daily_update_status.json"
    started = time.monotonic()
    status = {"ok": False, "started_at": datetime.now().isoformat(timespec="seconds")}
    lock = FileLock(str(root / "_meta" / "fupan_daily_update.lock"))
    owns_lock = False
    try:
        with lock.acquire(timeout=1):
            owns_lock = True
            if not db.mysql_enabled():
                raise RuntimeError("FUPAN_DATA_SOURCE 不是 mysql")
            if args.resume_from_build:
                # 导出全量 CSV 是整轮最耗时的环节（本机实测 2 小时），抓取与导出已完成时
                # 只重算本地产物，避免为了重跑构建再下载一次。
                status["mode"] = "resume-build"
                logging.info("跳过行情抓取、成分股与导出，直接用本地数据重算构建产物")
                finish_build(root, args.years, args.limit, status)
                # 产物重算后目录里已经是新数据，阴阳谱跟着刷到最新交易日
                refresh_yinyangpu(status)
                # 星空图/形态选股也是落盘快照，同步追到最新交易日
                if args.skip_scanners:
                    logging.warning("按参数跳过星空图/形态选股结果追平")
                    status["scanners"] = {"status": "skipped"}
                else:
                    refresh_scanners(status)
                # 重算产物后目录里已经是新数据，自动选股跟着重跑一次
                if args.skip_autosel:
                    status["autosel"] = {"status": "skipped"}
                    status["mail"] = {"status": "skipped", "reason": "按参数跳过自动选股"}
                else:
                    autosel_result = run_autosel(root, None, status)
                    send_autosel_email(autosel_result, status)
                status["ok"] = True
                logging.info("构建产物重算完成")
                return 0
            today = date.today()
            client = TushareClient()
            conn = db.connection()
            status["previous_stock_date"] = None
            dates, previous = trading_dates(conn, today, args.lookback_days)
            logging.info("每日更新开始：%s ~ %s", dates[0], dates[-1])
            # 最新交易日必须各表齐全才整日更新；盘中或数据延迟时整体延到下次，
            # 避免出现“个股日线已写入、板块日线缺失”的半成品状态。
            while dates:
                ready, missing = tail_published(client, dates[-1])
                if ready:
                    break
                logging.warning("最新交易日 %s 的%s尚未发布，本次跳过该日", dates[-1], missing)
                dates = dates[:-1]
            if not dates:
                raise RuntimeError("最近的交易日行情均未发布，请收盘后再运行")
            status.update(previous_stock_date=previous, trade_dates=dates)
            validate_tushare_permissions(client, conn, dates[-1])

            status["reference_rows"] = update_calendar_and_security(client, conn, today)
            sectors, status["sector_rows"] = update_sector_catalog(client, conn)
            status["kline_rows"], dates = update_klines(client, conn, dates)
            status["trade_dates"] = dates
            indicators = fetch_daily_indicators(client, dates)
            if args.skip_members:
                logging.warning("按参数跳过成分股快照更新，沿用已有快照")
                status["member_rows"] = 0
                status["member_complete"] = False
            else:
                status["member_rows"], status["member_complete"] = update_sector_members(client, conn, sectors, root, args.limit)
                if not status["member_complete"]:
                    logging.warning("成分股快照本次未全部刷新，沿用已有快照继续导出与构建；下次运行会自动续传")

            import subprocess
            command = [sys.executable, str(HERE / "sync_mysql_data.py"), "--force", "--skip-build", "--mode", "auto"]
            if args.limit:
                command += ["--limit", str(args.limit)]
            logging.info("导出 MariaDB 数据到本地")
            child_env = os.environ.copy()
            child_env["FUPAN_SYNC_LOCK_HELD"] = "1"
            subprocess.run(command, cwd=str(HERE), env=child_env, check=True)
            # 记录本轮导出模式（交易日增量 / 周末全量），方便在状态页确认生效
            try:
                cursor = json.loads((root / "_meta" / "fupan_sync_cursor.json").read_text(encoding="utf-8"))
                status["sync"] = {
                    "mode": cursor.get("mode"),
                    "reason": cursor.get("reason"),
                    "synced_at": cursor.get("synced_at"),
                }
            except (OSError, ValueError):
                pass
            status["indicator_files"] = merge_daily_indicators(indicators, root)

            logging.info("重算日线特征、历史面板、快照、板块、成员和公式序列")
            finish_build(root, args.years, args.limit, status)
            # 阴阳谱随日更刷新（以前只能手动点「计算」，读数会停在旧交易日）
            refresh_yinyangpu(status)
            # 星空图/形态选股：同样是手动触发的落盘快照，不追平就会一直显示旧交易日
            if args.skip_scanners:
                logging.warning("按参数跳过星空图/形态选股结果追平")
                status["scanners"] = {"status": "skipped"}
            else:
                refresh_scanners(status)
            # 板块热度的资金流快照：失败只告警，前端会沿用旧快照，不影响本轮主流程
            try:
                from fetch_moneyflow_tushare import refresh_moneyflow
                status["moneyflow"] = refresh_moneyflow(dates[-1], client)
            except Exception as exc:  # noqa: BLE001
                logging.warning("资金流快照更新失败（板块热度将沿用旧快照）：%s", exc)
            # Tushare 参考数据：龙虎榜/两融/解禁/回购/增减持/质押/更名/北向（失败只告警）
            if args.skip_refdata:
                logging.warning("按参数跳过参考数据刷新")
                status["refdata"] = {"status": "skipped"}
            else:
                try:
                    from fetch_refdata_tushare import refresh_all as refresh_refdata
                    status["refdata"] = refresh_refdata(dates[-1], client)
                except Exception as exc:  # noqa: BLE001
                    logging.warning("参考数据刷新失败（不影响本轮主流程）：%s", exc)
                    status["refdata"] = {"error": str(exc)}
            # 最后一环：自动选股（选明天要买的票），失败只告警
            if args.skip_autosel:
                logging.warning("按参数跳过自动选股")
                status["autosel"] = {"status": "skipped"}
                status["mail"] = {"status": "skipped", "reason": "按参数跳过自动选股"}
            else:
                autosel_result = run_autosel(root, dates[-1], status)
                send_autosel_email(autosel_result, status)
            status["ok"] = True
            logging.info("每日更新和全部参数计算完成")
    except Timeout:
        logging.error("已有每日更新任务正在运行，本次退出")
        status["error"] = "another update is running"
        return 2
    except Exception as exc:
        logging.error("每日更新失败：%s", exc)
        logging.debug(traceback.format_exc())
        status["error"] = str(exc)
        return 1
    finally:
        if owns_lock:
            status["finished_at"] = datetime.now().isoformat(timespec="seconds")
            status["elapsed_seconds"] = round(time.monotonic() - started, 1)
            temp = status_path.with_name(status_path.name + ".tmp")
            temp.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, status_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

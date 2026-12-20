# -*- coding: utf-8 -*-
"""Tushare 参考数据接入：龙虎榜 / 两融 / 解禁 / 回购 / 增减持 / 质押 / 更名 / 沪深港通 / 北向。

背景：账号为 Tushare 5000 积分档，参考数据接口（top_list/top_inst、margin_detail、
share_float、repurchase、stk_holdertrade、pledge_stat、namechange、hs_const、hk_hold）
均已开通且响应很快，这里统一抓取并落盘，替代/补充原东财逐股翻页与缺失的北向脚本。

输出（<数据目录> = FUPAN_DATA_ROOT，默认仓库上一级 data）：
    lhb/lhb_YYYYMMDD.json + latest.json          龙虎榜（与预警中心 alert_data 完全同构）
    margin/daily/margin_YYYYMMDD.csv             全市场两融日快照（含 ETF）
    margin/daily/by_code/<code>.csv              按代码分片，供 margin.interval 直接读
    margin/daily/meta.json                       两融快照元信息
    refdata/share_float/{share_float.csv,latest.json}   限售解禁（未来窗口，按 股票+解禁日 汇总）
    refdata/repurchase/{repurchase.csv,latest.json}     股份回购（近 N 天公告）
    refdata/holdertrade/{holdertrade.csv,latest.json}   股东增减持（近 N 天公告）
    refdata/pledge_stat/{pledge_stat.csv,latest.json}   股权质押（最新一期，全市场）
    refdata/namechange/{namechange.csv,latest.json}     更名记录（近两年）
    refdata/hs_const/{hs_const.csv,latest.json}         沪深港通成分
    refdata/st_list.csv / st_history.csv                ST 列表（由更名记录派生 + 当前证券名称）
    northbound/holdings_YYYYMMDD.csv + meta.json        北向季度持股（见 fetch_northbound.py）

日期字段统一写成 YYYY-MM-DD；金额：普元换算为万元另存 *_wan 字段，比例一律百分数。
用法：
    python fetch_refdata_tushare.py --date 20261218
    python fetch_refdata_tushare.py --only lhb,margin
"""
import argparse
import json
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
PACKAGE_ROOT = HERE.parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from pyapi.services import alert_data  # noqa: E402
from fetch_moneyflow_tushare import _tushare_client, load_names  # noqa: E402

log = logging.getLogger(__name__)

PAGE = 2000

MARGIN_COLS = ["date", "code", "ts_code", "rzye", "rzmre", "rzche", "rzjme",
               "rqye", "rqyl", "rqmcl", "rqchl", "rzrqye"]
BY_CODE_COLS = ["date", "rzye", "rzmre", "rzche", "rzjme", "rqye"]

SHARE_FLOAT_COLS = ["code", "name", "ts_code", "float_date", "float_share", "float_share_wan",
                    "float_ratio", "holder_count", "holders", "share_types"]
REPURCHASE_COLS = ["code", "name", "ts_code", "ann_date", "end_date", "proc", "exp_date",
                   "vol", "amount", "amount_wan", "high_limit", "low_limit"]
HOLDERTRADE_COLS = ["code", "name", "ts_code", "ann_date", "holder_name", "holder_type",
                    "in_de", "change_vol", "change_ratio", "after_share", "after_ratio",
                    "avg_price", "total_share"]
PLEDGE_COLS = ["code", "name", "ts_code", "end_date", "pledge_count", "unrest_pledge",
               "rest_pledge", "total_share", "pledge_ratio"]
NAMECHANGE_COLS = ["code", "name", "ts_code", "start_date", "end_date", "ann_date", "change_reason"]
HS_CONST_COLS = ["code", "name", "ts_code", "hs_type", "in_date", "out_date", "is_new"]


# ---------------- 基础工具 ----------------

def _iso(v):
    """各种日期写法统一成 YYYY-MM-DD；空/NaN 返回 ''。"""
    s = str(v if v is not None else "").strip()
    if not s or s.lower() in ("nan", "none", "nat", "null"):
        return ""
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return "%s-%s-%s" % (digits[:4], digits[4:6], digits[6:8])
    return s


def _base_date(trade_date):
    """把 YYYYMMDD / YYYY-MM-DD / date 统一成 date；空则今天。"""
    if isinstance(trade_date, datetime):
        return trade_date.date()
    if isinstance(trade_date, date):
        return trade_date
    if isinstance(trade_date, str) and trade_date.strip():
        digits = "".join(ch for ch in trade_date if ch.isdigit())
        if len(digits) >= 8:
            try:
                return datetime.strptime(digits[:8], "%Y%m%d").date()
            except ValueError:
                pass
    return date.today()


def _f(v):
    try:
        x = float(v)
        return 0.0 if x != x else x
    except (TypeError, ValueError):
        return 0.0


def _num(v, digits=2):
    return round(_f(v), digits)


def _wan(v):
    """元 → 万元，保留 1 位（与 alert_data._wan 一致）。"""
    return round(_f(v) / 10000.0, 1)


def _series(df, col, default=""):
    if df is not None and col in df.columns:
        return df[col]
    length = 0 if df is None else len(df)
    return pd.Series([default] * length, index=None if df is None else df.index)


def _records(df):
    """DataFrame → JSON 安全的 Python 记录列表（NaN→null、数值保持数字）。"""
    if df is None or df.empty:
        return []
    return json.loads(df.to_json(orient="records", force_ascii=False))


def _write_csv(path, df):
    """CSV 原子写入，Windows 上被占用时短暂重试 os.replace。"""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if df is None:
        df = pd.DataFrame()
    tmp = "%s.%d.tmp" % (path, os.getpid())
    df.to_csv(tmp, index=False, encoding="utf-8")
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.2 * (attempt + 1))


def _records_date(d):
    return d.strftime("%Y%m%d")


def paginate(client, api, page=PAGE, max_pages=40, **params):
    """按 offset/limit 分页取全量。

    Tushare 各接口单页上限不一致（repurchase 2000、pledge_stat 3000…），统一按 2000 请求；
    若某接口忽略 offset 反复返回同一页，用末行指纹检测后终止，避免死循环。
    """
    frames = []
    offset = 0
    prev_sig = None
    for _ in range(max_pages):
        df = client.call(api, offset=offset, limit=page, **params)
        if df is None or df.empty:
            break
        sig = (len(df), "|".join(str(x) for x in df.iloc[-1].tolist()[:4]))
        if sig == prev_sig:
            break
        prev_sig = sig
        frames.append(df)
        if len(df) < page:
            break
        offset += len(df)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _resolve_trade_days(client, trade_date, count=6):
    """截止 trade_date（含）的最近 count 个交易日，新→旧，格式 YYYYMMDD。"""
    base = _base_date(trade_date)
    start = (base - timedelta(days=count * 3 + 15)).strftime("%Y%m%d")
    end = base.strftime("%Y%m%d")
    try:
        cal = client.call("trade_cal", exchange="SSE", start_date=start, end_date=end)
        if cal is not None and not cal.empty:
            op = cal[pd.to_numeric(cal["is_open"], errors="coerce") == 1]
            days = sorted({str(v) for v in op["cal_date"].tolist()}, reverse=True)
            if days:
                return days[:count]
    except Exception as exc:  # noqa: BLE001
        log.warning("读取交易日历失败，退化为自然日回溯：%s", exc)
    out = []
    for i in range(count * 2):
        d = base - timedelta(days=i)
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        if len(out) >= count:
            break
    return out


def _prune(dirpath, pattern, keep):
    files = sorted(Path(dirpath).glob(pattern))
    for old in (files[:-keep] if keep > 0 else []):
        try:
            old.unlink()
        except OSError:
            pass


def _prune_dir_files(dirpath, prefix, suffix, keep):
    names = sorted(n for n in os.listdir(dirpath) if n.startswith(prefix) and n.endswith(suffix))
    for old in (names[:-keep] if keep > 0 else []):
        try:
            os.remove(os.path.join(dirpath, old))
        except OSError:
            pass


def _write_refdata(name, csv_df, payload):
    target = alert_data.refdata_dir(name)
    os.makedirs(target, exist_ok=True)
    csv_path = os.path.join(target, "%s.csv" % name)
    _write_csv(csv_path, csv_df)
    payload = dict(payload)
    payload["file"] = os.path.basename(csv_path)
    alert_data._save_json(os.path.join(target, "latest.json"), payload)
    return payload


# ---------------- 龙虎榜（top_list / top_inst） ----------------

def build_lhb_payload(client, key):
    """单日龙虎榜 → alert_data.fetch_lhb 同构 payload；当日无数据抛 LookupError。"""
    tl = client.call("top_list", trade_date=key)
    if tl is None or tl.empty:
        raise LookupError("%s 尚未发布龙虎榜（top_list 返回为空）" % key)
    ti = client.call("top_inst", trade_date=key)
    if ti is None:
        ti = pd.DataFrame()
    seats_by = {}
    if not ti.empty and "ts_code" in ti.columns:
        for ts_code, grp in ti.groupby(ti["ts_code"].astype(str), sort=False):
            seats_by[ts_code] = grp

    tl = tl.copy()
    tl["ts_code"] = tl["ts_code"].astype(str)
    stocks = []
    for ts_code, grp in tl.groupby("ts_code", sort=False):
        row = grp.iloc[0]
        reasons = []
        for r in grp["reason"].astype(str).tolist() if "reason" in grp.columns else []:
            r = r.strip()
            if r and r not in reasons:
                reasons.append(r)
        code = ts_code.split(".")[0].zfill(6)
        seats_buy, seats_sell = [], []
        inst_buy = inst_sell = 0.0
        famous, seen_famous = [], set()
        grp_seats = seats_by.get(ts_code)
        if grp_seats is not None and not grp_seats.empty:
            for r in grp_seats.to_dict("records"):
                dn = str(r.get("exalter") or "").strip()
                if not dn:
                    continue
                is_inst = dn.startswith("机构专用")
                buy = _f(r.get("buy"))
                sell = _f(r.get("sell"))
                net = _f(r.get("net_buy"))
                side = "buy" if int(_f(r.get("side"))) == 0 else "sell"
                seat = {"name": dn, "inst": is_inst,
                        "buy_wan": _wan(buy), "sell_wan": _wan(sell), "net_wan": _wan(net),
                        "famous": alert_data._match_famous(dn)}
                if side == "buy":
                    seats_buy.append(seat)
                    if is_inst:
                        inst_buy += buy
                else:
                    seats_sell.append(seat)
                    if is_inst:
                        inst_sell += sell
                for f in seat["famous"]:
                    k = (f, side, dn)
                    if k not in seen_famous:
                        seen_famous.add(k)
                        famous.append({"name": f, "side": side, "dept": dn, "net_wan": seat["net_wan"]})
        seats_buy.sort(key=lambda x: x["buy_wan"], reverse=True)
        seats_sell.sort(key=lambda x: x["sell_wan"], reverse=True)
        stocks.append({
            "code": code,
            "name": str(row.get("name") or ""),
            "reason": "；".join(reasons),
            "close": _num(row.get("close"), 2),
            "change_pct": _num(row.get("pct_change"), 2),
            "net_buy_wan": _wan(row.get("net_amount")),
            "buy_wan": _wan(row.get("l_buy")),
            "sell_wan": _wan(row.get("l_sell")),
            "turnover_pct": _num(row.get("turnover_rate"), 2),
            "inst_buy_wan": round(inst_buy / 10000.0, 1),
            "inst_sell_wan": round(inst_sell / 10000.0, 1),
            "inst_net_wan": round((inst_buy - inst_sell) / 10000.0, 1),
            "has_inst_buy": inst_buy > 0,
            "famous_seats": famous,
            "seats_buy": seats_buy,
            "seats_sell": seats_sell,
        })
    stocks.sort(key=lambda x: x["net_buy_wan"], reverse=True)
    return {
        "source": "lhb",
        "date": _iso(key),
        "fetch_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(stocks),
        "stocks": stocks,
    }


def _save_lhb_payload(payload):
    lhb_dir = alert_data.LHB_DIR
    os.makedirs(lhb_dir, exist_ok=True)
    key = payload["date"].replace("-", "")
    alert_data._save_json(os.path.join(lhb_dir, "lhb_%s.json" % key), payload)
    dates = set()
    for name in os.listdir(lhb_dir):
        if name.startswith("lhb_") and name.endswith(".json"):
            dates.add(name[4:-5])
    dates.add(key)
    iso_dates = sorted((_iso(d) for d in dates), reverse=True)
    latest_path = os.path.join(lhb_dir, "latest.json")
    latest_payload = payload
    if iso_dates and iso_dates[0] != payload["date"]:
        existing = alert_data._load_json(latest_path, None)
        if existing and existing.get("date"):
            latest_payload = existing
    alert_data._write_latest(lhb_dir, latest_payload, iso_dates)


def refresh_lhb(trade_date=None, client=None, days=1, cb=None):
    """抓取龙虎榜（top_list + top_inst），落盘格式与东财版一致，预警中心直接可用。

    trade_date 为空时取截止今天的最近 days 个有数据的交易日；指定 trade_date 且 days>1
    时取截止该日的最近 days 个交易日。
    """
    client = client or _tushare_client()
    days = max(1, int(days or 1))
    if trade_date:
        base = _base_date(trade_date)
        if days > 1:
            try:
                candidates = _resolve_trade_days(client, base, days + 2)
            except Exception:  # noqa: BLE001
                candidates = [base.strftime("%Y%m%d")]
        else:
            candidates = [base.strftime("%Y%m%d")]
    else:
        candidates = _resolve_trade_days(client, date.today(), days + 4)

    saved, saved_payloads, total_stocks = [], [], 0
    for i, key in enumerate(candidates):
        if cb:
            cb(i, len(candidates), "龙虎榜 %s" % key)
        try:
            payload = build_lhb_payload(client, key)
        except LookupError as exc:
            log.info("跳过 %s", exc)
            continue
        _save_lhb_payload(payload)
        saved.append(payload["date"])
        saved_payloads.append(payload)
        total_stocks += payload["count"]
        if len(saved) >= days:
            break
    if not saved:
        raise RuntimeError("最近交易日都没有可用的龙虎榜数据（top_list 返回为空）")
    by_date = {p["date"]: p for p in saved_payloads}
    saved.sort(reverse=True)
    return {
        "source": "lhb",
        "dates": saved,
        "stocks": total_stocks,
        "latest_date": saved[0],
        "latest_count": by_date[saved[0]]["count"],
    }


# ---------------- 两融（margin_detail） ----------------

def _margin_paths():
    daily = os.path.join(alert_data.DATA_ROOT, "margin", "daily")
    by_code = os.path.join(daily, "by_code")
    os.makedirs(by_code, exist_ok=True)
    return daily, by_code


def _csv_last_date(path):
    try:
        with open(path, "rb") as fp:
            fp.seek(0, os.SEEK_END)
            size = fp.tell()
            fp.seek(max(0, size - 256))
            lines = fp.read().decode("utf-8", "ignore").strip().splitlines()
        return lines[-1].split(",")[0] if lines else ""
    except OSError:
        return ""


def _append_margin_by_code(out, by_code_dir):
    """按代码分片落盘：新日期直接追加，回填/乱序则合并去重重写，重复日期跳过。"""
    for code, grp in out.groupby("code", sort=False):
        path = os.path.join(by_code_dir, "%s.csv" % code)
        part = grp[BY_CODE_COLS].sort_values("date")
        new_date = str(part["date"].iloc[-1])
        if not os.path.exists(path):
            part.to_csv(path, index=False, encoding="utf-8")
            continue
        last = _csv_last_date(path)
        if last and new_date == last:
            continue
        if last and new_date > last:
            part.to_csv(path, mode="a", header=False, index=False, encoding="utf-8")
            continue
        old = pd.read_csv(path, dtype={"date": str})
        merged = pd.concat([old, part], ignore_index=True).drop_duplicates("date", keep="last").sort_values("date")
        _write_csv(path, merged)


def _normalize_margin(df, key):
    ts = df["ts_code"].astype(str)
    out = pd.DataFrame({
        "date": _iso(key),
        "code": ts.str.split(".").str[0].str.zfill(6),
        "ts_code": ts,
    })
    for col in ("rzye", "rzmre", "rzche", "rqye", "rqyl", "rqmcl", "rqchl", "rzrqye"):
        out[col] = pd.to_numeric(_series(df, col, 0.0), errors="coerce").fillna(0.0)
    out["rzjme"] = out["rzmre"] - out["rzche"]
    return out[MARGIN_COLS].drop_duplicates("code", keep="last").reset_index(drop=True)


def refresh_margin(trade_date=None, client=None, days=6, cb=None):
    """刷新全市场两融快照（margin_detail）。

    Tushare 两融为次日早间发布：21:30 日更时最新交易日往往尚未出，因此按最近 days 个
    交易日回溯，把本地 meta 里尚未落盘的已发布日期补齐（通常只补 1 天）。
    """
    client = client or _tushare_client()
    daily_dir, by_code_dir = _margin_paths()
    meta_path = os.path.join(daily_dir, "meta.json")
    meta = alert_data._load_json(meta_path, {}) or {}
    known = set(meta.get("dates") or [])
    candidates = _resolve_trade_days(client, _base_date(trade_date), days)
    saved, counts = [], {}
    for i, key in enumerate(candidates):
        if key in known:
            continue
        if cb:
            cb(i, len(candidates), "两融明细 %s" % key)
        part = paginate(client, "margin_detail", trade_date=key)
        if part is None or part.empty:
            continue
        out = _normalize_margin(part, key)
        _write_csv(os.path.join(daily_dir, "margin_%s.csv" % key), out)
        _append_margin_by_code(out, by_code_dir)
        saved.append(key)
        counts[key] = int(len(out))

    all_dates = sorted(
        (name[7:-4] for name in os.listdir(daily_dir) if name.startswith("margin_") and name.endswith(".csv")),
        reverse=True,
    ) if os.path.isdir(daily_dir) else []
    latest_key = all_dates[0] if all_dates else ""
    if saved or not meta:
        new_meta = {
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "date": _iso(latest_key),
            "latest_key": latest_key,
            "last_rows": counts.get(latest_key, meta.get("last_rows")),
            "dates": all_dates[:200],
            "source": "tushare margin_detail",
        }
        alert_data._save_json(meta_path, new_meta)
        meta = new_meta
    _prune_dir_files(daily_dir, "margin_", ".csv", 130)
    return {
        "source": "margin",
        "saved": saved,
        "latest": _iso(latest_key),
        "rows": counts.get(latest_key) if latest_key in counts else meta.get("last_rows"),
    }


# ---------------- 限售解禁（share_float） ----------------

def refresh_share_float(trade_date=None, client=None, ahead_days=90, cb=None):
    """抓取未来 ahead_days 天内（含当日）的解禁记录，按 股票+解禁日 汇总。"""
    client = client or _tushare_client()
    base = _base_date(trade_date)
    ahead_days = max(1, min(int(ahead_days or 90), 365))
    end = base + timedelta(days=ahead_days)
    names = load_names(client)
    frames = []
    day, probes = base, 0
    while day <= end:
        if day.weekday() < 5:  # 周末一般无解禁事件，省调用次数
            probes += 1
            if cb:
                cb(probes, ahead_days, "限售解禁 %s" % day.strftime("%Y%m%d"))
            df = client.call("share_float", float_date=day.strftime("%Y%m%d"))
            if df is not None and not df.empty:
                frames.append(df)
        day += timedelta(days=1)

    out = pd.DataFrame(columns=SHARE_FLOAT_COLS)
    if frames:
        raw = pd.concat(frames, ignore_index=True)
        raw["ts_code"] = raw["ts_code"].astype(str)
        raw["float_date"] = _series(raw, "float_date").map(_iso)
        raw["float_share"] = pd.to_numeric(_series(raw, "float_share", 0.0), errors="coerce").fillna(0.0)
        raw["float_ratio"] = pd.to_numeric(_series(raw, "float_ratio", 0.0), errors="coerce").fillna(0.0)
        raw["holder_name"] = _series(raw, "holder_name").fillna("").astype(str)
        raw["share_type"] = _series(raw, "share_type").fillna("").astype(str)
        # 同一股东可能在多个公告日重复列出（早期预测 / 最新公告），同一 股票+解禁日+
        # 股东+类型 只保留最新公告一条，否则解禁股数与占比会重复累加超过 100%。
        raw["ann_date"] = _series(raw, "ann_date").map(_iso)
        raw["_key"] = raw["holder_name"].str.strip()
        blank = raw["_key"] == ""
        raw.loc[blank, "_key"] = "__row" + raw.index[blank].astype(str)
        raw = (raw.sort_values("ann_date")
                  .drop_duplicates(["ts_code", "float_date", "_key", "share_type"], keep="last"))
        rows = []
        for (ts_code, fdate), grp in raw.groupby(["ts_code", "float_date"], sort=False):
            holders, types = [], []
            for h in grp["holder_name"].tolist():
                h = str(h).strip()
                if h and h not in holders:
                    holders.append(h)
            for t in grp["share_type"].tolist():
                t = str(t).strip()
                if t and t not in types:
                    types.append(t)
            share = float(grp["float_share"].sum())
            ratio = float(grp["float_ratio"].sum())
            rows.append({
                "code": ts_code.split(".")[0].zfill(6),
                "name": names.get(ts_code, ""),
                "ts_code": ts_code,
                "float_date": fdate,
                "float_share": round(share, 0),
                "float_share_wan": round(share / 10000.0, 2),
                "float_ratio": round(ratio, 4),
                "holder_count": len(holders),
                "holders": "、".join(holders[:5]) + ("等%d名" % len(holders) if len(holders) > 5 else ""),
                "share_types": "/".join(types),
            })
        out = pd.DataFrame(rows, columns=SHARE_FLOAT_COLS)
        out = out.sort_values(["float_date", "float_ratio"], ascending=[True, False]).reset_index(drop=True)

    payload = {
        "source": "share_float",
        "fetch_date": base.isoformat(),
        "window": {"from": base.isoformat(), "to": end.isoformat()},
        "fetch_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": int(len(out)),
        "items": _records(out),
    }
    _write_refdata("share_float", out, payload)
    return {"source": "share_float", "count": int(len(out)), "window": payload["window"]}


# ---------------- 股份回购（repurchase） ----------------

def refresh_repurchase(trade_date=None, client=None, lookback_days=90, cb=None):
    """抓取近 lookback_days 天的回购公告（按公告日 ann_date 窗口）。"""
    client = client or _tushare_client()
    base = _base_date(trade_date)
    lookback_days = max(1, min(int(lookback_days or 90), 365))
    start = base - timedelta(days=lookback_days)
    s_key, e_key = start.strftime("%Y%m%d"), base.strftime("%Y%m%d")
    if cb:
        cb(0, 1, "股份回购 %s~%s" % (s_key, e_key))
    df = paginate(client, "repurchase", start_date=s_key, end_date=e_key)
    names = load_names(client)
    out = pd.DataFrame(columns=REPURCHASE_COLS)
    if df is not None and not df.empty:
        ts = df["ts_code"].astype(str)
        out = pd.DataFrame({
            "code": ts.str.split(".").str[0].str.zfill(6),
            "name": ts.map(lambda c: names.get(c, "")),
            "ts_code": ts,
            "ann_date": _series(df, "ann_date").map(_iso),
            "end_date": _series(df, "end_date").map(_iso),
            "proc": _series(df, "proc").fillna("").astype(str),
            "exp_date": _series(df, "exp_date").map(_iso),
            "vol": pd.to_numeric(_series(df, "vol"), errors="coerce"),
            "amount": pd.to_numeric(_series(df, "amount"), errors="coerce"),
            "high_limit": pd.to_numeric(_series(df, "high_limit"), errors="coerce"),
            "low_limit": pd.to_numeric(_series(df, "low_limit"), errors="coerce"),
        })
        out["amount_wan"] = (out["amount"].fillna(0.0) / 10000.0).round(2)
        out = out[REPURCHASE_COLS]
        out = out.sort_values(["ann_date", "amount_wan"], ascending=[False, False])
        out = out.drop_duplicates(["code", "ann_date", "proc"], keep="first").reset_index(drop=True)

    payload = {
        "source": "repurchase",
        "fetch_date": base.isoformat(),
        "window": {"from": start.isoformat(), "to": base.isoformat()},
        "fetch_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": int(len(out)),
        "items": _records(out),
    }
    _write_refdata("repurchase", out, payload)
    return {"source": "repurchase", "count": int(len(out)), "window": payload["window"]}


# ---------------- 股东增减持（stk_holdertrade） ----------------

def refresh_holdertrade(trade_date=None, client=None, lookback_days=90, cb=None):
    """抓取近 lookback_days 天的股东/高管增减持公告。"""
    client = client or _tushare_client()
    base = _base_date(trade_date)
    lookback_days = max(1, min(int(lookback_days or 90), 365))
    start = base - timedelta(days=lookback_days)
    s_key, e_key = start.strftime("%Y%m%d"), base.strftime("%Y%m%d")
    if cb:
        cb(0, 1, "股东增减持 %s~%s" % (s_key, e_key))
    df = paginate(client, "stk_holdertrade", start_date=s_key, end_date=e_key)
    names = load_names(client)
    out = pd.DataFrame(columns=HOLDERTRADE_COLS)
    if df is not None and not df.empty:
        ts = df["ts_code"].astype(str)
        out = pd.DataFrame({
            "code": ts.str.split(".").str[0].str.zfill(6),
            "name": ts.map(lambda c: names.get(c, "")),
            "ts_code": ts,
            "ann_date": _series(df, "ann_date").map(_iso),
            "holder_name": _series(df, "holder_name").fillna("").astype(str),
            "holder_type": _series(df, "holder_type").fillna("").astype(str),
            "in_de": _series(df, "in_de").fillna("").astype(str).str.upper(),
            "change_vol": pd.to_numeric(_series(df, "change_vol"), errors="coerce"),
            "change_ratio": pd.to_numeric(_series(df, "change_ratio"), errors="coerce"),
            "after_share": pd.to_numeric(_series(df, "after_share"), errors="coerce"),
            "after_ratio": pd.to_numeric(_series(df, "after_ratio"), errors="coerce"),
            "avg_price": pd.to_numeric(_series(df, "avg_price"), errors="coerce"),
            "total_share": pd.to_numeric(_series(df, "total_share"), errors="coerce"),
        })
        out = out[HOLDERTRADE_COLS]
        out = out.sort_values(["ann_date", "change_ratio"], ascending=[False, False]).reset_index(drop=True)

    payload = {
        "source": "holdertrade",
        "fetch_date": base.isoformat(),
        "window": {"from": start.isoformat(), "to": base.isoformat()},
        "fetch_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": int(len(out)),
        "items": _records(out),
    }
    _write_refdata("holdertrade", out, payload)
    return {"source": "holdertrade", "count": int(len(out)), "window": payload["window"]}


# ---------------- 股权质押（pledge_stat） ----------------

def refresh_pledge_stat(trade_date=None, client=None, cb=None):
    """全市场最新一期质押统计（按交易日分页，按股票保留最新 end_date）。"""
    client = client or _tushare_client()
    candidates = _resolve_trade_days(client, _base_date(trade_date), 5)
    df, key = pd.DataFrame(), ""
    for i, k in enumerate(candidates):
        if cb:
            cb(i, len(candidates), "股权质押 %s" % k)
        part = paginate(client, "pledge_stat", trade_date=k)
        if part is not None and not part.empty:
            df, key = part, k
            break
    if df.empty:
        raise RuntimeError("最近交易日无质押统计数据（pledge_stat 返回为空）")
    names = load_names(client)
    ts = df["ts_code"].astype(str)
    out = pd.DataFrame({
        "code": ts.str.split(".").str[0].str.zfill(6),
        "name": ts.map(lambda c: names.get(c, "")),
        "ts_code": ts,
        "end_date": _series(df, "end_date").map(_iso),
        "pledge_count": pd.to_numeric(_series(df, "pledge_count"), errors="coerce"),
        "unrest_pledge": pd.to_numeric(_series(df, "unrest_pledge"), errors="coerce"),
        "rest_pledge": pd.to_numeric(_series(df, "rest_pledge"), errors="coerce"),
        "total_share": pd.to_numeric(_series(df, "total_share"), errors="coerce"),
        "pledge_ratio": pd.to_numeric(_series(df, "pledge_ratio"), errors="coerce"),
    })[PLEDGE_COLS]
    out = out.sort_values(["ts_code", "end_date"], ascending=[True, False]).drop_duplicates("ts_code", keep="first")
    out = out.sort_values("pledge_ratio", ascending=False).reset_index(drop=True)

    payload = {
        "source": "pledge_stat",
        "fetch_date": _iso(key),
        "fetch_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": int(len(out)),
        "items": _records(out),
    }
    _write_refdata("pledge_stat", out, payload)
    return {"source": "pledge_stat", "date": _iso(key), "count": int(len(out))}


# ---------------- 更名记录 / ST 列表（namechange） ----------------

ST_COLS = ["code", "name", "ts_code", "start_date", "ann_date", "change_reason", "source"]


def _build_st_files(namechange_df, names, base):
    ref_root = alert_data.REFDATA_ROOT
    os.makedirs(ref_root, exist_ok=True)
    hist = pd.DataFrame(columns=NAMECHANGE_COLS)
    if namechange_df is not None and not namechange_df.empty:
        mask = namechange_df["name"].astype(str).str.upper().str.contains("ST", na=False)
        hist = namechange_df[mask].copy()
    _write_csv(os.path.join(ref_root, "st_history.csv"), hist)

    base_iso = base.isoformat()
    active_rows = []
    if not hist.empty:
        end_col = hist["end_date"].astype(str)
        cur = hist[(end_col == "") | (end_col >= base_iso)]
        cur = cur.sort_values("start_date", ascending=False).drop_duplicates("ts_code", keep="first")
        for rec in cur.to_dict("records"):
            active_rows.append({
                "code": rec["code"], "name": rec["name"], "ts_code": rec["ts_code"],
                "start_date": rec.get("start_date", ""), "ann_date": rec.get("ann_date", ""),
                "change_reason": rec.get("change_reason", ""), "source": "namechange",
            })
    known = {r["ts_code"] for r in active_rows}
    for ts_code, nm in (names or {}).items():
        if "ST" in str(nm).upper() and ts_code not in known:
            active_rows.append({
                "code": str(ts_code).split(".")[0].zfill(6), "name": str(nm), "ts_code": str(ts_code),
                "start_date": "", "ann_date": "", "change_reason": "当前证券名称含ST", "source": "security",
            })
    active = pd.DataFrame(active_rows, columns=ST_COLS)
    _write_csv(os.path.join(ref_root, "st_list.csv"), active)
    return {"active": int(len(active)), "history": int(len(hist))}


def refresh_namechange(trade_date=None, client=None, years=2, cb=None):
    """抓取近 years 年更名记录，并派生 st_list.csv / st_history.csv。"""
    client = client or _tushare_client()
    base = _base_date(trade_date)
    start = base - timedelta(days=int(years * 366))
    s_key, e_key = start.strftime("%Y%m%d"), base.strftime("%Y%m%d")
    if cb:
        cb(0, 1, "更名记录 %s~%s" % (s_key, e_key))
    df = paginate(client, "namechange", start_date=s_key, end_date=e_key)
    out = pd.DataFrame(columns=NAMECHANGE_COLS)
    if df is not None and not df.empty:
        ts = df["ts_code"].astype(str)
        out = pd.DataFrame({
            "code": ts.str.split(".").str[0].str.zfill(6),
            "name": _series(df, "name").fillna("").astype(str),
            "ts_code": ts,
            "start_date": _series(df, "start_date").map(_iso),
            "end_date": _series(df, "end_date").map(_iso),
            "ann_date": _series(df, "ann_date").map(_iso),
            "change_reason": _series(df, "change_reason").fillna("").astype(str),
        })[NAMECHANGE_COLS]
        out = out.sort_values(["start_date", "ann_date"], ascending=[False, False])
        out = out.drop_duplicates(["ts_code", "start_date", "name"], keep="first").reset_index(drop=True)

    payload = {
        "source": "namechange",
        "fetch_date": base.isoformat(),
        "window": {"from": start.isoformat(), "to": base.isoformat()},
        "fetch_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": int(len(out)),
        "items": _records(out),
    }
    _write_refdata("namechange", out, payload)
    names = load_names(client)
    st_info = _build_st_files(out, names, base)
    return {"source": "namechange", "count": int(len(out)), "st_active": st_info["active"], "st_history": st_info["history"]}


# ---------------- 沪深港通成分（hs_const） ----------------

def refresh_hs_const(trade_date=None, client=None, cb=None):
    client = client or _tushare_client()
    frames = []
    for hs_type in ("SH", "SZ"):
        if cb:
            cb(0, 2, "沪深港通成分 %s" % hs_type)
        df = client.call("hs_const", hs_type=hs_type)
        if df is not None and not df.empty:
            frames.append(df)
    if not frames:
        raise RuntimeError("hs_const 返回为空")
    raw = pd.concat(frames, ignore_index=True)
    names = load_names(client)
    ts = raw["ts_code"].astype(str)
    out = pd.DataFrame({
        "code": ts.str.split(".").str[0].str.zfill(6),
        "name": ts.map(lambda c: names.get(c, "")),
        "ts_code": ts,
        "hs_type": _series(raw, "hs_type").fillna("").astype(str),
        "in_date": _series(raw, "in_date").map(_iso),
        "out_date": _series(raw, "out_date").map(_iso),
        "is_new": pd.to_numeric(_series(raw, "is_new"), errors="coerce"),
    })[HS_CONST_COLS]
    out = out.drop_duplicates(["ts_code", "hs_type"], keep="last").sort_values(["hs_type", "code"]).reset_index(drop=True)
    base = _base_date(trade_date)
    payload = {
        "source": "hs_const",
        "fetch_date": base.isoformat(),
        "fetch_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": int(len(out)),
        "items": _records(out),
    }
    _write_refdata("hs_const", out, payload)
    return {"source": "hs_const", "count": int(len(out))}


# ---------------- 汇总 ----------------

def _refresh_northbound(client):
    import fetch_northbound
    return fetch_northbound.refresh_northbound(client=client)


STEPS = [
    ("lhb", lambda client, base: refresh_lhb(base, client, days=1)),
    ("margin", lambda client, base: refresh_margin(base, client)),
    ("share_float", lambda client, base: refresh_share_float(base, client)),
    ("repurchase", lambda client, base: refresh_repurchase(base, client)),
    ("holdertrade", lambda client, base: refresh_holdertrade(base, client)),
    ("pledge_stat", lambda client, base: refresh_pledge_stat(base, client)),
    ("namechange", lambda client, base: refresh_namechange(base, client)),
    ("hs_const", lambda client, base: refresh_hs_const(base, client)),
    ("northbound", lambda client, base: _refresh_northbound(client)),
]


def refresh_all(trade_date=None, client=None, only=None):
    """每日更新/手动调用入口：各步独立 try/except，单步失败不影响其他步骤。"""
    client = client or _tushare_client()
    base = _base_date(trade_date)
    wanted = set(only) if only else None
    result = {}
    for name, fn in STEPS:
        if wanted is not None and name not in wanted:
            continue
        try:
            result[name] = fn(client, base)
            log.info("参考数据 %s 完成：%s", name, json.dumps(result[name], ensure_ascii=False, default=str)[:200])
        except Exception as exc:  # noqa: BLE001
            log.warning("参考数据 %s 刷新失败（不影响主流程）：%s", name, exc)
            result[name] = {"error": str(exc)}
    return result


def main():
    parser = argparse.ArgumentParser(description="Tushare 参考数据接入（龙虎榜/两融/解禁/回购/增减持/质押/更名/北向）")
    parser.add_argument("--date", default="", help="基准交易日 YYYYMMDD，默认今天")
    parser.add_argument("--only", default="", help="只跑指定步骤，逗号分隔：%s" % ",".join(n for n, _ in STEPS))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    only = [x.strip() for x in args.only.split(",") if x.strip()] or None
    if only:
        valid = {n for n, _ in STEPS}
        bad = [x for x in only if x not in valid]
        if bad:
            logging.error("未知步骤：%s（可选：%s）", bad, ",".join(sorted(valid)))
            return 2
    result = refresh_all(args.date or None, only=only)
    logging.info("完成：%s", json.dumps(result, ensure_ascii=False, default=str))
    errors = [k for k, v in result.items() if isinstance(v, dict) and v.get("error")]
    return 1 if errors and len(errors) == len(result) else 0


if __name__ == "__main__":
    sys.exit(main())

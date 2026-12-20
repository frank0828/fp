# -*- coding: utf-8 -*-
"""下载北向（陆股通）季度持股快照，供「北向选股」（pyapi/services/northsel.py）使用。

2024-08-18 信息披露改革后，个股沪深股通持股由每日披露改为季度披露，Tushare hk_hold
仅在季末交易日有 A 股持股快照（exchange=SH/SZ）。northsel 需要最近两季的
holdings_YYYYMMDD.csv，此前仓库缺少该下载脚本导致北向选股无法工作。

输出（<数据目录> = FUPAN_DATA_ROOT，默认仓库上一级 data）：
    northbound/holdings_YYYYMMDD.csv   columns: code(6位), name, ts_code, vol(股), ratio(%)
    northbound/meta.json               {fetched_at, dates, source, note}

用法：
    python fetch_northbound.py            # 只补缺失的最近两季快照
    python fetch_northbound.py --force    # 强制重下最近两季
"""
import argparse
import json
import logging
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
PACKAGE_ROOT = HERE.parent
for _p in (str(PACKAGE_ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from sync_mysql_data import data_root  # noqa: E402

log = logging.getLogger(__name__)
A_SHARE_RE = re.compile(r"^\d{6}\.(SH|SZ)$")
QUARTER_END_DAY = {3: 31, 6: 30, 9: 30, 12: 31}


def _tushare_client():
    """优先复用 daily_update 运行时的 TushareClient，避免重复初始化。"""
    import __main__
    if hasattr(__main__, "TushareClient"):
        return __main__.TushareClient()
    from daily_update import TushareClient
    return TushareClient()


def northbound_dir() -> Path:
    path = data_root() / "northbound"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _quarter_ends(count=4, today=None):
    """最近 count 个已到来的季末自然日（新→旧）。"""
    today = today or date.today()
    ends = []
    idx = (today.month - 1) // 3
    year = today.year
    while len(ends) < count:
        month = (idx % 4 + 1) * 3
        yy = year + idx // 4
        d = date(yy, month, QUARTER_END_DAY[month])
        if d <= today:
            ends.append(d)
        idx -= 1
    return ends


def _quarter_trade_dates(client, ends):
    """季末自然日 → 该季最后一个交易日（YYYYMMDD，新→旧）。"""
    if not ends:
        return []
    start = (min(ends) - timedelta(days=20)).strftime("%Y%m%d")
    end = max(ends).strftime("%Y%m%d")
    cal = client.call("trade_cal", exchange="SSE", start_date=start, end_date=end)
    if cal is None or cal.empty:
        return []
    cal = cal[pd.to_numeric(cal["is_open"], errors="coerce") == 1]
    opens = sorted(str(v) for v in cal["cal_date"].tolist())
    out = []
    for e in ends:
        ds = e.strftime("%Y%m%d")
        cand = [d for d in opens if d <= ds]
        if cand and cand[-1] not in out:
            out.append(cand[-1])
    return out


def _save_meta(target: Path):
    dates = sorted(
        (p.stem.split("_", 1)[1] for p in target.glob("holdings_*.csv")),
        reverse=True,
    )
    meta = {
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "dates": dates[:8],
        "source": "tushare hk_hold（季度披露）",
        "note": "2024-08-18 改革后个股北向持股改为季度披露，仅季末交易日有快照；"
                "holdings_YYYYMMDD.csv 列为 code,name,ts_code,vol,ratio。",
    }
    tmp = target / "meta.json.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target / "meta.json")
    return meta


def refresh_northbound(client=None, force=False):
    """补齐最近两季北向持股快照。两季文件已存在时不发任何业务请求（仅读日历）。"""
    client = client or _tushare_client()
    target = northbound_dir()
    ends = _quarter_ends(4)[:2]
    dates = _quarter_trade_dates(client, ends)
    if not dates:
        raise RuntimeError("无法确定最近季末交易日（trade_cal 返回为空）")
    existing = {p.stem.split("_", 1)[1] for p in target.glob("holdings_*.csv")}
    need = [d for d in dates if force or d not in existing]
    if not need:
        meta = _save_meta(target)
        return {"source": "northbound", "dates": dates, "fetched": [], "skipped": True,
                "meta_dates": meta.get("dates")}

    names = {}
    try:
        from fetch_moneyflow_tushare import load_names
        names = load_names(client) or {}
    except Exception as exc:  # noqa: BLE001
        log.warning("读取股票名称失败（北向快照名称回退 hk_hold 原始值）：%s", exc)

    fetched = []
    for key in need:
        frames = []
        for exchange in ("SH", "SZ"):
            df = client.call("hk_hold", trade_date=key, exchange=exchange)
            if df is not None and not df.empty:
                frames.append(df)
        if not frames:
            log.warning("hk_hold %s 无数据（该季快照可能尚未披露）", key)
            continue
        raw = pd.concat(frames, ignore_index=True)
        ts = raw["ts_code"].astype(str)
        raw = raw[ts.str.match(A_SHARE_RE)].copy()
        if raw.empty:
            continue
        ts = raw["ts_code"].astype(str)
        out = pd.DataFrame({
            "code": ts.str.split(".").str[0].str.zfill(6),
            "name": ts.map(lambda c: names.get(c) or ""),
            "ts_code": ts,
            "vol": pd.to_numeric(raw["vol"], errors="coerce").fillna(0).astype("int64"),
            "ratio": pd.to_numeric(raw["ratio"], errors="coerce").fillna(0.0),
        })
        missing_name = out["name"].astype(str) == ""
        if missing_name.any() and "name" in raw.columns:
            out.loc[missing_name, "name"] = raw.loc[missing_name, "name"].astype(str)
        out = out.drop_duplicates("code", keep="last").sort_values("code").reset_index(drop=True)
        csv_path = target / ("holdings_%s.csv" % key)
        tmp = target / ("holdings_%s.csv.tmp" % key)
        out.to_csv(tmp, index=False, encoding="utf-8")
        tmp.replace(csv_path)
        fetched.append(key)
        log.info("北向持股快照已写入 %s：%d 只 A 股", csv_path.name, len(out))

    meta = _save_meta(target)
    return {
        "source": "northbound",
        "dates": meta.get("dates", [])[:2],
        "fetched": fetched,
        "skipped": False,
        "meta_dates": meta.get("dates"),
    }


def main():
    parser = argparse.ArgumentParser(description="下载北向（陆股通）季度持股快照（北向选股数据源）")
    parser.add_argument("--force", action="store_true", help="强制重下最近两季快照")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        result = refresh_northbound(force=args.force)
    except Exception as exc:  # noqa: BLE001
        logging.error("北向持股下载失败：%s", exc)
        return 1
    logging.info("完成：%s", json.dumps(result, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())

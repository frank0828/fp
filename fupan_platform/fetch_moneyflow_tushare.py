# -*- coding: utf-8 -*-
"""下载全市场个股资金流快照，供「板块热度」使用。

输出（<数据目录> = FUPAN_DATA_ROOT，默认仓库上一级 data）：
    moneyflow/moneyflow_YYYYMMDD.csv   逐股快照，列契约见下方 COLUMNS
    moneyflow/latest.json              {"file": ..., "date": ...}
    moneyflow/meta.json                {"fetched_at": ..., "rows": ...}
    moneyflow/raw/                     每日原始数据缓存，重跑不再消耗额度

列契约与 pyapi/services/bkhot.py 的 PERIOD_COLS 一一对应：
    当日  main_net pct main_pct amount super_net large_net mid_net small_net
    5 日  main_net5 pct5 main_pct5 super_net5 large_net5 mid_net5 small_net5
    10 日 main_net10 pct10 main_pct10 super_net10 large_net10 mid_net10 small_net10
金额一律「元」，比例一律「百分数」。

数据源：
    moneyflow  分档买卖金额（万元），main_net = 超大单 + 大单净额
    daily      pct_chg 与 amount（千元）
moneyflow 接口需 2000 积分；一次刷新约 (days + 1) × 2 次调用。
"""
import argparse
import json
import logging
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
PACKAGE_ROOT = HERE.parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from sync_mysql_data import data_root  # noqa: E402

log = logging.getLogger(__name__)


def _tushare_client():
    """构造函数：daily_update 作为 __main__ 运行时直接复用其 TushareClient，
    避免把整份模块（模块级加载 pandas/数据源）再导入一遍。"""
    import __main__
    if hasattr(__main__, "TushareClient"):
        return __main__.TushareClient()
    from daily_update import TushareClient
    return TushareClient()

# moneyflow 金额单位是万元，daily.amount 单位是千元（与 daily_update.normalize_kline 一致）
MF_AMOUNT_UNIT = 10000.0
DAILY_AMOUNT_UNIT = 1000.0
PAGE = 6000

DAY_COLS = ["main_net", "pct", "main_pct", "amount",
            "super_net", "large_net", "mid_net", "small_net"]
SUM_COLS = ["main_net", "super_net", "large_net", "mid_net", "small_net"]
COLUMNS = (["code", "name", "date"] + DAY_COLS
           + ["main_net5", "pct5", "main_pct5", "super_net5", "large_net5", "mid_net5", "small_net5"]
           + ["main_net10", "pct10", "main_pct10", "super_net10", "large_net10", "mid_net10", "small_net10"])


def moneyflow_dir() -> Path:
    path = data_root() / "moneyflow"
    path.mkdir(parents=True, exist_ok=True)
    return path


def raw_dir() -> Path:
    path = moneyflow_dir() / "raw"
    path.mkdir(parents=True, exist_ok=True)
    return path


def call_all(client, api, **params) -> pd.DataFrame:
    """按 6000 行分页取全市场，避免单次行数上限截断。"""
    frames = []
    offset = 0
    while True:
        df = client.call(api, offset=offset, limit=PAGE, **params)
        if df is None or df.empty:
            break
        frames.append(df)
        if len(df) < PAGE:
            break
        offset += PAGE
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def recent_trade_dates(client, end: date, count: int):
    """截止 end 的最近 count 个交易日（升序）。"""
    start = (end - timedelta(days=count * 3 + 20)).strftime("%Y%m%d")
    cal = client.call("trade_cal", exchange="SSE", start_date=start, end_date=end.strftime("%Y%m%d"))
    if cal is None or cal.empty:
        raise RuntimeError("trade_cal 返回为空，无法确定交易日")
    cal = cal[pd.to_numeric(cal["is_open"], errors="coerce") == 1]
    days = sorted(str(value) for value in cal["cal_date"].tolist())
    if len(days) < count:
        raise RuntimeError("可用交易日不足 %d 天（只拿到 %d 天）" % (count, len(days)))
    return days[-count:]


def load_day(client, key: str, use_cache: bool = True):
    """取单日原始数据，优先读本地缓存，避免重复消耗 Tushare 额度。"""
    mf_path = raw_dir() / ("moneyflow_%s.csv" % key)
    dl_path = raw_dir() / ("daily_%s.csv" % key)
    if use_cache and mf_path.exists() and dl_path.exists():
        mf = pd.read_csv(mf_path, dtype={"ts_code": str})
        dl = pd.read_csv(dl_path, dtype={"ts_code": str})
        return mf, dl
    mf = call_all(client, "moneyflow", trade_date=key)
    dl = call_all(client, "daily", trade_date=key)
    if mf.empty or dl.empty:
        raise LookupError("%s 尚未发布（moneyflow %d 行 / daily %d 行）" % (key, len(mf), len(dl)))
    mf.to_csv(mf_path, index=False, encoding="utf-8")
    dl.to_csv(dl_path, index=False, encoding="utf-8")
    return mf, dl


def day_frame(mf: pd.DataFrame, dl: pd.DataFrame, key: str) -> pd.DataFrame:
    """单日：分档净额换算成元，并对齐 pct / amount。"""
    m = mf.copy()
    for col in ("buy_elg_amount", "sell_elg_amount", "buy_lg_amount", "sell_lg_amount",
                "buy_md_amount", "sell_md_amount", "buy_sm_amount", "sell_sm_amount"):
        if col not in m.columns:
            m[col] = 0.0
        m[col] = pd.to_numeric(m[col], errors="coerce").fillna(0.0)
    out = pd.DataFrame({
        "ts_code": m["ts_code"].astype(str),
        "super_net": (m["buy_elg_amount"] - m["sell_elg_amount"]) * MF_AMOUNT_UNIT,
        "large_net": (m["buy_lg_amount"] - m["sell_lg_amount"]) * MF_AMOUNT_UNIT,
        "mid_net": (m["buy_md_amount"] - m["sell_md_amount"]) * MF_AMOUNT_UNIT,
        "small_net": (m["buy_sm_amount"] - m["sell_sm_amount"]) * MF_AMOUNT_UNIT,
    })
    out["main_net"] = out["super_net"] + out["large_net"]

    d = dl[["ts_code", "pct_chg", "amount"]].copy()
    d["ts_code"] = d["ts_code"].astype(str)
    d["amount"] = pd.to_numeric(d["amount"], errors="coerce") * DAILY_AMOUNT_UNIT
    d["pct"] = pd.to_numeric(d["pct_chg"], errors="coerce")
    out = out.merge(d[["ts_code", "pct", "amount"]], on="ts_code", how="inner")

    out["main_pct"] = out["main_net"] / out["amount"].where(out["amount"] > 0) * 100.0
    out["date"] = key
    out["code"] = out["ts_code"].str.split(".").str[0].str.zfill(6)
    return out


def period_frame(frames, days: int, suffix: str) -> pd.DataFrame:
    """近 N 个交易日累计：金额求和，涨跌幅按复利，净占比=Σ净额/Σ成交额。"""
    sub = frames[-days:]
    if len(sub) < days:
        return pd.DataFrame(columns=[c + suffix for c in SUM_COLS] + ["pct" + suffix, "main_pct" + suffix])
    cat = pd.concat([f[["code"] + SUM_COLS + ["pct", "amount"]] for f in sub], ignore_index=True)
    cat = cat.set_index("code")
    total = cat.groupby(level=0)[SUM_COLS + ["amount"]].sum()
    grown = cat.assign(rate=1.0 + pd.to_numeric(cat["pct"], errors="coerce").fillna(0.0) / 100.0)
    total["pct" + suffix] = (grown.groupby(level=0)["rate"].prod() - 1.0) * 100.0
    total["main_pct" + suffix] = total["main_net"] / total["amount"].where(total["amount"] > 0) * 100.0
    total = total.rename(columns={c: c + suffix for c in SUM_COLS})
    return total[[c + suffix for c in SUM_COLS] + ["pct" + suffix, "main_pct" + suffix]]


def load_names(client) -> dict:
    """股票名称：优先用本地 security 表，失败再问 Tushare。"""
    try:
        from pyapi import db
        if db.mysql_enabled():
            sec = db.read_security()
            if not sec.empty:
                return dict(zip(sec["ts_code"].astype(str), sec["name"].astype(str)))
    except Exception as exc:  # noqa: BLE001
        log.warning("读取本地 security 表失败，改用 stock_basic：%s", exc)
    basic = client.call("stock_basic", exchange="", list_status="L", fields="ts_code,name")
    if basic is None or basic.empty:
        return {}
    return dict(zip(basic["ts_code"].astype(str), basic["name"].astype(str)))


def write_snapshot(client, end: date, days: int, use_cache: bool = True) -> dict:
    """抓取、合成并落盘，返回摘要。"""
    need = max(days, 10)
    candidates = recent_trade_dates(client, end, need + 6)
    frames, keys = [], []
    for key in reversed(candidates):
        try:
            mf, dl = load_day(client, key, use_cache)
        except LookupError as exc:
            log.info("跳过 %s", exc)
            continue
        frames.append(day_frame(mf, dl, key))
        keys.append(key)
        if len(frames) >= need:
            break
    if not frames:
        raise RuntimeError("最近交易日都没有可用的资金流数据")
    frames.reverse()
    keys.reverse()

    latest = keys[-1]
    table = frames[-1].set_index("code")
    for span, suffix in ((5, "5"), (10, "10")):
        part = period_frame(frames, span, suffix)
        if not part.empty:
            table = table.join(part)
    table["date"] = latest

    names = load_names(client)
    table["name"] = [names.get(code + ".SZ") or names.get(code + ".SH") or names.get(code + ".BJ")
                     or names.get(label, "") for code, label in zip(table.index, table["ts_code"])]

    table = table.reset_index()
    table = table.reindex(columns=COLUMNS).fillna({"name": ""})
    table["name"] = table["name"].fillna("")
    for col in COLUMNS[3:]:
        if col in table.columns:
            table[col] = pd.to_numeric(table[col], errors="coerce")

    target = moneyflow_dir()
    csv_path = target / ("moneyflow_%s.csv" % latest)
    table.to_csv(csv_path, index=False, encoding="utf-8")
    (target / "latest.json").write_text(
        json.dumps({"file": csv_path.name, "date": latest}, ensure_ascii=False, indent=2), encoding="utf-8")
    meta = {
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "date": latest,
        "rows": int(len(table)),
        "days": len(keys),
        "first_day": keys[0],
        "source": "tushare moneyflow + daily",
        "file": csv_path.name,
    }
    (target / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    prune(target, keep=60)
    log.info("资金流快照已写入 %s：%d 只 × %d 个交易日", csv_path.name, len(table), len(keys))
    return meta


def prune(target: Path, keep: int = 60):
    """只保留最近 keep 个快照，避免目录无限增长。"""
    files = sorted(target.glob("moneyflow_*.csv"))
    for old in files[:-keep] if keep > 0 else []:
        try:
            old.unlink()
        except OSError:
            pass


def refresh_moneyflow(trade_date=None, client=None, days: int = 10, use_cache: bool = True) -> dict:
    """供 daily_update 调用：失败只抛异常，由调用方决定是否降级。"""
    if isinstance(trade_date, str) and trade_date:
        end = datetime.strptime(trade_date, "%Y%m%d").date()
    elif isinstance(trade_date, date):
        end = trade_date
    else:
        end = date.today()
    return write_snapshot(client or _tushare_client(), end, days, use_cache)


def main():
    parser = argparse.ArgumentParser(description="下载全市场个股资金流快照（板块热度数据源）")
    parser.add_argument("--date", default="", help="截止交易日 YYYYMMDD，默认今天")
    parser.add_argument("--days", type=int, default=10, help="区间累计天数，默认 10")
    parser.add_argument("--no-cache", action="store_true", help="忽略 raw 目录缓存，强制重新下载")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        meta = refresh_moneyflow(args.date, days=max(args.days, 10), use_cache=not args.no_cache)
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        logging.error("资金流下载失败：%s", text)
        if any(word in text for word in ("权限", "积分", "token", "Token")):
            logging.error("moneyflow 接口需要 2000 积分，请在 Tushare 个人中心确认权限。")
        return 1
    logging.info("完成：%s", json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

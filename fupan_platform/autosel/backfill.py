# -*- coding: utf-8 -*-
"""autosel · L6 回填校准。

每次运行先给「历史名单」补 T+1 表现（开盘溢价/收盘溢价/最大浮盈浮亏/是否涨停/
是否触发失效条件/3 日 5 日溢价），再按公式独立记账：

    20 日命中数、次日胜率、平均溢价、最大回撤 → 胜率 <45% 权重降 50%
    40 日胜率 <45% → 暂停该公式（需人工在 calibration.json 里恢复）

台账落在 `autosel_results/ledger.jsonl`，校准结果落在 `calibration.json`。
"""
import json
import os
from datetime import datetime

import pandas as pd

from . import config, panel

LEDGER = config.RESULTS_DIR / "ledger.jsonl"
CALIB = config.RESULTS_DIR / "calibration.json"

# 回测模式（--backtest）：台账与校准全部走独立文件，绝不碰实盘那一份。
# 实盘台账是可追溯的交易留痕；回测台账是事后补算，两者混在一起会让
# calibration() 拿已知答案去调权重。
_BACKTEST = False


def use_backtest(flag):
    """切换记账目标。True：写 ledger_backtest.jsonl / calibration_backtest.json。"""
    global _BACKTEST
    _BACKTEST = bool(flag)
    return _BACKTEST


def _ledger_path():
    return config.LEDGER_BACKTEST if _BACKTEST else LEDGER


def _calib_path():
    return config.CALIB_BACKTEST if _BACKTEST else CALIB

PRICE_COLS = ["code", "dt", "open", "high", "low", "close", "is_limit_up", "MA20"]


def _num(value):
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(out) else round(out, 4)


def read_ledger():
    path = _ledger_path()
    if not path.exists():
        return []
    records = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    return records


def write_ledger(records):
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    cutoff = None
    dates = sorted({r.get("date") for r in records if r.get("date")})
    if len(dates) > config.LEDGER_KEEP_DAYS:
        cutoff = dates[-config.LEDGER_KEEP_DAYS]
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "w", encoding="utf-8") as f:
        for record in records:
            if cutoff and (record.get("date") or "") < cutoff:
                continue
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    os.replace(temp, path)


def record_picks(picks, state, trade_date):
    """把当日名单写入台账（同一天同一只票不重复记账）。"""
    records = read_ledger()
    seen = {(r.get("date"), r.get("code")) for r in records}
    added = 0
    for item in picks:
        key = (trade_date, item["code"])
        if key in seen:
            continue
        records.append({
            "date": trade_date,
            "code": item["code"],
            "name": item["name"],
            "grade": item["grade"],
            "score": item["score"],
            "entry_close": item["entry_close"],
            "formulas": item.get("formulas") or [],
            "sector": item.get("sector"),
            "state": state.get("state"),
            "state_score": state.get("score"),
            "invalidate_if": item.get("invalidate_if"),
            "status": "pending",
            "open_premium": None,
            "close_premium": None,
            "max_gain": None,
            "max_dd": None,
            "limit_up": None,
            "invalidated": None,
            "premium_3d": None,
            "premium_5d": None,
            "filled_at": None,
        })
        seen.add(key)
        added += 1
    if added:
        write_ledger(records)
    return added


def _price_table(dates):
    if not dates:
        return {}
    frame = panel.load(sorted(dates), PRICE_COLS)
    table = {}
    for row in frame.to_dict("records"):
        table[(row.get("dt"), row.get("code"))] = row
    return table


def fill_pending(trade_date):
    """回填所有早于 trade_date 的待补记录；返回统计数据。"""
    records = read_ledger()
    pending = [r for r in records
               if r.get("status") != "done" and (r.get("date") or "") < trade_date]
    if not pending:
        return {"filled": 0, "pending": 0, "changed": False}

    needed = {}
    for record in pending:
        for offset in (1, 3, 5):
            day = panel.next_days(record["date"], offset)
            if day and day <= trade_date:
                needed.setdefault(day, set()).add(record["code"])
    table = _price_table(needed.keys())

    filled = 0
    for record in pending:
        code = record["code"]
        entry = _num(record.get("entry_close"))
        if entry in (None, 0):
            record["status"] = "invalid"
            continue
        d1 = panel.next_days(record["date"], 1)
        row1 = table.get((d1, code)) if d1 else None
        if row1:
            record["open_premium"] = _num((_num(row1.get("open")) or 0) / entry - 1)
            record["close_premium"] = _num((_num(row1.get("close")) or 0) / entry - 1)
            record["max_gain"] = _num((_num(row1.get("high")) or 0) / entry - 1)
            record["max_dd"] = _num((_num(row1.get("low")) or 0) / entry - 1)
            record["limit_up"] = bool(row1.get("is_limit_up"))
            ma20 = _num(row1.get("MA20"))
            close1 = _num(row1.get("close")) or 0
            record["invalidated"] = bool(close1 < entry * config.INVALIDATE_DROP
                                        or (ma20 is not None and close1 < ma20))
            filled += 1
        for offset, key in ((3, "premium_3d"), (5, "premium_5d")):
            day = panel.next_days(record["date"], offset)
            row = table.get((day, code)) if day else None
            if row:
                record[key] = _num((_num(row.get("close")) or 0) / entry - 1)
        if record.get("close_premium") is not None:
            record["status"] = "done"
            record["filled_at"] = datetime.now().isoformat(timespec="seconds")
        else:
            # T+1 还没出来（当日刚选完就是这种情况），下次运行继续补
            record["status"] = "pending"

    write_ledger(records)
    return {"filled": filled, "pending": len(pending) - filled, "changed": True}


def _agg(rows):
    if not rows:
        return None
    premiums = [r["close_premium"] for r in rows if r.get("close_premium") is not None]
    if not premiums:
        return None
    wins = sum(1 for value in premiums if value > 0)
    gains = [r["max_gain"] for r in rows if r.get("max_gain") is not None]
    drawdowns = [r["max_dd"] for r in rows if r.get("max_dd") is not None]
    return {
        "n": len(premiums),
        "win_rate": round(wins / len(premiums), 3),
        "avg_premium": round(sum(premiums) / len(premiums), 4),
        "avg_max_gain": round(sum(gains) / len(gains), 4) if gains else None,
        "max_drawdown": round(min(drawdowns), 4) if drawdowns else None,
        "limit_up_rate": round(sum(1 for r in rows if r.get("limit_up")) / len(rows), 3),
        "invalidate_rate": round(sum(1 for r in rows if r.get("invalidated")) / len(rows), 3),
    }


def _window(rows, window):
    dates = sorted({r["date"] for r in rows})
    keep = set(dates[-window:])
    return [r for r in rows if r["date"] in keep]


def statistics(records):
    done = [r for r in records if r.get("close_premium") is not None]
    if not done:
        return {"overall": None, "by_formula": {}, "by_state": {}, "sample": 0}

    by_formula = {}
    for record in done:
        for name in record.get("formulas") or []:
            by_formula.setdefault(name, []).append(record)
    by_state = {}
    for record in done:
        by_state.setdefault(record.get("state") or "-", []).append(record)

    detail = {}
    for name, rows in by_formula.items():
        detail[name] = {
            "all": _agg(rows),
            "w20": _agg(_window(rows, config.DEGRADE_WINDOW)),
            "w40": _agg(_window(rows, config.PAUSE_WINDOW)),
            "w60": _agg(_window(rows, 60)),
        }
    return {
        "overall": _agg(done),
        "overall_w20": _agg(_window(done, config.DEGRADE_WINDOW)),
        "by_formula": detail,
        "by_state": {key: _agg(rows) for key, rows in by_state.items()},
        "sample": len(done),
    }


def calibration(records):
    """由统计结果推导公式权重与暂停名单。"""
    stats = statistics(records)
    weights, paused = {}, []
    for name, detail in (stats.get("by_formula") or {}).items():
        w20 = (detail.get("w20") or {}).get("n") or 0
        rate20 = (detail.get("w20") or {}).get("win_rate")
        w40 = (detail.get("w40") or {}).get("n") or 0
        rate40 = (detail.get("w40") or {}).get("win_rate")
        factor = 1.0
        if w40 >= 15 and rate40 is not None and rate40 < config.WINRATE_DEGRADE:
            factor = 0.0
            paused.append(name)
        elif w20 >= 8 and rate20 is not None and rate20 < config.WINRATE_DEGRADE:
            factor = 0.5
        weights[name] = factor
    return stats, weights, paused


def save_calibration(state):
    records = read_ledger()
    stats, weights, paused = calibration(records)
    payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "version": config.VERSION,
        "weights": weights,
        "paused": paused,
        "stats": stats,
        "baseline": {
            "trade_date": state.get("trade_date"),
            "score": state.get("score"),
            "state": state.get("state"),
            "subs": state.get("subs"),
        },
    }
    config.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    calib_path = _calib_path()
    temp = calib_path.with_name(calib_path.name + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, calib_path)
    # 月度校准留档：当月第一次运行就把分位基准快照存一份（仅实盘）
    month = (state.get("trade_date") or "")[:7]
    if month and not _BACKTEST:
        archive = config.RESULTS_DIR / ("calibration_%s.json" % month)
        if not archive.exists():
            archive.write_text(json.dumps(payload["baseline"], ensure_ascii=False, indent=2),
                               encoding="utf-8")
    return payload


def load_weights():
    path = _calib_path()
    if not path.exists():
        return {}, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}, []
    return data.get("weights") or {}, data.get("paused") or []

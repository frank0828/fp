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


def hkey(n):
    """台账里的周期字段名：T+1 → premium_1d。"""
    return "premium_%dd" % int(n)


def _blank_horizons():
    out = {}
    for n in config.HORIZONS:
        out[hkey(n)] = None
    out["fill_days"] = 0          # 已经回填到第几个交易日（0~5）
    out["run_max_gain"] = None    # T+1~T+5 区间最高价 / 入选价 - 1
    out["run_max_dd"] = None      # T+1~T+5 区间最低价 / 入选价 - 1
    return out


def premium_of(record, n):
    """取第 n 个交易日的收盘溢价；T+1 兼容老字段 close_premium。"""
    value = record.get(hkey(n))
    if value is None and int(n) == 1:
        value = record.get("close_premium")
    return value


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
            **_blank_horizons(),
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


def _calendar():
    """交易日历 + 日期→序号。

    `panel.next_days` 每次都要重新解析一遍 `_meta.json`，逐票逐周期调用会变成
    几万次文件读，所以整个回填过程只取一次日历，用下标推算目标交易日。
    """
    days = panel.trading_days()
    return days, {str(d): i for i, d in enumerate(days)}


def _todo_horizons(record, trade_date, cal=None):
    """还缺且数据可能已到的周期：[(n, 交易日, 字段名)]。

    老实现把 status=done 当成结案，于是 T+1 一填完就再也不会补 T+2~T+5，
    台账里 premium_3d/5d 长期是 null。这里改为「按字段缺多少补多少」，
    幂等且能自动补历史，直到 T+1~T+5 全部齐或数据确实缺失（停牌）。
    """
    day = record.get("date") or ""
    if not day or day >= trade_date:
        return []
    days, index = cal or _calendar()
    base = index.get(panel.norm_date(day))
    if base is None:
        return []
    todo = []
    for n in config.HORIZONS:
        key = hkey(n)
        if record.get(key) is not None:
            continue
        pos = base + int(n)
        if pos >= len(days):
            continue
        target = days[pos]
        if target and target <= trade_date:
            todo.append((n, target, key))
    return todo


def fill_pending(trade_date):
    """把 T+1~T+5 表现逐日补进台账；返回本次回填情况。"""
    records = read_ledger()
    cal = _calendar()
    plans = []
    for record in records:
        todo = _todo_horizons(record, trade_date, cal)
        if todo:
            plans.append((record, todo))
    if not plans:
        waiting = sum(1 for r in records if premium_of(r, max(config.HORIZONS)) is None)
        return {"filled": 0, "pending": waiting, "cells": 0, "changed": False}

    needed = {}
    for record, todo in plans:
        for _n, day, _key in todo:
            needed.setdefault(day, set()).add(record["code"])
    table = _price_table(needed.keys())

    filled = 0      # 本次有新数据落地的条数
    cells = 0       # 新填入的(票×周期)单元格数
    pending = 0     # 仍在等 T+5 数据落地的条数
    max_h = max(config.HORIZONS)
    for record, todo in plans:
        code = record["code"]
        entry = _num(record.get("entry_close"))
        if entry in (None, 0):
            record["status"] = "invalid"
            continue

        before = sum(1 for n in config.HORIZONS if record.get(hkey(n)) is not None)
        run_hi = _num(record.get("run_max_gain"))
        run_lo = _num(record.get("run_max_dd"))
        for n, day, key in todo:
            row = table.get((day, code))
            if not row:
                continue
            close = _num(row.get("close"))
            if close is not None:
                record[key] = _num(close / entry - 1)
                cells += 1
                if int(n) == 1:
                    record["close_premium"] = record[key]
            if int(n) == 1:
                record["open_premium"] = _num((_num(row.get("open")) or 0) / entry - 1)
                record["max_gain"] = _num((_num(row.get("high")) or 0) / entry - 1)
                record["max_dd"] = _num((_num(row.get("low")) or 0) / entry - 1)
                record["limit_up"] = bool(row.get("is_limit_up"))
                ma20 = _num(row.get("MA20"))
                if close is not None:
                    record["invalidated"] = bool(close < entry * config.INVALIDATE_DROP
                                                or (ma20 is not None and close < ma20))
            # 区间极值：T+1~T+5 走过的每一天都算进去
            high = _num(row.get("high"))
            low = _num(row.get("low"))
            if high is not None:
                gain = _num(high / entry - 1)
                run_hi = gain if run_hi is None else max(run_hi, gain)
            if low is not None:
                draw = _num(low / entry - 1)
                run_lo = draw if run_lo is None else min(run_lo, draw)

        record["run_max_gain"] = run_hi
        record["run_max_dd"] = run_lo
        got = sum(1 for n in config.HORIZONS if record.get(hkey(n)) is not None)
        record["fill_days"] = got
        base = cal[1].get(panel.norm_date(record["date"]))
        last_day = cal[0][base + max_h] if base is not None and base + max_h < len(cal[0]) else None
        if got >= len(config.HORIZONS):
            record["status"] = "done"
        elif last_day and last_day <= trade_date:
            record["status"] = "partial"   # 窗口已走完但数据缺失（停牌/退市）
        else:
            record["status"] = "pending"
            pending += 1
        if got > before:
            filled += 1
        record["filled_at"] = datetime.now().isoformat(timespec="seconds")

    write_ledger(records)
    return {"filled": filled, "pending": pending, "cells": cells, "changed": True}


def _agg(rows):
    if not rows:
        return None
    premiums = [premium_of(r, 1) for r in rows if premium_of(r, 1) is not None]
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


def _bucket(values):
    """一组溢价 → 胜率/均值/中位数/最好/最差。"""
    clean = [float(v) for v in values if v is not None]
    if not clean:
        return None
    ordered = sorted(clean)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return {
        "n": len(clean),
        "win_rate": round(sum(1 for v in clean if v > 0) / len(clean), 3),
        "avg": round(sum(clean) / len(clean), 4),
        "median": round(median, 4),
        "best": round(ordered[-1], 4),
        "worst": round(ordered[0], 4),
    }


def horizon_stats(records):
    """T+1~T+5 各周期胜率/收益，以及按名单日拆开的表现。"""
    done = [r for r in records if premium_of(r, 1) is not None]
    if not done:
        return None
    horizons = {str(n): _bucket([premium_of(r, n) for r in done]) for n in config.HORIZONS}
    gains = [r.get("run_max_gain") for r in done if r.get("run_max_gain") is not None]
    draws = [r.get("run_max_dd") for r in done if r.get("run_max_dd") is not None]
    by_date = []
    for date in sorted({r["date"] for r in done}):
        rows = [r for r in done if r["date"] == date]
        day_gains = [r.get("run_max_gain") for r in rows if r.get("run_max_gain") is not None]
        day_draws = [r.get("run_max_dd") for r in rows if r.get("run_max_dd") is not None]
        by_date.append({
            "date": date,
            "n": len(rows),
            "horizons": {str(n): _bucket([premium_of(r, n) for r in rows])
                         for n in config.HORIZONS},
            "run_max_gain": round(sum(day_gains) / len(day_gains), 4) if day_gains else None,
            "run_max_dd": round(min(day_draws), 4) if day_draws else None,
            "invalidate_rate": round(sum(1 for r in rows if r.get("invalidated")) / len(rows), 3),
        })
    return {
        "n": len(done),
        "days": len({r["date"] for r in done}),
        "horizons": horizons,
        "run_max_gain": round(sum(gains) / len(gains), 4) if gains else None,
        "run_max_dd": round(min(draws), 4) if draws else None,
        "by_date": by_date,
    }


def statistics(records):
    done = [r for r in records if premium_of(r, 1) is not None]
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
        "horizons": horizon_stats(done),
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

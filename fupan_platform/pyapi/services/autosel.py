# -*- coding: utf-8 -*-
"""每日自动选股 · 结果读取服务。

只读 `fupan_platform/autosel_results/`，不做任何计算 —— 选股本身跑在
daily_update.py 的最后一环（或 `python -m autosel`），这里只负责把
输出契约交给门户。
"""
import json
import os

RESULTS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "autosel_results")
HISTORY = os.path.join(RESULTS, "history")


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def meta():
    latest_path = os.path.join(RESULTS, "latest.json")
    if not os.path.exists(latest_path):
        return {"ok": False, "error": "还没有自动选股结果：跑一次每日更新，或 python -m autosel"}
    dates = []
    if os.path.isdir(HISTORY):
        dates = sorted(name[:-5] for name in os.listdir(HISTORY) if name.endswith(".json"))
    return {"ok": True, "dates": dates, "dir": RESULTS}


def latest():
    data = _read(os.path.join(RESULTS, "latest.json"))
    if not data:
        return {"ok": False, "error": "还没有自动选股结果：跑一次每日更新，或 python -m autosel"}
    data["ok"] = True
    return data


def day(date):
    digits = "".join(ch for ch in str(date or "") if ch.isdigit())
    if len(digits) != 8:
        return {"ok": False, "error": "日期格式应为 YYYYMMDD"}
    key = "%s-%s-%s" % (digits[:4], digits[4:6], digits[6:])
    data = _read(os.path.join(HISTORY, key + ".json"))
    if not data:
        return {"ok": False, "error": "没有这一天的结果：%s" % key}
    data["ok"] = True
    return data


def history(limit=40):
    items = []
    try:
        names = sorted(os.listdir(HISTORY), reverse=True)
    except OSError:
        names = []
    for name in names:
        if not name.endswith(".json"):
            continue
        data = _read(os.path.join(HISTORY, name))
        if not data:
            continue
        state = data.get("state") or {}
        selection = data.get("selection") or {}
        items.append({
            "date": data.get("trade_date"),
            "status": data.get("status"),
            "state": state.get("state_cn"),
            "score": state.get("score"),
            "confidence": state.get("confidence"),
            "picks": len(data.get("picks") or []),
            "a": selection.get("a_count"),
            "b": selection.get("b_count"),
            "watch": len(data.get("watch") or []),
        })
        if len(items) >= int(limit or 40):
            break
    return {"ok": True, "items": items}


def ledger():
    path = os.path.join(RESULTS, "ledger.jsonl")
    rows = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    calib = _read(os.path.join(RESULTS, "calibration.json")) or {}
    return {"ok": True, "count": len(rows), "items": rows[-300:],
            "weights": calib.get("weights") or {}, "paused": calib.get("paused") or [],
            "stats": calib.get("stats") or {}}

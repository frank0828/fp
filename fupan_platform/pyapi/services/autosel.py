# -*- coding: utf-8 -*-
"""每日自动选股 · 结果读取服务。

只读 `fupan_platform/autosel_results/`，不做任何计算 —— 选股本身跑在
daily_update.py 的最后一环（或 `python -m autosel`），这里只负责把
输出契约交给门户。
"""
import json
import os

from . import snapshot

RESULTS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "autosel_results")
HISTORY = os.path.join(RESULTS, "history")
HISTORY_BT = os.path.join(RESULTS, "history_backtest")


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _enrich_preset(data):
    """旧版结果（无 preset_hits / preset_resonance）按策略选股快照口径补算。

    新版 autosel 运行时会直接写入这两个字段；对之前落盘的历史结果/未重跑
    的当日结果，在读取时用面板字段补上，保证页面能看到策略选股预设命中。
    """
    if not isinstance(data, dict) or data.get("preset_resonance"):
        return data
    date = data.get("trade_date")
    if not date:
        return data
    try:
        res = snapshot.preset_hits(date)
    except Exception:  # noqa: BLE001 —— 补算失败不影响主结果
        return data
    if not res.get("ok"):
        return data
    by_code = res.get("by_code") or {}
    for key in ("picks", "watch"):
        for item in data.get(key) or []:
            code = str(item.get("code") or "")
            item["preset_hits"] = list(by_code.get(code, []))
    main_name, five_name = snapshot.PRESET_MAIN, snapshot.PRESET_FIVE
    picks = data.get("picks") or []
    groups = {"both": 0, "main": 0, "five": 0}
    for item in picks:
        names = set(item.get("preset_hits") or [])
        has_main = main_name in names
        has_five = five_name in names
        if has_main and has_five:
            groups["both"] += 1
        elif has_main:
            groups["main"] += 1
        elif has_five:
            groups["five"] += 1
    market = res.get("market") or {}
    data["preset_resonance"] = {
        "date": date,
        "basis": "按「策略选股」页预设公式前两项同口径直接比对，不依赖情绪状态路由",
        "market": {main_name: int(market.get(main_name, 0)),
                   five_name: int(market.get(five_name, 0))},
        "picks_total": len(picks),
        "both": groups["both"],
        "main": groups["main"],
        "five": groups["five"],
        "hit_total": groups["both"] + groups["main"] + groups["five"],
    }
    return data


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
    data = _enrich_preset(data)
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
    data = _enrich_preset(data)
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


def _read_jsonl(path, limit=300):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows[-limit:]


def _calib_view(name):
    calib = _read(os.path.join(RESULTS, name)) or {}
    return {"weights": calib.get("weights") or {},
            "paused": calib.get("paused") or [],
            "stats": calib.get("stats") or {}}


def ledger():
    """实盘台账 + 回测台账分两套返回。

    回测（--backtest 补跑历史）单独记账，它的权重/暂停只写 calibration_backtest.json，
    不参与实盘公式校准。
    """
    live = _read_jsonl(os.path.join(RESULTS, "ledger.jsonl"))
    backtest = _read_jsonl(os.path.join(RESULTS, "ledger_backtest.jsonl"))
    out = {"ok": True, "count": len(live), "items": live}
    out.update(_calib_view("calibration.json"))
    out["backtest"] = {"count": len(backtest), "items": backtest}
    out["backtest"].update(_calib_view("calibration_backtest.json"))
    return out

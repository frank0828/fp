# -*- coding: utf-8 -*-
"""autosel · L2b 板块前置。

数据源：
    jrsds_xuangu/sectors.js        板块指数指标（当日 pct/5日/20日/位置/量能），由每日更新生成
    jrsds_xuangu/block_members.json 个股 → 板块名映射

板块打分（0~100）刻画「这个方向今天是否被资金认可」：
    当日涨幅 30 | 5 日涨幅 25 | 20 日涨幅 15 | 站上 20 日线 15 | 位置 10 | 量能 5

前置门槛按状态给：进攻期要求板块强（≥55），分歧期放宽（≥30），退潮期不设门槛。
个股命中多个板块时取最强的一个作为「主板块」，同时记录命中的板块列表。
"""
import json
import re

from . import config

_CACHE = {}

# 宽基/统计类标签不是「题材」，拿它们算板块共振会把分数抬得没意义。
NOISE_WORDS = ("指数", "样本", "成分股", "成份股", "重仓", "融资融券", "沪股通",
               "深股通", "昨日", "破净", "高股息", "低市盈", "低市净", "百元股",
               "大盘股", "中盘股", "小盘股", "微盘股", "同花顺", "次新股")
_TRAILING_NUM = re.compile(r"\s\d{2,3}$")


def _noise(name):
    if any(word in name for word in NOISE_WORDS):
        return True
    return bool(_TRAILING_NUM.search(name))


def _read_js_object(path):
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < 0:
        return None
    return json.loads(text[start: end + 1])


def load():
    """返回 {'date','items','blocks','codes'}，缺失时对应字段为空。"""
    if _CACHE:
        return _CACHE
    sectors = _read_js_object(config.SECTORS_JS) or {}
    members = {}
    if config.MEMBERS_JSON.exists():
        with open(config.MEMBERS_JSON, encoding="utf-8") as f:
            members = json.load(f)
    _CACHE.update({
        "date": sectors.get("date"),
        "items": {it.get("name"): it for it in sectors.get("items") or []},
        "blocks": members.get("blocks") or {},
        "codes": members.get("codes") or {},
    })
    return _CACHE


def _block_score(item, member_count):
    if member_count < config.SECTOR_MIN_MEMBERS or member_count > config.SECTOR_MAX_MEMBERS:
        return None
    pct = item.get("pct") or 0.0
    chg5 = item.get("chg5") or 0.0
    chg20 = item.get("chg20") or 0.0
    pos60 = item.get("pos60")
    volume_ratio = item.get("volRatio")

    score = 0.0
    score += 30 if pct >= 2 else 24 if pct >= 1 else 16 if pct >= 0 else 4
    score += 25 if chg5 >= 5 else 20 if chg5 >= 2 else 12 if chg5 >= 0 else 2
    score += 15 if chg20 >= 8 else 10 if chg20 >= 0 else 3
    score += 15 if item.get("above20") else 0
    if pos60 is None:
        score += 7
    elif pos60 <= 20:
        score += 8
    elif pos60 <= 70:
        score += 10
    elif pos60 <= 85:
        score += 5
    else:
        score += 2
    if volume_ratio and volume_ratio >= 1:
        score += 5
    return round(score, 1)


def _score_table():
    data = load()
    table = {}
    for name, item in data["items"].items():
        if _noise(name):
            continue
        score = _block_score(item, len(data["blocks"].get(name, [])))
        if score is not None:
            table[name] = score
    return table


def enrich(pool):
    """给候选池补上主板块及其强度；无匹配的按中性 35 分处理。"""
    data = load()
    items = data["items"]
    scores = _score_table()
    index = data["codes"]

    columns = {"block_name": [], "block_score": [], "block_pct": [], "block_chg5": [],
               "block_chg20": [], "block_pos60": [], "block_above20": [], "block_count": [],
               "block_tags": []}
    for code in pool["code"].astype(str):
        names = [n for n in (index.get(code) or []) if n in scores]
        if not names:
            columns["block_name"].append(None)
            columns["block_score"].append(35.0)
            for key in ("block_pct", "block_chg5", "block_chg20", "block_pos60", "block_above20"):
                columns[key].append(None)
            columns["block_count"].append(0)
            columns["block_tags"].append("")
            continue
        names.sort(key=lambda n: scores[n], reverse=True)
        best = names[0]
        item = items[best]
        columns["block_name"].append(best)
        columns["block_score"].append(scores[best])
        columns["block_pct"].append(item.get("pct"))
        columns["block_chg5"].append(item.get("chg5"))
        columns["block_chg20"].append(item.get("chg20"))
        columns["block_pos60"].append(item.get("pos60"))
        columns["block_above20"].append(item.get("above20"))
        columns["block_count"].append(len(names))
        columns["block_tags"].append("/".join(names[:3]))

    out = pool.copy()
    for key, values in columns.items():
        out[key] = values
    return out


def threshold(state):
    return {"attack": config.SECTOR_SCORE_ATTACK,
            "steady": config.SECTOR_SCORE_STEADY,
            "diverge": config.SECTOR_SCORE_DIVERGE,
            "ebb": 0.0}.get(state, 0.0)


def gate(pool, state):
    """板块前置过滤；退潮期不过滤（保留观察池）。"""
    limit = threshold(state)
    if limit <= 0:
        return pool, {"threshold": limit, "before": len(pool), "after": len(pool)}
    keep = pool["block_score"].fillna(35.0) >= limit
    out = pool[keep].reset_index(drop=True)
    return out, {"threshold": limit, "before": len(pool), "after": len(out)}

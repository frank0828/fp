# -*- coding: utf-8 -*-
"""autosel · L3 策略路由。

公式条件与 `jrsds_xuangu/index.html` 的 PRESETS 逐条对齐（同一套条件，
选股结果才能和手动筛选完全一致）。每档状态只跑该状态的公式：

    进攻期  主信号·防过热+加速 / 五项共振选股 / 回踩转强
    分歧期  回踩观察 / 回踩严格版 / 上穿20日线且放量
    退潮期  五指标全灭·待启动池 / 深跌待启动·乖离<-8      （只进观察池）
    企稳期  预启动·深跌+放量+雷达多头 / 双深共振·最优（串联）/ 深熊反弹·快慢差<-10
"""
import pandas as pd

FORMULAS = [
    {
        "key": "five_resonance",
        "name": "五项共振选股",
        "conds": [
            {"fieldId": "bb_bull", "op": "eq", "value": 1},
            {"fieldId": "gs_zone", "op": "eq", "value": 1},
            {"fieldId": "radar_bull", "op": "eq", "value": 1},
            {"fieldId": "trend_pos_ok", "op": "eq", "value": 1},
            {"fieldId": "org_active", "op": "eq", "value": 1},
        ],
    },
    {
        "key": "main_signal",
        "name": "主信号 · 防过热+加速",
        "conds": [
            {"fieldId": "bb_gap", "op": "lt", "value": 15},
            {"fieldId": "gs_gap", "op": "lt", "value": 10},
            {"fieldId": "radar_gap", "op": "gt", "value": 100},
        ],
    },
    {
        "key": "deep_bear_rebound",
        "name": "深熊反弹 · 快慢差<-10",
        "conds": [{"fieldId": "bb_gap", "op": "lt", "value": -10}],
    },
    {
        "key": "deep_drop",
        "name": "深跌待启动 · 乖离<-8",
        "conds": [{"fieldId": "gs_gap", "op": "lt", "value": -8}],
    },
    {
        "key": "pre_start",
        "name": "预启动 · 深跌+放量+雷达多头",
        "conds": [
            {"fieldId": "gs_gap", "op": "lt", "value": -8},
            {"fieldId": "volume_ratio", "op": "gte", "value": 0.95},
            {"fieldId": "radar_bull", "op": "eq", "value": 1},
        ],
    },
    {
        "key": "five_dead",
        "name": "五指标全灭 · 待启动池",
        "conds": [{"fieldId": "five_score", "op": "lte", "value": 2}],
    },
    {
        "key": "pullback_watch",
        "name": "回踩观察",
        "conds": [
            {"fieldId": "mx_peak10", "op": "gte", "value": 6},
            {"fieldId": "org_mx", "op": "gte", "value": 1.56},
            {"fieldId": "org_mx", "op": "lt", "value": 3},
            {"fieldId": "dev_ma20", "op": "gt", "value": 0},
        ],
    },
    {
        "key": "pullback_strong",
        "name": "回踩转强",
        "conds": [
            {"fieldId": "bb_bull", "op": "eq", "value": 1},
            {"fieldId": "gs_zone", "op": "eq", "value": 1},
            {"fieldId": "mx_peak10", "op": "gte", "value": 6},
            {"fieldId": "mx_prev", "op": "lt", "value": 3},
            {"fieldId": "org_mx", "op": "gte", "value": 3},
            {"fieldId": "org_mx", "op": "lt", "value": 6},
            {"fieldId": "close_gt_open", "op": "eq", "value": 1},
            {"fieldId": "dev_ma10", "op": "gt", "value": 0},
            {"fieldId": "dev_ma20", "op": "gt", "value": 0},
        ],
    },
    {
        "key": "pullback_strict",
        "name": "回踩严格版",
        "conds": [
            {"fieldId": "mx_peak10", "op": "gte", "value": 6},
            {"fieldId": "org_mx", "op": "gte", "value": 1.56},
            {"fieldId": "org_mx", "op": "lt", "value": 3},
            {"fieldId": "dev_ma20", "op": "gt", "value": 0},
            {"fieldId": "dev_ma10", "op": "lte", "value": 2},
        ],
    },
    {
        "key": "double_deep",
        "name": "双深共振 · 最优（串联）",
        "conds": [
            {"fieldId": "gs_gap", "op": "lt", "value": -8},
            {"fieldId": "bb_gap", "op": "lt", "value": -10},
            {"fieldId": "volume_ratio", "op": "gte", "value": 0.95},
            {"fieldId": "radar_bull", "op": "eq", "value": 1},
        ],
    },
    {
        "key": "cross_ma20_vol",
        "name": "上穿20日线且放量",
        "conds": [
            {"fieldId": "sig_cross_ma20", "op": "eq", "value": 1},
            {"fieldId": "volume_ratio", "op": "gte", "value": 1.2},
        ],
    },
]

BY_KEY = {item["key"]: item for item in FORMULAS}
BY_NAME = {item["name"]: item for item in FORMULAS}

# 「策略选股」页预设公式前两项：主信号·防过热+加速、五项共振选股。
# 它们平时只在进攻期路由，但界面上的「预设公式命中」需要按全市场快照口径直接比对，
# 不依赖状态路由（因此单独提供 preset_marks，复用同一套 conds，避免两处条件漂移）。
PRESET_KEYS = ("main_signal", "five_resonance")

ROUTES = {
    "attack": ["main_signal", "five_resonance", "pullback_strong"],
    "diverge": ["pullback_watch", "pullback_strict", "cross_ma20_vol"],
    "ebb": ["five_dead", "deep_drop"],
    "steady": ["pre_start", "double_deep", "deep_bear_rebound"],
}

_OPS = {
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
}


def evaluate(df, conds):
    """逐条求值，返回布尔 Series（缺列直接判 False，不让单个字段缺失放大成误判）。"""
    mask = pd.Series(True, index=df.index)
    for cond in conds:
        column = cond.get("fieldId")
        op = cond.get("op")
        if column not in df.columns or op not in _OPS:
            return pd.Series(False, index=df.index)
        values = pd.to_numeric(df[column], errors="coerce")
        mask &= _OPS[op](values, cond.get("value"))
    return mask


def preset_marks(df):
    """按「策略选股」页预设公式前两项给全市场打标（与情绪路由无关）。

    返回 (counts, by_code)：counts={公式名: 命中只数}，by_code={code: [公式名...]}。
    条件直接复用 FORMULAS 里与 index.html PRESETS 逐条对齐的 conds。
    """
    masks = {}
    for key in PRESET_KEYS:
        item = BY_KEY[key]
        masks[item["name"]] = evaluate(df, item["conds"])
    counts = {name: int(mask.sum()) for name, mask in masks.items()}
    by_code = {}
    if "code" in df.columns and len(df):
        codes = df["code"].astype(str)
        items = list(masks.items())
        for idx, code in codes.items():
            hits = [name for name, mask in items if bool(mask.get(idx, False))]
            if hits:
                by_code[code] = hits
    return counts, by_code


def route(state):
    return ROUTES.get(state, [])


def mark(pool, state, weights=None):
    """给候选池打上「命中哪几条公式」。

    weights 来自 L6 校准结果（命中的公式近期胜率差 → 权重降 50% / 暂停），
    用来算有效命中数，避免把已失效的公式继续当共振证据。
    """
    weights = weights or {}
    keys = route(state)
    data = pool.copy()
    hit_masks = {}
    for key in keys:
        hit_masks[key] = evaluate(data, BY_KEY[key]["conds"])
        data["hit_" + key] = hit_masks[key]

    names = []
    counts = []
    effective = []
    for i in range(len(data)):
        hit = [BY_KEY[k]["name"] for k in keys if bool(hit_masks[k].iloc[i])]
        names.append(hit)
        counts.append(len(hit))
        total = 0.0
        for k in keys:
            if bool(hit_masks[k].iloc[i]):
                total += float(weights.get(BY_KEY[k]["name"], 1.0))
        effective.append(round(total, 2))
    data["hit_formulas"] = names
    data["hit_count"] = counts
    data["hit_weight"] = effective
    return data

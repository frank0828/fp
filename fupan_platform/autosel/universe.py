# -*- coding: utf-8 -*-
"""autosel · L2 池清洗。

硬排除（不可关闭，设计稿第 4 章）：
    ST/*ST、停牌、次新（上市 <60 交易日）、一字板、收盘价 <2 元、退市整理

软排除：
    20 日均额 <1 亿（可配）；科创/创业默认保留；换手率 >30% 只扣分不排除
"""
import pandas as pd

from . import config

HARD_REASONS = {
    "st": "ST/*ST",
    "delist": "退市整理",
    "suspend": "停牌",
    "new": "次新(<60交易日)",
    "one_word": "一字板",
    "price": "股价<2元",
}
SOFT_REASONS = {"amount": "20日均额<1亿"}


def _attach_history(df, hist):
    """补出「面板内成交天数」与「20 日均额」。"""
    traded = hist[hist["date"].astype(str) == hist["dt"].astype(str)]
    days = traded.groupby("code")["dt"].size()
    tail = traded.sort_values("dt", kind="mergesort").groupby("code").tail(20)
    amount = tail.groupby("code")["amount"].mean()
    out = df.copy()
    out["hist_days"] = out["code"].map(days).fillna(0).astype(int)
    out["amt20"] = out["code"].map(amount)
    return out


def apply(today, hist):
    """返回 (过滤后的候选池, 统计信息)。"""
    df = _attach_history(today, hist)
    name = df["name"].astype(str).str.upper()
    traded = df["date"].astype(str) == df["dt"].astype(str)
    limit_up = pd.to_numeric(df["is_limit_up"], errors="coerce").fillna(0) > 0.5
    high = pd.to_numeric(df["high"], errors="coerce")
    low = pd.to_numeric(df["low"], errors="coerce")
    close = pd.to_numeric(df["close"], errors="coerce")

    masks = {
        "st": name.str.contains("ST", regex=False),
        "delist": name.str.contains("退", regex=False),
        "suspend": ~traded,
        "new": df["hist_days"] < config.MIN_LIST_DAYS,
        "one_word": limit_up & ((high - low).abs() < 1e-6),
        "price": close < config.MIN_PRICE,
    }
    counts = {key: int(mask.sum()) for key, mask in masks.items()}

    keep = pd.Series(True, index=df.index)
    for mask in masks.values():
        keep &= ~mask
    pool = df[keep].copy()
    pool["flag_hot"] = pd.to_numeric(pool["turnover_rate"], errors="coerce") > config.TURNOVER_HOT

    soft = {}
    if config.MIN_AMOUNT_20D > 0:
        illiquid = pool["amt20"].fillna(0) < config.MIN_AMOUNT_20D
        soft["amount"] = int(illiquid.sum())
        pool = pool[~illiquid].copy()

    info = {
        "before": int(len(df)),
        "after": int(len(pool)),
        "hard_excluded": {HARD_REASONS[k]: v for k, v in counts.items() if v},
        "soft_excluded": {SOFT_REASONS[k]: v for k, v in soft.items() if v},
        "hot_turnover": int(pool["flag_hot"].sum()),
    }
    return pool.reset_index(drop=True), info

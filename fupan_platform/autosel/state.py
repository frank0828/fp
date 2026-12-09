# -*- coding: utf-8 -*-
"""autosel · L1 状态识别。

先判「今天该不该选」，再谈选什么。情绪温度分由 6 个子指标构成：

    涨停家数 25% | 昨涨停溢价 30% | 连板高度 20% | 市场广度 15% | 炸板率 10%（反向）
    + 梯队完整度修正项（断层封顶 50 分）

每个子指标都换算成 250 日分位数（0~100）再加权，避免「绝对家数」随市场
扩容而漂移。状态 = 水平 × 3 日方向：

    进攻期  分 ≥70 且 3 日方向不降超 15 分          → 可出 A 级
    分歧期  分 ≥70 但 3 日降超 15 分，或 45 ≤ 分 <70 → 最多 B 级
    退潮期  分 <45 且仍在降                        → 不输出可交易名单
    企稳期  分 <45 但连续 2 日回升                  → 可出 A 级

置信度：分值距档位边界 <5 分记为 low，强制降级为只出观察池。
"""
import numpy as np
import pandas as pd

from . import config

MARKET_COLS = ["code", "name", "date", "dt", "close", "pre_close", "high", "low",
               "pct_chg", "is_limit_up", "amount"]

STATE_CN = {"attack": "进攻期", "diverge": "分歧期", "ebb": "退潮期", "steady": "企稳期"}
STATE_DESC = {
    "attack": "情绪高温且未见退潮，主线仍在，可出 A 级名单",
    "diverge": "高位分歧或中位震荡，最多 B 级，控制仓位",
    "ebb": "情绪退潮，不输出可交易名单，只更新观察池",
    "steady": "冰点后连续回暖，可试仓 A 级（左侧）",
}
SUB_CN = {
    "limit_up": "涨停家数",
    "premium": "昨涨停溢价",
    "height": "连板高度",
    "breadth": "市场广度",
    "broken": "炸板率(反向)",
}


def limit_rate(codes, names):
    """整列计算涨跌停幅度：ST 5%，创业板/科创板 20%，北交所 30%，其余 10%。"""
    codes = pd.Series(codes).astype(str)
    names = pd.Series(names).astype(str).str.upper()
    rate = pd.Series(0.10, index=codes.index, dtype="float64")
    rate[codes.str.startswith(("300", "301", "688", "689"))] = 0.20
    rate[codes.str.startswith(("4", "8")) | (codes.str[:3] == "920")] = 0.30
    rate[names.str.contains("ST", regex=False)] = 0.05
    return rate


def prepare(raw):
    """补出涨停价、是否触板、是否炸板、连板高度等派生列。"""
    df = raw.copy()
    df["is_limit_up"] = pd.to_numeric(df["is_limit_up"], errors="coerce").fillna(0) > 0.5
    for col in ("pct_chg", "pre_close", "high", "low", "close", "amount"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df["traded"] = df["date"].astype(str) == df["dt"].astype(str)
    df["limit_rate"] = limit_rate(df["code"], df["name"])
    df["limit_price"] = (df["pre_close"] * (1 + df["limit_rate"])).round(2)
    df["touched"] = df["traded"] & (df["high"] >= df["limit_price"] - 0.005)
    df["broken"] = df["touched"] & ~df["is_limit_up"]

    # 连板高度：只在「真实成交」的行上累加，停牌行是 ffill 出来的，不能算进连板
    df = df.sort_values(["code", "dt"], kind="mergesort").reset_index(drop=True)
    lu = (df["is_limit_up"] & df["traded"]).astype("int64")
    grp = (1 - lu).groupby(df["code"]).cumsum()
    df["consec"] = lu.groupby([df["code"], grp]).cumsum().astype("int64")
    return df


def daily_metrics(df):
    """按交易日汇总全市场情绪指标。"""
    traded = df[df["traded"]]
    grouped = traded.groupby("dt", sort=True)
    out = pd.DataFrame({
        "count": grouped.size(),
        "limit_up": grouped["is_limit_up"].sum().astype("int64"),
        "touched": grouped["touched"].sum().astype("int64"),
        "broken": grouped["broken"].sum().astype("int64"),
        "breadth": grouped["pct_chg"].apply(lambda s: float((s > 0).mean()) if len(s) else np.nan),
        "max_height": grouped["consec"].max().astype("int64"),
        "c2": grouped["consec"].apply(lambda s: int((s == 2).sum())),
        "c3": grouped["consec"].apply(lambda s: int((s >= 3).sum())),
    })

    # 昨涨停溢价：昨天涨停的那批票今天平均涨多少（赚钱效应）
    lu_sets = {d: set(sub["code"]) for d, sub in traded[traded["is_limit_up"]].groupby("dt")}
    pct_by_day = {d: sub.set_index("code")["pct_chg"] for d, sub in traded.groupby("dt")}
    dates = list(out.index)
    premium = []
    for i, d in enumerate(dates):
        prev = dates[i - 1] if i else None
        codes = lu_sets.get(prev) if prev else None
        if not codes:
            premium.append(np.nan)
            continue
        today = pct_by_day.get(d)
        if today is None or today.empty:
            premium.append(np.nan)
            continue
        sub = today[today.index.isin(codes)]
        premium.append(float(sub.mean()) if len(sub) else np.nan)
    out["premium"] = premium
    out["broken_rate"] = out["broken"] / out["touched"].replace(0, np.nan)
    # 梯队完整度：高度 ≥4 且 2 板 ≥2，或已有 5 板以上
    out["ladder_ok"] = ((out["max_height"] >= 4) & (out["c2"] >= 2)) | (out["max_height"] >= 5)
    return out


def _pctile(series):
    """滚动分位数：每个值在「截至当日 250 日窗口」中的百分位（0~100）。"""
    arr = pd.to_numeric(series, errors="coerce").to_numpy(dtype="float64")
    out = np.full(len(arr), np.nan)
    window = config.HISTORY_DAYS
    for i in range(len(arr)):
        if np.isnan(arr[i]):
            continue
        lo = max(0, i - window + 1)
        chunk = arr[lo: i + 1]
        chunk = chunk[~np.isnan(chunk)]
        if len(chunk) < config.MIN_SAMPLE_DAYS:
            continue
        out[i] = float((chunk <= arr[i]).mean() * 100.0)
    return pd.Series(out, index=series.index)


def score_series(metrics):
    """情绪温度分时间序列（含梯队断裂封顶）。"""
    subs = {
        "limit_up": (_pctile(metrics["limit_up"]), 1),
        "premium": (_pctile(metrics["premium"]), 1),
        "height": (_pctile(metrics["max_height"]), 1),
        "breadth": (_pctile(metrics["breadth"]), 1),
        "broken": (_pctile(metrics["broken_rate"]), -1),
    }
    score = pd.Series(0.0, index=metrics.index)
    for key, (pct, sign) in subs.items():
        value = pct if sign > 0 else (100.0 - pct)
        score = score + config.SUB_WEIGHTS[key] * value.fillna(50.0)
    score = score.where(metrics["ladder_ok"], score.clip(upper=50.0))
    return score.round(1), subs


def classify(score, dir3, rise2):
    if score >= config.STATE_ATTACK:
        return "attack" if dir3 >= -config.STATE_DIVERGE_DROP else "diverge"
    if score >= config.STATE_EBB:
        return "diverge"
    return "steady" if rise2 else "ebb"


GRADE_CAP = {"attack": "A", "steady": "A", "diverge": "B", "ebb": None}


def sentiment(raw, trade_date):
    """L1 主入口：raw 是含 MARKET_COLS 的多日面板，trade_date 为判定日。"""
    df = prepare(raw)
    metrics = daily_metrics(df)
    if metrics.empty:
        raise RuntimeError("情绪指标为空：面板缺少成交数据")
    scores, subs = score_series(metrics)
    dates = list(metrics.index)
    if trade_date not in dates:
        raise RuntimeError("情绪指标里没有 %s" % trade_date)
    idx = dates.index(trade_date)
    score = float(scores.iloc[idx])

    def at(offset, default=None):
        j = idx - offset
        return float(scores.iloc[j]) if j >= 0 else default

    prev1, prev2 = at(1), at(2)
    dir1 = round(score - prev1, 1) if prev1 is not None else 0.0
    dir3 = round(score - at(3, score), 1)
    rise2 = prev1 is not None and prev2 is not None and score > prev1 > prev2
    state = classify(score, dir3, rise2)

    edge = min(abs(score - config.STATE_EBB), abs(score - config.STATE_ATTACK))
    confidence = "low" if edge < config.CONFIDENCE_EDGE else "high"

    row = metrics.loc[trade_date]
    ladder = {
        "max_height": int(row["max_height"]),
        "c2": int(row["c2"]),
        "c3": int(row["c3"]),
        "ok": bool(row["ladder_ok"]),
    }
    details = []
    raw_of = {"limit_up": "limit_up", "premium": "premium", "height": "max_height",
              "breadth": "breadth", "broken": "broken_rate"}
    for key, (pct, sign) in subs.items():
        pct_value = pct.iloc[idx]
        if pd.isna(pct_value):
            pct_value = 50.0
        raw = row.get(raw_of[key])
        if raw is not None and not pd.isna(raw):
            raw = float(raw) * (100.0 if key in ("breadth", "broken") else 1.0)
            raw = round(raw, 2)
        else:
            raw = None
        details.append({
            "key": key,
            "name": SUB_CN[key],
            "weight": config.SUB_WEIGHTS[key],
            "raw": raw,
            "pct": round(float(pct_value), 1),
            "inverted": sign < 0,
        })

    history = []
    for j in range(max(0, idx - 5), idx + 1):
        history.append({"date": dates[j], "score": float(scores.iloc[j])})

    return {
        "trade_date": trade_date,
        "score": round(score, 1),
        "state": state,
        "state_cn": STATE_CN[state],
        "state_desc": STATE_DESC[state],
        "direction_1d": dir1,
        "direction_3d": dir3,
        "rise2": bool(rise2),
        "confidence": confidence,
        "edge_distance": round(edge, 1),
        "grade_cap": GRADE_CAP[state],
        "allow_tradeable": state != "ebb" and confidence == "high",
        "ladder": ladder,
        "subs": details,
        "history": history,
        "market": {
            "count": int(row["count"]),
            "limit_up": int(row["limit_up"]),
            "broken": int(row["broken"]),
            "broken_rate": None if pd.isna(row["broken_rate"]) else round(float(row["broken_rate"]) * 100, 1),
            "breadth": None if pd.isna(row["breadth"]) else round(float(row["breadth"]) * 100, 1),
            "premium": None if pd.isna(row["premium"]) else round(float(row["premium"]), 2),
        },
    }

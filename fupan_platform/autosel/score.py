# -*- coding: utf-8 -*-
"""autosel · L4 五维打分与分级。

    趋势质量 25 | 量能配合 20 | 位置优势 20 | 板块共振 20 | 拥挤度(反向) 15
共振加成：有效命中 ≥3 条 +15，=2 条 +8。
分级：A ≥75 且五维无单项 <10 且状态允许；B 60~75；C <60；退潮期只有观察池(O)。
数量约束：A 级 ≤10、单板块 ≤3、总数 ≤20。
"""
import numpy as np
import pandas as pd

from . import config


def _col(df, name, default=0.0):
    if name not in df.columns:
        return pd.Series(default, index=df.index, dtype="float64")
    return pd.to_numeric(df[name], errors="coerce")


def _where(cond, yes, no):
    return np.where(cond, yes, no)


def dimensions(df):
    close = _col(df, "close")
    dev10 = _col(df, "dev_ma10")
    dev20 = _col(df, "dev_ma20")
    dev60 = _col(df, "dev_ma60")
    ma5, ma10, ma20 = _col(df, "MA5"), _col(df, "MA10"), _col(df, "MA20")
    chg5, chg20, chg60 = _col(df, "chg5"), _col(df, "chg20"), _col(df, "chg60")
    pos20, pos60 = _col(df, "pos20"), _col(df, "pos60")
    vr = _col(df, "volume_ratio")
    vol5 = _col(df, "vol_ratio_5")
    amt20 = _col(df, "amt_ratio_20")
    amount = _col(df, "amount")
    cgo = _col(df, "close_gt_open")
    turnover = _col(df, "turnover_rate")
    amplitude = _col(df, "amplitude")
    block = _col(df, "block_score", 35.0)
    mx_peak = _col(df, "mx_peak10")
    hot = df["flag_hot"].astype(bool) if "flag_hot" in df.columns else pd.Series(False, index=df.index)

    # 趋势质量
    trend = ((dev20 > 0) * 20.0 + (dev20 > 3) * 10.0 + (dev10 > 0) * 15.0
             + ((ma5 > ma10) & (ma10 > ma20)) * 20.0
             + (chg20 > 0) * 15.0 + (chg20 > 10) * 10.0
             + pos60.between(30, 80) * 10.0)

    # 量能配合
    band = _where(vr.between(0.95, 2.5), 35.0,
                  _where(vr.between(2.5, 4.0), 25.0, _where(vr.between(4.0, 6.0), 10.0, 0.0)))
    volume = (band + (vol5 > 1) * 20.0 + (amt20 >= 1) * 15.0
              + _where(amount >= 2e8, 15.0, _where(amount >= 1e8, 10.0, 0.0))
              + ((cgo == 1) & (vr > 1)) * 15.0)

    # 位置优势
    position = (_where(pos60 <= 30, 30.0, _where(pos60 <= 60, 25.0, _where(pos60 <= 85, 15.0, 5.0)))
                + _where(dev60 < 10, 20.0, _where(dev60 < 25, 12.0, 4.0))
                + _where(chg60 > -15, 15.0, 8.0)
                + _where(pos20 < 50, 15.0, 8.0)
                + _where(chg60 < 20, 20.0, 10.0))

    # 拥挤度（分越高越不拥挤）
    crowd = (_where(turnover < 5, 35.0,
                    _where(turnover < 10, 30.0,
                           _where(turnover < 20, 20.0, _where(turnover < 30, 10.0, 0.0))))
             + _where(amplitude < 8, 20.0, _where(amplitude < 12, 12.0, 5.0))
             + _where(pos20 > 90, 0.0, 15.0)
             + _where(chg5 > 25, 0.0, _where(chg5 > 15, 8.0, 15.0))
             + _where(mx_peak >= 6, 5.0, 10.0))

    return pd.DataFrame({
        "dim_trend": trend.clip(0, 100).round(1),
        "dim_volume": pd.Series(volume).clip(0, 100).round(1),
        "dim_position": pd.Series(position).clip(0, 100).round(1),
        "dim_sector": block.clip(0, 100).round(1),
        "dim_crowd": pd.Series(crowd).clip(0, 100).round(1),
        "_hot": hot,
    })


def apply(pool, state, confidence, weights=None):
    """计算总分与分级（不做数量截断）。"""
    dims = dimensions(pool)
    total = (dims["dim_trend"] * config.DIM_WEIGHTS["trend"]
             + dims["dim_volume"] * config.DIM_WEIGHTS["volume"]
             + dims["dim_position"] * config.DIM_WEIGHTS["position"]
             + dims["dim_sector"] * config.DIM_WEIGHTS["sector"]
             + dims["dim_crowd"] * config.DIM_WEIGHTS["crowd"])

    hit_weight = pd.to_numeric(pool.get("hit_weight", 0), errors="coerce").fillna(0)
    bonus = _where(hit_weight >= 3, config.BONUS_HIT_3,
                   _where(hit_weight >= 2, config.BONUS_HIT_2, 0.0))
    total = pd.Series(total) + pd.Series(bonus) - dims["_hot"].astype(float) * 5.0
    total = total.clip(0, 100).round(1)

    out = pool.copy()
    for column in ("dim_trend", "dim_volume", "dim_position", "dim_sector", "dim_crowd"):
        out[column] = dims[column].to_numpy()
    out["bonus"] = pd.Series(bonus).round(1).to_numpy()
    out["total"] = total.to_numpy()

    dim_cols = ["dim_trend", "dim_volume", "dim_position", "dim_sector", "dim_crowd"]
    floor = out[dim_cols].min(axis=1)
    grade = np.where(out["total"] >= config.SCORE_B, "B", "C")
    allow_a = (out["total"] >= config.SCORE_A) & (floor >= config.MIN_DIM_FOR_A)
    grade = np.where(allow_a, "A", grade)
    if state == "diverge":
        grade = np.where(grade == "A", "B", grade)
    if confidence == "low":
        grade = np.where(grade == "A", "B", grade)
    if state == "ebb":
        grade = np.where(grade != "C", "O", "C")
    out["grade"] = grade
    return out


def _fmt(value, digits=2):
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    return round(float(value), digits)


def to_item(row):
    """把一行候选整理成输出契约里的名单项。"""
    ma20 = _fmt(row.get("MA20"))
    stop = _fmt(float(row["close"]) * config.INVALIDATE_DROP) if pd.notna(row.get("close")) else None
    invalidate = "收盘跌破 MA20（%s）或较入选价回落 5%%（%s）" % (
        ma20 if ma20 is not None else "—", stop if stop is not None else "—")
    hit = row.get("hit_formulas") or []
    if not isinstance(hit, list):
        hit = []
    preset = row.get("preset_hits")
    if not isinstance(preset, list):
        preset = []
    return {
        "code": str(row["code"]),
        "name": str(row["name"]),
        "grade": row["grade"],
        "score": _fmt(row["total"], 1),
        "close": _fmt(row.get("close")),
        "pct_chg": _fmt(row.get("pct_chg")),
        "turnover_rate": _fmt(row.get("turnover_rate")),
        "amount_yi": _fmt(float(row["amount"]) / 1e8, 2) if pd.notna(row.get("amount")) else None,
        "sector": row.get("block_name"),
        "sector_score": _fmt(row.get("block_score"), 1),
        "sector_tags": row.get("block_tags") or "",
        "formulas": hit,
        "preset_hits": [str(x) for x in preset],
        "hit_count": int(row.get("hit_count") or 0),
        "dims": {
            "trend": _fmt(row.get("dim_trend"), 1),
            "volume": _fmt(row.get("dim_volume"), 1),
            "position": _fmt(row.get("dim_position"), 1),
            "sector": _fmt(row.get("dim_sector"), 1),
            "crowd": _fmt(row.get("dim_crowd"), 1),
        },
        "bonus": _fmt(row.get("bonus"), 1),
        "reasons": reasons(row),
        "invalidate_if": invalidate,
        "entry_close": _fmt(row.get("close")),
        "trade_date": str(row.get("dt")),
    }


def reasons(row):
    """把五维得分翻译成一句能看懂的理由。"""
    out = []
    dev20 = row.get("dev_ma20")
    if pd.notna(dev20):
        out.append("位于 MA20 %s%.1f%%" % ("上方" if dev20 >= 0 else "下方", abs(float(dev20))))
    vr = row.get("volume_ratio")
    if pd.notna(vr):
        out.append("量比 %.2f" % float(vr))
    pos = row.get("pos60")
    if pd.notna(pos):
        out.append("60日位置 %.0f%%" % float(pos))
    block = row.get("block_name")
    if block:
        out.append("主板块 %s（强度 %s）" % (block, row.get("block_score")))
    return out


def select(pool, state, confidence):
    """按数量约束出名单。

    可交易名单（A/B 级）与观察池（C 级 + 退潮期命中池）分开，
    退潮期只更新观察池 —— 「宁可不输出，也不输出错的」。
    """
    tradeable = state != "ebb" and confidence == "high"
    # 同分太多时必须有个确定性的次序，否则名单每天在并列项里随机跳
    frame = pool.sort_values(["total", "hit_weight", "amount"],
                             ascending=[False, False, False])
    picks, watch = [], []
    sector_count = {}
    a_count = 0
    for _, row in frame.iterrows():
        item = to_item(row)
        if not tradeable:
            if item["hit_count"] > 0 and len(watch) < config.MAX_TOTAL * 2:
                watch.append(dict(item, grade="O"))
            continue
        if item["grade"] not in ("A", "B"):
            if item["hit_count"] > 0 and len(watch) < config.MAX_TOTAL * 2:
                watch.append(item)
            continue
        block = item["sector"] or "未匹配板块"
        if sector_count.get(block, 0) >= config.MAX_PER_SECTOR:
            continue
        if item["grade"] == "A" and a_count >= config.MAX_GRADE_A:
            continue
        if len(picks) >= config.MAX_TOTAL:
            break
        sector_count[block] = sector_count.get(block, 0) + 1
        a_count += 1 if item["grade"] == "A" else 0
        picks.append(item)

    stats = {
        "tradeable": tradeable,
        "picks": len(picks),
        "a_count": sum(1 for item in picks if item["grade"] == "A"),
        "b_count": sum(1 for item in picks if item["grade"] == "B"),
        "watch": len(watch),
        "sector_limit": config.MAX_PER_SECTOR,
        "total_limit": config.MAX_TOTAL,
    }
    return picks, watch, stats

# -*- coding: utf-8 -*-
"""autosel · 流水线编排（L0 → L6）。

一次调用做完：冻结快照 → 判状态 → 洗池 → 板块前置 → 公式路由 → 打分分级
→ 写输出契约 → 回填校准。任何一环失败都带着原因退出，不静默跳过。
"""
import time
from datetime import datetime

import pandas as pd

from . import backfill, config, formulas, panel, report, score, sector, state, universe

TODAY_COLS = [
    "code", "name", "date", "dt", "open", "high", "low", "close", "pre_close", "pct_chg",
    "is_limit_up", "is_limit_down", "volume", "amount", "volume_ratio", "vol_ratio_5",
    "amt_ratio_20", "total_mv", "circ_mv", "turnover_rate", "amplitude",
    "chg5", "chg10", "chg20", "chg60", "dev_ma10", "dev_ma20", "dev_ma60",
    "pos20", "pos60", "up_days", "down_days", "mx_prev", "mx_peak10", "close_gt_open",
    "MA5", "MA10", "MA20", "MA60", "ATR14", "ATR14_Pct", "RSI6", "RSI14", "BB_Width",
    "K", "D", "J", "DIF", "DEA", "MACD", "MA30_Slope", "ADX14",
    "sig_cross_ma20", "sig_ma_bull", "sig_macd_gold", "sig_vol_surge", "sig_high20",
    "bb_bull", "bb_gap", "gs_zone", "gs_gap", "radar_bull", "radar_gap",
    "trend_pos_ok", "trend_pos", "org_active", "org_mx", "five_score",
]


class Abort(Exception):
    """数据完整性不达标 —— 宁可不输出，也不输出错的。"""


def _check_snapshot(today, hist, trade_date, meta):
    """L0 快照完整性校验（设计稿 4 条硬校验 + 涨停家数异常告警）。"""
    warnings = []
    checks = []
    traded = today[today["date"].astype(str) == today["dt"].astype(str)]
    if traded.empty:
        raise Abort("当日无任何成交记录（疑似数据未更新）")

    missing = {}
    for column in config.KEY_FIELDS:
        if column not in today.columns:
            missing[column] = 1.0
            continue
        values = pd.to_numeric(today[column], errors="coerce")
        missing[column] = round(float(values.isna().mean()), 4)
    coverage = 1 - (sum(missing.values()) / len(missing))
    checks.append({"item": "关键字段缺失率", "value": round(1 - coverage, 4),
                   "limit": round(1 - config.DATA_MIN_COVERAGE, 4),
                   "pass": coverage >= config.DATA_MIN_COVERAGE})
    if coverage < config.DATA_MIN_COVERAGE:
        raise Abort("关键字段缺失率 %.1f%% 超过阈值（%s）"
                    % ((1 - coverage) * 100, missing))

    counts = hist.groupby("dt").size()
    previous = counts[counts.index < trade_date].tail(5)
    total = int(len(today))
    if len(previous) >= 3:
        average = float(previous.mean())
        deviation = abs(total - average) / average if average else 0.0
        checks.append({"item": "股票总数偏离前5日均值", "value": round(deviation, 4),
                       "limit": config.COUNT_DEV_MAX, "pass": deviation <= config.COUNT_DEV_MAX})
        if deviation > config.COUNT_DEV_MAX:
            raise Abort("股票总数 %d 偏离前 5 日均值 %.1f%%" % (total, deviation * 100))
    else:
        checks.append({"item": "股票总数偏离前5日均值", "value": None,
                       "limit": config.COUNT_DEV_MAX, "pass": True, "note": "历史样本不足，跳过"})

    pct = pd.to_numeric(traded["pct_chg"], errors="coerce").fillna(0)
    zero_ratio = round(float((pct.abs() < 1e-9).mean()), 4)
    checks.append({"item": "涨跌幅全0占比", "value": zero_ratio,
                   "limit": config.ZERO_PCT_MAX, "pass": zero_ratio <= config.ZERO_PCT_MAX})
    if zero_ratio > config.ZERO_PCT_MAX:
        raise Abort("涨跌幅全 0 占比 %.0f%%，数据疑似未更新" % (zero_ratio * 100))

    limits = traded.groupby("dt")["is_limit_up"].apply(
        lambda s: int(pd.to_numeric(s, errors="coerce").fillna(0).gt(0.5).sum()))
    today_limit = int(limits.get(trade_date, 0))
    previous_limit = limits[limits.index < trade_date].tail(5)
    spike = None
    if len(previous_limit) >= 3 and float(previous_limit.mean()) > 0:
        average = float(previous_limit.mean())
        ratio = today_limit / average if average else 1.0
        spike = round(ratio, 2)
        ok = (1 / config.LIMIT_SPIKE) <= ratio <= config.LIMIT_SPIKE
        checks.append({"item": "涨停家数/前5日均值", "value": spike,
                       "limit": config.LIMIT_SPIKE, "pass": ok})
        if not ok:
            warnings.append("涨停家数 %d 家，为前 5 日均值 %.1f 家的 %.2f 倍，注意数据异常"
                            % (today_limit, average, ratio))

    last = meta.get("last_date")
    if last and trade_date > last:
        raise Abort("面板最新日期是 %s，早于本次交易日 %s（数据未更新）" % (last, trade_date))
    if last and trade_date < last:
        warnings.append("回算历史日期 %s（面板最新 %s），仅供复盘校准" % (trade_date, last))

    snapshot = {
        "snapshot_id": "%s@%s" % (trade_date, meta.get("built_at")),
        "data_version": meta.get("built_at"),
        "panel_last_date": meta.get("last_date"),
        "stocks": total,
        "traded": int(len(traded)),
        "limit_up": today_limit,
        "missing": missing,
        "checks": checks,
    }
    return snapshot, warnings


def _guard(t0):
    if time.monotonic() - t0 > config.TIMEOUT_SECONDS:
        raise Abort("流程超过 %d 秒未完成" % config.TIMEOUT_SECONDS)


def _preset_resonance(picks, counts, trade_date):
    """推荐名单里命中「策略选股」页预设公式前两项的汇总（独立于状态路由）。"""
    main_name, five_name = config.RESONANCE_NAMES
    groups = {"both": 0, "main": 0, "five": 0}
    for item in picks or []:
        names = set(item.get("preset_hits") or [])
        has_main = main_name in names
        has_five = five_name in names
        if has_main and has_five:
            groups["both"] += 1
        elif has_main:
            groups["main"] += 1
        elif has_five:
            groups["five"] += 1
    return {
        "date": trade_date,
        "basis": "按「策略选股」页预设公式前两项同口径直接比对，不依赖情绪状态路由",
        "market": {main_name: int(counts.get(main_name, 0)),
                   five_name: int(counts.get(five_name, 0))},
        "picks_total": len(picks or []),
        "both": groups["both"],
        "main": groups["main"],
        "five": groups["five"],
        "hit_total": groups["both"] + groups["main"] + groups["five"],
    }


def _base_payload(trade_date):
    return {
        "version": config.VERSION,
        "trade_date": trade_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": None,
        "status_text": "",
        "warnings": [],
    }


def run(trade_date=None, skip_backfill=False, backtest=False):
    """跑一轮自动选股，返回输出契约（同时落盘 latest.json / latest.html）。

    backtest=True 用于补跑历史日期：台账、校准、输出全部走 *_backtest 副本，
    不覆盖 latest、不动实盘公式权重。
    """
    t0 = time.monotonic()
    backfill.use_backtest(backtest)
    meta = panel.meta()
    if not meta.get("ok"):
        payload = _base_payload(panel.norm_date(trade_date) or "")
        payload.update(status="aborted", error=meta.get("error"))
        return report_payload(payload, backtest=backtest)

    days = panel.trading_days()
    target = panel.norm_date(trade_date) or (days[-1] if days else "")
    if target not in days:
        payload = _base_payload(target)
        payload.update(status="skipped", reason="%s 不是面板中的交易日" % (target or "未知"))
        return report_payload(payload, write=False, backtest=backtest)

    payload = _base_payload(target)
    try:
        window = panel.window(target, config.HISTORY_DAYS, config.WARMUP_DAYS)
        if len(window) < config.WARMUP_DAYS + 5:
            raise Abort("面板历史不足（只有 %d 个交易日），无法计算 250 日分位" % len(window))
        hist = panel.load(window, state.MARKET_COLS)
        _guard(t0)

        # ---------------- L0 快照 ----------------
        today = panel.day(target, TODAY_COLS)
        if today.empty:
            raise Abort("面板缺少 %s 的截面数据" % target)
        snapshot, warnings = _check_snapshot(today, hist, target, meta)
        payload["snapshot"] = snapshot
        payload["warnings"] = warnings
        _guard(t0)

        # ---------------- L1 状态识别 ----------------
        status = state.sentiment(hist, target)
        payload["state"] = status
        _guard(t0)

        # ---------------- L2 池清洗 ----------------
        pool, universe_info = universe.apply(today, hist)
        payload["universe"] = universe_info
        _guard(t0)

        # ---------------- L2b 板块前置 ----------------
        pool = sector.enrich(pool)
        pool, gate_info = sector.gate(pool, status["state"])
        payload["sector_gate"] = gate_info
        _guard(t0)

        # ---------------- L3 公式路由 ----------------
        weights, paused = backfill.load_weights()
        pool = formulas.mark(pool, status["state"], weights)
        hits = pool[pool["hit_count"] > 0].reset_index(drop=True)
        payload["hit_total"] = int(len(hits))
        payload["route"] = [formulas.BY_KEY[k]["name"] for k in formulas.route(status["state"])]
        payload["paused_formulas"] = paused
        # 策略选股预设公式前两项（主信号 / 五项共振）：全市场按快照同口径直接比对，
        # 不受情绪状态路由限制 —— 非进攻期也要能回答「名单里有多少只命中预设公式」
        preset_counts, preset_by_code = formulas.preset_marks(today)
        if len(hits):
            hits = hits.copy()
            hits["preset_hits"] = hits["code"].astype(str).map(
                lambda code: list(preset_by_code.get(code, [])))
        if len(hits) > 500:
            payload["warnings"].append("命中 %d 只，超过 500 只警戒线，选股条件可能过松" % len(hits))
        _guard(t0)

        # ---------------- L4 打分与分级 ----------------
        scored = score.apply(hits, status["state"], status["confidence"], weights) if len(hits) else hits
        picks, watch, pick_stats = score.select(scored, status["state"], status["confidence"])
        payload["picks"] = picks
        payload["watch"] = watch
        payload["selection"] = pick_stats
        payload["preset_resonance"] = _preset_resonance(picks, preset_counts, target)
        _guard(t0)

        # ---------------- L6 回填（先补历史，再记今天的账） ----------------
        if skip_backfill:
            payload["backfill"] = {"filled": 0, "pending": 0, "skipped": True}
        else:
            payload["backfill"] = backfill.fill_pending(target)
            backfill.record_picks(picks, status, target)
            calibration = backfill.save_calibration(status)
            payload["calibration"] = {"weights": calibration["weights"],
                                      "paused": calibration["paused"],
                                      "stats": calibration["stats"]}
        _guard(t0)

        # ---------------- 状态判定 ----------------
        if status["state"] == "ebb" and not status["allow_tradeable"]:
            payload["status"] = "no_candidate"
            payload["reason"] = "退潮期不输出可交易名单，只更新观察池"
        elif status["confidence"] == "low":
            payload["status"] = "degraded"
            payload["reason"] = "情绪分距档位边界 %.1f 分，置信度不足，降级为只出观察池" % status["edge_distance"]
        elif not picks:
            payload["status"] = "no_candidate"
            payload["reason"] = "候选池 %d 只，命中公式 %d 只，没有达到 B 级门槛的标的" % (
                universe_info["after"], len(hits))
        else:
            payload["status"] = "ok"
            payload["reason"] = ""
        return report_payload(payload, backtest=backtest)

    except Abort as exc:
        payload.update(status="aborted", error=str(exc))
        return report_payload(payload, backtest=backtest)
    except Exception as exc:  # noqa: BLE001
        payload.update(status="aborted", error="%s: %s" % (type(exc).__name__, exc))
        return report_payload(payload, backtest=backtest)


def report_payload(payload, write=True, backtest=False):
    """补空字段并落盘；写盘失败不影响返回。"""
    for key, default in (("picks", []), ("watch", []), ("warnings", []),
                         ("state", {}), ("universe", {}), ("sector_gate", {}),
                         ("snapshot", {}), ("selection", {}), ("backfill", {}),
                         ("calibration", {}), ("preset_resonance", {}), ("hit_total", 0)):
        payload.setdefault(key, default)
    payload.setdefault("status_text", report.STATUS_CN.get(payload.get("status"), ""))
    if write and payload.get("trade_date"):
        try:
            payload["paths"] = report.save(payload, backtest=backtest)
        except Exception as exc:  # noqa: BLE001
            payload["warnings"].append("输出落盘失败：%s" % exc)
    return payload

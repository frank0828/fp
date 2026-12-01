# -*- coding: utf-8 -*-
"""
data_hub 统一 CLI（子命令式，收敛旧 2 菜单 + 11 bat）。

用法：
    python -m data_hub <command> [options]

命令（方案 §8）：
    stock       个股 K 线   (--period daily|weekly|monthly  --code CODE | --all  --incremental [--snapshot]；--all 周/月线走批量历史补齐，--snapshot 走每日动态快照覆盖当周/月)
    minute      分钟线      (--period 1|5  --code CODE | --existing)
    index       指数        (--period all|daily|weekly|monthly  --code TS_CODE | 无--code=全量逐代码并发 --workers N)
    concept     概念        (--action list|constituents|kline|hot；constituents 加 --workers N；kline 无--limit 走批量)
    industry    行业        (--action summary|constituents|sw_kline|sw_constituents|sectors；成分类加 --workers N；sw_kline 无--limit 走批量)
    indicators  每日指标    (--code CODE | --all  --workers N)
    dividend    分红送股    (--code CODE | --all | --update | --query CODE  --workers N)
    features    日线特征    (--code CODE | --all  --incremental | --force)
    weekly-feat 周期策略指标 (--period weekly|monthly  --code CODE | --all  --workers N)
    index-feat  指数周线指标 (--code TS_CODE | 无--code=全部；MA10/30/50/100+MA30_Slope，就地写回周线CSV)
    market-env  市场环境标注 (--code CODE | 无--code=全部；沪深300/中证500 MA10>MA30 牛熊4态，写回个股周线)
    realtime    实时        (--action synth|minute  --once  --test)
    pipeline    编排        (daily|weekly|full|auto|bootstrap；bootstrap 加 --yes/--start/--limit)
    doctor      ★自检：数据源可用性/token/路径/契约覆盖度
"""
from __future__ import annotations

import argparse
import sys
from typing import List, Optional
from .collectors.base import as_result


# ============================================================
# 各子命令处理器（返回进程退出码）
# ============================================================
def cmd_stock(a) -> int:
    from .collectors import stock_kline
    if getattr(a, "ensure_listed", False):
        # 上市名单兜底：建档 + 缺周期全历史回补（日更第一步同款，可手动重跑）
        summary = stock_kline.ensure_listed_universe(verbose=True)
        from .collectors.base import as_result
        return as_result(summary).exit_code
    if a.all:
        # 周/月线：--snapshot 走每日动态快照（stk_weekly_monthly 覆盖当周/月），否则 bulk-by-date 历史补齐；日线逐个
        if a.period in ("weekly", "monthly"):
            if getattr(a, "snapshot", False):
                stock_kline.collect_period_snapshot(a.period, verbose=True)
            else:
                stock_kline.collect_period_bulk(a.period, verbose=True)
        else:
            stock_kline.collect_all(period=a.period, limit=a.limit,
                                    incremental=a.incremental, verbose=True)
    elif a.code:
        r = stock_kline.collect_one(a.code, None, a.period,
                                    incremental=a.incremental, verbose=True)
        print(f"结果: ok={r.ok} {getattr(r, 'message', '')}")
        return 0 if r.ok else 1
    else:
        print("❌ 需指定 --code CODE 或 --all")
        return 2
    return 0


def cmd_minute(a) -> int:
    from .collectors import minute_kline
    periods: Optional[List[str]] = [a.period] if a.period else None
    if a.code:
        result = minute_kline.collect_many([a.code], periods=periods,
                                           incremental=a.incremental, verbose=True)
    else:
        result = minute_kline.collect_existing(periods=periods,
                                               incremental=a.incremental, verbose=True)
    return as_result(result).exit_code


def cmd_index(a) -> int:
    from .collectors import index_data
    if a.code:
        # collect_index 只认 daily|weekly|monthly；--period all 在此展开为三期，避免把 "all" 透传导致「取数为空」
        periods = ["daily", "weekly", "monthly"] if a.period == "all" else [a.period]
        failed = False
        for p in periods:
            r = index_data.collect_index(a.code, p, True, True)
            # 「无新数据/取数为空」= 已是最新，不算失败；仅接口异常（取数失败）才视为错误
            if r.message and r.message.startswith("取数失败"):
                failed = True
        # 当期周/月线重采样：tushare 只发已完结周期，用日线补出进行中的 bar（与 pipeline _index 对齐）。
        # 放在 collect 之后且不因空数据提前返回——增量「无新数据」时本地日线仍可能已更新，当期 bar 照样要补。
        if a.period in ("all", "weekly"):
            index_data.synthesize_index_period_from_daily(a.code, "weekly", verbose=True)
        if a.period in ("all", "monthly"):
            index_data.synthesize_index_period_from_daily(a.code, "monthly", verbose=True)
        return 1 if failed else 0
    # 全量：指数不走 bulk（Phase 0 实证 trade_date= 受 1000 行截断），改逐代码并发
    index_data.collect_all_indices(period=a.period, verbose=True, workers=a.workers)
    # 当期周/月线重采样（与 pipeline daily/weekly 的 _index 保持一致）
    if a.period in ("all", "weekly"):
        index_data.synthesize_all_indices(period="weekly", verbose=True)
    if a.period in ("all", "monthly"):
        index_data.synthesize_all_indices(period="monthly", verbose=True)
    return 0


def cmd_concept(a) -> int:
    from .collectors import concept
    if a.action == "list":
        concept.collect_concept_list(index_type=a.index_type, verbose=True)
    elif a.action == "kline":
        # 无 --limit 走按交易日批量（bulk-by-date）；指定 --limit 仍走逐概念
        if a.limit:
            concept.collect_concept_kline(limit=a.limit, verbose=True)
        else:
            concept.collect_concept_kline_bulk(verbose=True)
    elif a.action == "constituents":
        concept.collect_concept_constituents(limit=a.limit, verbose=True, workers=a.workers)
    elif a.action == "hot":
        concept.collect_hot_concepts(verbose=True)
    else:
        print(f"❌ 未知 --action {a.action}")
        return 2
    return 0


def cmd_industry(a) -> int:
    from .collectors import industry
    if a.action == "summary":
        industry.collect_ths_industry_summary(verbose=True)
    elif a.action == "constituents":
        industry.collect_ths_industry_constituents(limit=a.limit, verbose=True, workers=a.workers)
    elif a.action == "sw_kline":
        # 无 --limit 走按交易日批量（bulk-by-date）；指定 --limit 仍走逐行业
        if a.limit:
            industry.collect_sw_kline(level=a.level, limit=a.limit, verbose=True)
        else:
            industry.collect_sw_kline_bulk(level=a.level, verbose=True)
    elif a.action == "sw_constituents":
        industry.collect_sw_constituents(verbose=True, workers=a.workers)
    elif a.action == "sectors":
        industry.collect_sector_boards(verbose=True)
    else:
        print(f"❌ 未知 --action {a.action}")
        return 2
    return 0


def cmd_indicators(a) -> int:
    from .collectors import daily_indicators
    if a.all:
        daily_indicators.collect_all(limit=a.limit, verbose=True, workers=a.workers)
    elif a.code:
        r = daily_indicators.collect_one(a.code, verbose=True)
        return 0 if r.ok else 1
    else:
        print("❌ 需指定 --code CODE 或 --all")
        return 2
    return 0


def cmd_dividend(a) -> int:
    from .collectors import dividend
    if a.query:
        df = dividend.query(a.query, verbose=True)
        return 0 if df is not None else 1
    if a.update:
        dividend.update_all(verbose=True, workers=a.workers, delay=a.delay)
        return 0
    if a.all:
        dividend.collect_all(limit=a.limit, verbose=True, workers=a.workers, delay=a.delay)
        return 0
    if a.code:
        r = dividend.collect_one(a.code, verbose=True)
        print(f"结果: ok={r.ok} {r.message}")
        return 0 if r.ok else 1
    print("❌ 需指定 --code CODE | --all | --update | --query CODE")
    return 2


def cmd_features(a) -> int:
    from .features import builder
    from .storage import paths
    if a.all:
        builder.build_all(workers=a.workers, force=a.force,
                          incremental_only=a.incremental, extended=not a.base_only)
    elif a.code:
        folder = paths.find_folder_by_code(a.code)
        if folder is None:
            print(f"❌ 未找到股票目录: {a.code}")
            return 1
        r = builder.build_one(folder, force=a.force, extended=not a.base_only)
        print(f"结果: {r}")
        return 0 if r.get("ok") else 1
    else:
        print("❌ 需指定 --code CODE 或 --all")
        return 2
    return 0


def cmd_weekly_feat(a) -> int:
    from .features import weekly as fweekly
    if a.all:
        fweekly.build_all(period=a.period, verbose=True, workers=a.workers)
    elif a.code:
        r = fweekly.build_period_one(a.code, None, a.period)
        print(f"结果: {r}")
        return 0 if r.get("ok") else 1
    else:
        print("❌ 需指定 --code CODE 或 --all")
        return 2
    return 0


def cmd_index_feat(a) -> int:
    from .features import index_weekly as fiw
    if a.code:
        r = fiw.build_index_one(a.code, verbose=True)
        print(f"结果: {r}")
        return 0 if r else 1
    fiw.build_all(verbose=True)
    return 0


def cmd_market_env(a) -> int:
    from .features import market_env
    if a.code:
        r = market_env.annotate_one(a.code, verbose=True)
        print(f"结果: ok={r.get('ok')} {r.get('message', '')}")
        return 0 if r.get("ok") or r.get("skipped") else 1
    market_env.annotate_all(verbose=True, workers=a.workers, limit=a.limit)
    return 0


def cmd_realtime(a) -> int:
    from .collectors import realtime
    codes = a.codes.split(",") if a.codes else None
    if a.action == "synth":
        realtime.run_realtime_synth(codes=codes, test_mode=a.test, once=a.once, verbose=True)
    elif a.action == "minute":
        periods = a.periods.split(",") if a.periods else None
        realtime.run_realtime_minute(codes=codes, periods=periods,
                                     test_mode=a.test, verbose=True)
    else:
        print(f"❌ 未知 --action {a.action}")
        return 2
    return 0


def cmd_pipeline(a) -> int:
    from . import pipeline
    mode = a.mode
    if mode == "daily":
        return as_result(pipeline.run_daily()).exit_code
    elif mode == "weekly":
        return as_result(pipeline.run_weekly()).exit_code
    elif mode == "full":
        return as_result(pipeline.run_full()).exit_code
    elif mode == "bootstrap":
        return as_result(pipeline.run_bootstrap(yes=a.yes, start_date=a.start, limit=a.limit)).exit_code
    elif mode == "auto":
        pipeline.run_auto()
    else:
        print(f"❌ 未知 pipeline 模式 {mode}")
        return 2
    return 0


def cmd_audit(a) -> int:
    from .audit import run_audit
    from .config import DATA_DIR
    try:
        result = run_audit(a.data_root or DATA_DIR, a.report_dir, workers=a.workers,
                           batch_rows=a.batch_rows, resume=a.resume, verbose=True,
                           inventory_only=a.inventory_only, include_prefixes=a.include_prefix)
    except (ValueError, PermissionError) as exc:
        print(f"审计参数错误：{exc}")
        return 2
    except OSError as exc:
        print(f"审计未完成：{type(exc).__name__}，原始数据未修复")
        return 1
    print(f"审计登记 {result['accounted_files']}/{result['enumerated_files']} | "
          f"内容检查完整={result['content_complete']} | 质量={result['quality_state']} | "
          f"报告={result['report_dir']}")
    return result["exit_code"]


def cmd_audit_summary(a) -> int:
    from .audit_summary import build_audit_summary
    try:
        result = build_audit_summary(a.audit_dir, a.inventory_audit, a.report_dir,
                                     previous_inventory=a.previous_inventory, verbose=True)
    except (ValueError, PermissionError) as exc:
        print(f"分域汇总参数或证据错误：{exc}")
        return 2
    except OSError as exc:
        print(f"分域汇总未完成：{type(exc).__name__}，输入证据未被改写")
        return 1
    print(f"分域汇总：域={len(result['domains'])} | 覆盖={result['covered_files']}/{result['inventory_files']} | "
          f"未覆盖={result['uncovered_files']} | 生产准入={result['production_admission']}")
    return result["exit_code"]


def cmd_audit_report(a) -> int:
    from .audit_reports import build_audit_report
    from .config import PROJECT_ROOT
    try:
        result = build_audit_report(a.audit_dir, a.report_dir, previous_audit=a.previous_audit,
                                    repo_root=a.repo_root or PROJECT_ROOT, verbose=True)
    except (ValueError, KeyError, TypeError, PermissionError) as exc:
        print(f"依赖报告参数或证据错误：{type(exc).__name__}，请核对输入批次及独立输出目录")
        return 2
    except OSError as exc:
        print(f"依赖报告未完成：{type(exc).__name__}，原有证据和生产数据未修复")
        return 1
    print(f"依赖用途报告生成：资产={result['asset_count']} | "
          f"语义覆盖={result['semantic_dependency_coverage']} | 生产准入=未批准 | 报告={a.report_dir}")
    return result["exit_code"]


def cmd_doctor(a) -> int:
    from .config import (DATA_DIR, STOCK_DATA_ROOT, INDEX_DATA_ROOT,
                         CONCEPT_DATA_ROOT, INDUSTRY_ROOT, ENV_PATH)
    from .sources import base as sbase, env
    from .storage import paths

    print("=" * 78)
    print(" data_hub 数据自检（doctor）")
    print("=" * 78)

    # 1. Token
    tok = env.get_tushare_token()
    print(f"\n[Token] .env={ENV_PATH}")
    print(f"  TUSHARE_TOKEN: {'已配置' if tok else '❌ 未配置'}")

    # 2. 数据源可用性
    print("\n[数据源可用性]")
    avail = sbase.check_availability()
    for name, info in avail.items():
        flag = "✓" if info["available"] else "✗"
        tier = info.get("tier") or "?"
        note = info.get("note") or ""
        print(f"  [{flag}] {name:<10} tier={tier:<8} token={'需' if info.get('needs_token') else '否'}"
              + (f"  {note}" if note else ""))

    # 3. 关键路径
    print("\n[关键路径]")
    for label, p in (("DATA_DIR", DATA_DIR), ("STOCK_DATA_ROOT", STOCK_DATA_ROOT),
                     ("INDEX_DATA_ROOT", INDEX_DATA_ROOT), ("CONCEPT_DATA_ROOT", CONCEPT_DATA_ROOT),
                     ("INDUSTRY_ROOT", INDUSTRY_ROOT)):
        print(f"  [{'✓' if p.exists() else '✗'}] {label:<18} {p}")

    # 4. 契约覆盖度
    print("\n[契约覆盖度]")
    folders = list(paths.iter_stock_folders(STOCK_DATA_ROOT))
    print(f"  个股目录数: {len(folders)}")
    if folders:
        code, name, folder = folders[0]
        daily = paths.daily_csv(code, name)
        weekly = paths.kline_csv(code, name, "weekly")
        monthly = paths.kline_csv(code, name, "monthly")
        feats = folder / "日线" / f"{code}_daily_features.parquet"
        print(f"  抽样 {code} {name}:")
        for lbl, p in (("日线CSV", daily), ("周线CSV", weekly),
                       ("月线CSV", monthly), ("特征parquet", feats)):
            print(f"    [{'✓' if p.exists() else '✗'}] {lbl:<12} {p.name}")

    ok_sources = sum(1 for v in avail.values() if v["available"])
    print("\n" + "=" * 78)
    print(f" 小结: 数据源 {ok_sources}/{len(avail)} 可用 | token {'有' if tok else '无'}"
          f" | 个股目录 {len(folders)}")
    print("=" * 78)
    return 0


# ============================================================
# 参数解析
# ============================================================
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m data_hub",
        description="data_hub 数据收集核心 · 统一 CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="command", required=True)

    # stock
    s = sub.add_parser("stock", help="个股 K 线（日/周/月）")
    s.add_argument("--period", default="daily", choices=["daily", "weekly", "monthly"])
    s.add_argument("--code", help="6 位股票代码")
    s.add_argument("--all", action="store_true", help="遍历磁盘全部已建档股票")
    s.add_argument("--snapshot", action="store_true",
                   help="周/月线走每日动态快照（stk_weekly_monthly 覆盖刷新当周/当月），而非 bulk 历史补齐")
    s.add_argument("--limit", type=int, default=None)
    s.add_argument("--incremental", action="store_true", default=True)
    s.add_argument("--ensure-listed", dest="ensure_listed", action="store_true",
                   help="上市名单兜底：对名单内无目录/缺周期 CSV 的股票建档并全历史回补（不复权）")
    s.set_defaults(func=cmd_stock)

    # minute
    m = sub.add_parser("minute", help="分钟线（1/5min）")
    m.add_argument("--period", default=None, choices=["1", "5"], help="缺省=1和5都采")
    m.add_argument("--code", help="6 位股票代码")
    m.add_argument("--incremental", action="store_true", default=True)
    m.set_defaults(func=cmd_minute)

    # index
    ix = sub.add_parser("index", help="指数数据")
    ix.add_argument("--period", default="all", choices=["all", "daily", "weekly", "monthly"])
    ix.add_argument("--code", help="指数 ts_code（如 000300.SH）")
    ix.add_argument("--workers", type=int, default=6, help="无 --code 全量时逐代码并发数")
    ix.set_defaults(func=cmd_index)

    # concept
    c = sub.add_parser("concept", help="概念（列表/成分/K线/热点）")
    c.add_argument("--action", default="kline",
                   choices=["list", "constituents", "kline", "hot"])
    c.add_argument("--index-type", dest="index_type", default="ALL",
                   choices=["ALL", "NI", "N", "I", "S", "R"])
    c.add_argument("--limit", type=int, default=None)
    c.add_argument("--workers", type=int, default=4, help="成分股并发数（kline 无 --limit 时走批量）")
    c.set_defaults(func=cmd_concept)

    # industry
    ind = sub.add_parser("industry", help="行业（申万/同花顺）")
    ind.add_argument("--action", default="summary",
                     choices=["summary", "constituents", "sw_kline", "sw_constituents", "sectors"])
    ind.add_argument("--level", default="all", choices=["all", "L1", "L2", "L3"])
    ind.add_argument("--limit", type=int, default=None)
    ind.add_argument("--workers", type=int, default=4, help="成分类并发数（sw_kline 无 --limit 时走批量）")
    ind.set_defaults(func=cmd_industry)

    # indicators
    di = sub.add_parser("indicators", help="每日指标收集")
    di.add_argument("--code", help="6 位股票代码")
    di.add_argument("--all", action="store_true")
    di.add_argument("--limit", type=int, default=None)
    di.add_argument("--workers", type=int, default=8)
    di.set_defaults(func=cmd_indicators)

    # dividend
    dv = sub.add_parser("dividend", help="分红送股数据（pro.dividend 13 字段）")
    dv.add_argument("--code", help="6 位股票代码（下载单只全历史）")
    dv.add_argument("--all", action="store_true", help="遍历磁盘全部股票（近 10 年，覆写）")
    dv.add_argument("--update", action="store_true", help="增量更新已有分红记录的股票")
    dv.add_argument("--query", help="查询指定股票分红历史 + 统计")
    dv.add_argument("--limit", type=int, default=None)
    dv.add_argument("--workers", type=int, default=4)
    dv.add_argument("--delay", type=float, default=0.3, help="每股请求间隔秒（tushare 限速）")
    dv.set_defaults(func=cmd_dividend)

    # features
    f = sub.add_parser("features", help="日线特征构建（base28+ext8 → parquet）")
    f.add_argument("--code", help="6 位股票代码")
    f.add_argument("--all", action="store_true")
    f.add_argument("--incremental", action="store_true", help="仅重建过期 parquet")
    f.add_argument("--force", action="store_true", help="强制全量重建")
    f.add_argument("--base-only", dest="base_only", action="store_true",
                   help="仅 28 base 列（严格实现旧 33 列契约）")
    f.add_argument("--workers", type=int, default=8)
    f.set_defaults(func=cmd_features)

    # weekly-feat
    wf = sub.add_parser("weekly-feat", help="周/月线策略指标重建")
    wf.add_argument("--period", default="weekly", choices=["weekly", "monthly"])
    wf.add_argument("--code", help="6 位股票代码")
    wf.add_argument("--all", action="store_true")
    wf.add_argument("--workers", type=int, default=8, help="--all 时多进程数")
    wf.set_defaults(func=cmd_weekly_feat)

    # index-feat
    iw = sub.add_parser("index-feat", help="指数周线指标重建（MA10/30/50/100+MA30_Slope）")
    iw.add_argument("--code", help="指数 ts_code（如 000300.SH）；缺省=全部指数")
    iw.set_defaults(func=cmd_index_feat)

    # market-env
    me = sub.add_parser("market-env", help="市场环境标注（沪深300/中证500 MA10>MA30 牛熊4态，写回个股周线）")
    me.add_argument("--code", help="6 位股票代码；缺省=全部个股")
    me.add_argument("--limit", type=int, default=None)
    me.add_argument("--workers", type=int, default=8)
    me.set_defaults(func=cmd_market_env)

    # realtime
    rt = sub.add_parser("realtime", help="实时（日线合成/分钟轮询）")
    rt.add_argument("--action", default="synth", choices=["synth", "minute"])
    rt.add_argument("--codes", help="逗号分隔的 6 位代码（缺省用默认名单）")
    rt.add_argument("--periods", help="逗号分隔分钟周期（minute 用，缺省 5,1）")
    rt.add_argument("--once", action="store_true", help="synth 只跑一轮")
    rt.add_argument("--test", action="store_true", help="测试模式（单轮/不常驻）")
    rt.set_defaults(func=cmd_realtime)

    # pipeline
    pl = sub.add_parser("pipeline", help="编排（daily/weekly/full/auto/bootstrap）")
    pl.add_argument("mode", choices=["daily", "weekly", "full", "auto", "bootstrap"])
    pl.add_argument("--yes", action="store_true", help="bootstrap：跳过交互确认")
    pl.add_argument("--start", default=None, help="bootstrap：个股全历史起点 YYYYMMDD（缺省 20100101）")
    pl.add_argument("--limit", type=int, default=None, help="bootstrap：仅采前 N 只股票（测试用）")
    pl.set_defaults(func=cmd_pipeline)

    audit = sub.add_parser("audit", help="只读全目录审计；不联网、不修复，输出独立报告")
    audit.add_argument("--data-root", help="输入根目录，缺省为配置的data")
    audit.add_argument("--report-dir", required=True, help="data/_meta/audits或_validation下的独立目录")
    audit.add_argument("--workers", type=int, default=1)
    audit.add_argument("--batch-rows", type=int, default=100000)
    audit.add_argument("--resume", action="store_true", help="校验版本后续扫同一报告")
    audit.add_argument("--inventory-only", action="store_true", help="只建立容量与路径清单，明确未检查内容")
    audit.add_argument("--include-prefix", action="append", metavar="PREFIX",
                       help="只审计该相对目录前缀下的资产（可重复）；路径语义与全库审计一致，报告仅覆盖本域")
    audit.set_defaults(func=cmd_audit)

    summary_parser = sub.add_parser("audit-summary", help="把多个已结束域批次对齐到一次全库枚举并列出未覆盖项")
    summary_parser.add_argument("--audit-dir", action="append", required=True, help="已结束的域批次目录，可重复")
    summary_parser.add_argument("--inventory-audit", required=True, help="一次全库枚举或全扫批次，作为分母")
    summary_parser.add_argument("--previous-inventory", help="更早的枚举批次，用于容量增长比较")
    summary_parser.add_argument("--report-dir", required=True, help="data/_meta/audits 或 _validation 下的独立目录")
    summary_parser.set_defaults(func=cmd_audit_summary)

    report = sub.add_parser("audit-report", help="从已结束审计批次生成静态依赖、用途和容量报告")
    report.add_argument("--audit-dir", required=True, help="已结束的只读审计报告目录")
    report.add_argument("--report-dir", required=True, help="独立的新报告目录；不会修改原审计批次")
    report.add_argument("--repo-root", help="只读源码根目录；缺省为当前项目")
    report.add_argument("--previous-audit", help="同一数据根的更早批次，用于分开统计生产/备份/验证容量变化")
    report.set_defaults(func=cmd_audit_report)

    # doctor
    doc = sub.add_parser("doctor", help="★自检：数据源/token/路径/契约覆盖度")
    doc.set_defaults(func=cmd_doctor)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\n已中断")
        return 130


if __name__ == "__main__":
    sys.exit(main())

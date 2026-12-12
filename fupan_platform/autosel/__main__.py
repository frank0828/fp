# -*- coding: utf-8 -*-
"""命令行入口：python -m autosel --date 20261202"""
import argparse
import json
import sys

from .runner import run
from .report import resonance_groups

# 打印时给每只票标上共振归属：双=两个预设公式都中，主=仅主信号，五=仅五项共振
RESONANCE_TAGS = (("both", "[双]"), ("main", "[主]"), ("five", "[五]"))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autosel", description="每日自动选股（L0~L6）")
    parser.add_argument("--date", default=None, help="交易日 YYYYMMDD 或 YYYY-MM-DD，缺省用面板最新日")
    parser.add_argument("--skip-backfill", action="store_true", help="跳过 L6 回填与台账记账")
    parser.add_argument("--backtest", action="store_true",
                        help="回测模式：补跑历史日期，只写 history_backtest/ 与 ledger_backtest.jsonl，"
                             "不覆盖 latest、不改实盘公式权重")
    parser.add_argument("--json", action="store_true", help="直接打印完整输出契约")
    args = parser.parse_args(argv)

    payload = run(args.date, skip_backfill=args.skip_backfill, backtest=args.backtest)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload.get("status") in ("ok", "no_candidate", "skipped") else 1

    status = payload.get("status")
    state = payload.get("state") or {}
    mode_tag = "【回测】" if payload.get("mode") == "backtest" else ""
    print("%s交易日 %s ｜ %s" % (mode_tag, payload.get("trade_date"),
                                payload.get("status_text") or status))
    if state:
        print("情绪温度 %s ｜ %s ｜ 置信度 %s ｜ 3日方向 %s"
              % (state.get("score"), state.get("state_cn"),
                 state.get("confidence"), state.get("direction_3d")))
    picks = payload.get("picks") or []
    groups = resonance_groups(payload)
    tags = {}
    for key, tag in RESONANCE_TAGS:
        for item in groups[key]:
            tags[item.get("code")] = tag
    if picks:
        print("-" * 76)
        for item in picks:
            print("%-4s %s %s %-6s 总分%s 收盘%s 板块%s ｜ %s"
                  % (tags.get(item.get("code"), "—"), item.get("grade"), item.get("code"),
                     item.get("name"), item.get("score"), item.get("close"),
                     item.get("sector") or "-", "/".join(item.get("formulas") or [])))
    else:
        print("可选名单为空：%s" % (payload.get("reason") or payload.get("error") or "无符合条件标的"))
    watch = payload.get("watch") or []
    if watch:
        print("观察池 %d 只：%s" % (len(watch), "、".join(i["name"] for i in watch[:10])))
    if payload.get("error"):
        print("中止原因：%s" % payload["error"])
    for warning in payload.get("warnings") or []:
        print("告警：%s" % warning)
    if payload.get("paths"):
        paths = payload["paths"]
        print("输出：%s" % (paths.get("latest_html") or paths.get("day_html")))
        if paths.get("resonance_md"):
            total = sum(len(rows) for rows in groups.values())
            print("共振清单：双公式 %d 只、仅主信号 %d 只、仅五项共振 %d 只（合计 %d）→ %s"
                  % (len(groups["both"]), len(groups["main"]), len(groups["five"]),
                     total, paths["resonance_md"]))
    return 0 if status in ("ok", "no_candidate", "skipped") else 1


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""autosel · L5 输出契约。

一次运行产出四份东西，落在 `fupan_platform/autosel_results/`：

    latest.json                机器读（门户 / 下游）
    latest.html                人读（双击即看，无外部依赖）
    history/<date>.json/.csv   按日归档，用于复盘与回填
    state_history.jsonl        情绪分与状态时间序列

`status` 一定是 ok / no_candidate / degraded / aborted / skipped 之一；
空名单必须显式写 no_candidate，不能默默返回空数组。
"""
import csv
import json
import os
from datetime import datetime

from . import config

STATUS_CN = {
    "ok": "正常出单",
    "no_candidate": "无符合条件标的（合法结果）",
    "degraded": "降级输出（只给观察池）",
    "aborted": "数据异常中止",
    "skipped": "非交易日跳过",
}
GRADE_CN = {"A": "A级", "B": "B级", "C": "C级", "O": "观察"}

CSS = """
*{box-sizing:border-box}
body{margin:0;padding:24px;background:#0f1115;color:#e6e8ef;
     font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
h1{font-size:20px;margin:0 0 4px}
.sub{color:#8b93a7;font-size:12px;margin-bottom:18px}
.card{background:#171a21;border:1px solid #232838;border-radius:10px;padding:16px 18px;margin-bottom:16px}
.card h2{font-size:15px;margin:0 0 12px;color:#cfd5e4}
.badge{display:inline-block;padding:2px 10px;border-radius:20px;font-size:12px;margin-right:8px}
.ok{background:#12361f;color:#4ade80}
.warn{background:#3a2a10;color:#fbbf24}
.bad{background:#3a1414;color:#f87171}
.mut{background:#232838;color:#9aa3b8}
.grid{display:flex;flex-wrap:wrap;gap:18px}
.kv{min-width:120px}
.kv b{display:block;font-size:18px;color:#fff}
.kv span{color:#8b93a7;font-size:12px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:#8b93a7;font-weight:500;border-bottom:1px solid #232838;padding:8px 6px}
td{border-bottom:1px solid #1d2230;padding:8px 6px;vertical-align:top}
tr:hover td{background:#1b1f29}
.tagA{color:#4ade80;font-weight:600}
.tagB{color:#60a5fa;font-weight:600}
.tagO{color:#9aa3b8}
.mini{color:#7b839a;font-size:12px}
.bar{display:inline-block;height:6px;border-radius:3px;background:#2b3244;width:60px;vertical-align:middle;margin-right:6px}
.bar i{display:block;height:6px;border-radius:3px;background:#4ade80}
.empty{color:#8b93a7;padding:10px 0}
"""


def _esc(value):
    text = "" if value is None else str(value)
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _status_class(status):
    return {"ok": "ok", "no_candidate": "mut", "degraded": "warn",
            "aborted": "bad", "skipped": "mut"}.get(status, "mut")


def _paths(trade_date, backtest=False):
    """回测只写 history_backtest/，绝不覆盖 latest.* 与实盘 history/。"""
    config.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    history = (config.HISTORY_BACKTEST_DIR if backtest
               else config.RESULTS_DIR / "history")
    history.mkdir(parents=True, exist_ok=True)
    out = {
        "day_json": history / ("%s.json" % trade_date),
        "day_csv": history / ("%s.csv" % trade_date),
        "day_html": history / ("%s.html" % trade_date),
    }
    if not backtest:
        out["latest_json"] = config.RESULTS_DIR / "latest.json"
        out["latest_html"] = config.RESULTS_DIR / "latest.html"
    return out


def _write_atomic(path, text):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


def _watch_changes(payload, backtest=False):
    """与上一交易日的观察池比对，给出新增/移出。"""
    trade_date = payload.get("trade_date") or ""
    history = (config.HISTORY_BACKTEST_DIR if backtest
               else config.RESULTS_DIR / "history")
    previous = None
    if history.exists():
        for path in sorted(history.glob("*.json"), reverse=True):
            if path.stem < trade_date:
                previous = path
                break
    if previous is None:
        return {"added": [], "removed": [], "previous": None}
    try:
        old = json.loads(previous.read_text(encoding="utf-8"))
    except ValueError:
        return {"added": [], "removed": [], "previous": None}
    old_codes = {item["code"]: item for item in old.get("watch") or []}
    new_codes = {item["code"]: item for item in payload.get("watch") or []}
    added = [new_codes[c] for c in new_codes if c not in old_codes]
    removed = [old_codes[c] for c in old_codes if c not in new_codes]
    return {"added": added, "removed": removed, "previous": previous.stem}


def _csv_rows(picks):
    rows = []
    for item in picks:
        dims = item.get("dims") or {}
        rows.append([
            item["code"], item["name"], GRADE_CN.get(item["grade"], item["grade"]),
            item["score"], item.get("close"), item.get("pct_chg"), item.get("turnover_rate"),
            item.get("amount_yi"), item.get("sector") or "", item.get("sector_score") or "",
            "/".join(item.get("formulas") or []),
            "趋势%s/量能%s/位置%s/板块%s/拥挤%s" % (dims.get("trend"), dims.get("volume"),
                                                dims.get("position"), dims.get("sector"),
                                                dims.get("crowd")),
            item.get("invalidate_if") or "",
        ])
    return rows


CSV_HEADER = ["代码", "名称", "级别", "总分", "收盘价", "涨跌幅%", "换手率%", "成交额(亿)",
              "主板块", "板块强度", "命中公式", "五维", "失效条件"]


def write_csv(path, picks):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADER)
        writer.writerows(_csv_rows(picks))


def _preset_label(item):
    """推荐名单每只票命中「策略选股」预设公式的短标签。"""
    names = set(item.get("preset_hits") or [])
    main_name, five_name = config.RESONANCE_NAMES
    has_main = main_name in names
    has_five = five_name in names
    if has_main and has_five:
        return "双公式"
    if has_main:
        return "主信号"
    if has_five:
        return "五项共振"
    return "—"


def _picks_table(picks, empty_text):
    if not picks:
        return '<div class="empty">%s</div>' % _esc(empty_text)
    parts = ['<table><tr><th>级别</th><th>代码</th><th>名称</th><th>总分</th><th>收盘</th>'
             '<th>涨跌</th><th>主板块</th><th>命中公式</th><th>预设公式</th><th>失效条件</th></tr>']
    for item in picks:
        dims = item.get("dims") or {}
        grade = item.get("grade") or "C"
        parts.append(
            "<tr><td class='tag%s'>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>"
            "<td>%s</td><td>%s <span class='mini'>%s</span></td><td class='mini'>%s</td>"
            "<td class='mini'>%s</td><td class='mini'>%s</td></tr>" % (
                grade, GRADE_CN.get(grade, grade), _esc(item["code"]), _esc(item["name"]),
                item.get("score"), item.get("close"), item.get("pct_chg"),
                _esc(item.get("sector") or "—"), item.get("sector_score") or "",
                _esc("/".join(item.get("formulas") or [])),
                _esc(_preset_label(item)), _esc(item.get("invalidate_if"))))
    parts.append("</table>")
    return "".join(parts)


def _state_card(state):
    score = state.get("score")
    state_cn = state.get("state_cn") or "—"
    conf = "high" if state.get("confidence") == "high" else "low"
    badge = "warn" if conf == "low" else "ok"
    subs = []
    for sub in state.get("subs") or []:
        pct = sub.get("pct") or 0
        subs.append("<tr><td>%s</td><td>%s</td><td>%s</td><td><span class='bar'>"
                    "<i style='width:%s%%'></i></span>%s</td></tr>" % (
                        _esc(sub.get("name")), sub.get("weight"),
                        "—" if sub.get("raw") is None else sub.get("raw"), pct, pct))
    return ("<div class='card'><h2>状态卡</h2>"
            "<div class='grid'>"
            "<div class='kv'><b>%s</b><span>状态</span></div>"
            "<div class='kv'><b>%s</b><span>情绪温度分</span></div>"
            "<div class='kv'><b>%s</b><span>3日方向</span></div>"
            "<div class='kv'><b>%s</b><span>置信度</span></div>"
            "<div class='kv'><b>%s 板</b><span>连板高度</span></div>"
            "</div><p class='sub'>%s ｜ 可交易名单：%s</p>"
            "<table><tr><th>子指标</th><th>权重</th><th>原始值</th><th>250日分位</th></tr>"
            "%s</table></div>") % (
        _esc(state_cn), score, state.get("direction_3d"),
        "<span class='badge %s'>%s</span>" % (badge, conf),
        (state.get("ladder") or {}).get("max_height"),
        _esc(state.get("state_desc")),
        "允许" if state.get("allow_tradeable") else "关闭（观察池）",
        "".join(subs))


def render_html(payload):
    picks = payload.get("picks") or []
    watch = payload.get("watch") or []
    state = payload.get("state") or {}
    status = payload.get("status")
    snapshot = payload.get("snapshot") or {}
    universe = payload.get("universe") or {}
    gate = payload.get("sector_gate") or {}
    backfill = payload.get("backfill") or {}
    stats = (payload.get("calibration") or {}).get("stats") or {}

    warnings = payload.get("warnings") or []
    warn_html = "".join("<div class='mini'>· %s</div>" % _esc(w) for w in warnings) or "<div class='empty'>无</div>"

    formula_rows = []
    for name, detail in (stats.get("by_formula") or {}).items():
        w20 = detail.get("w20") or {}
        alls = detail.get("all") or {}
        formula_rows.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            _esc(name), alls.get("n") or 0,
            "—" if alls.get("win_rate") is None else "%.0f%%" % (alls["win_rate"] * 100),
            "—" if alls.get("avg_premium") is None else "%.2f%%" % (alls["avg_premium"] * 100),
            "—" if w20.get("win_rate") is None else "%.0f%%" % (w20["win_rate"] * 100)))
    formula_html = "".join(formula_rows) or "<tr><td colspan='5' class='empty'>样本不足，暂不统计</td></tr>"

    changes = payload.get("watch_changes") or {}
    added = "、".join(_esc(i["name"]) for i in changes.get("added") or []) or "无"
    removed = "、".join(_esc(i["name"]) for i in changes.get("removed") or []) or "无"

    parts = [
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<title>自动选股 %s</title><style>%s</style></head><body>" % (
            _esc(payload.get("trade_date")), CSS),
        "<h1>自动选股 · %s</h1>" % _esc(payload.get("trade_date")),
        "<div class='sub'>生成于 %s ｜ 快照 %s ｜ 版本 %s</div>" % (
            _esc(payload.get("generated_at")), _esc(snapshot.get("snapshot_id")),
            _esc(payload.get("version"))),
        "<div class='card'><span class='badge %s'>%s</span>%s</div>" % (
            _status_class(status), _esc(STATUS_CN.get(status, status)),
            _esc(payload.get("status_text"))),
        _state_card(state),
        "<div class='card'><h2>候选池</h2><div class='grid'>"
        "<div class='kv'><b>%s</b><span>全市场</span></div>"
        "<div class='kv'><b>%s</b><span>清洗后</span></div>"
        "<div class='kv'><b>%s</b><span>板块前置门槛</span></div>"
        "<div class='kv'><b>%s</b><span>过板块前置</span></div>"
        "<div class='kv'><b>%s</b><span>命中公式</span></div></div>"
        "<p class='sub'>硬排除：%s ｜ 软排除：%s</p></div>" % (
            universe.get("before"), universe.get("after"), gate.get("threshold"),
            gate.get("after"), payload.get("hit_total"),
            _esc(json.dumps(universe.get("hard_excluded") or {}, ensure_ascii=False)),
            _esc(json.dumps(universe.get("soft_excluded") or {}, ensure_ascii=False))),
        "<div class='card'><h2>推荐名单（次日可交易）</h2>%s</div>" % (
            _picks_table(picks, "本次为空 —— 这是合法结果，不是故障。")),
        "<div class='card'><h2>公式共振清单</h2>%s</div>" % _resonance_card(payload),
        "<div class='card'><h2>观察池</h2>"
        "<p class='sub'>较上一交易日 新增：%s ｜ 移出：%s</p>%s</div>" % (
            added, removed, _picks_table(watch[:30], "观察池为空")),
        "<div class='card'><h2>回填与校准</h2>"
        "<p class='sub'>本次回填 %s 条，待补 %s 条 ｜ 已统计 %s 条 ｜ 暂停公式：%s</p>"
        "<table><tr><th>公式</th><th>累计命中</th><th>次日胜率</th><th>平均溢价</th>"
        "<th>近20日胜率</th></tr>%s</table></div>" % (
            backfill.get("filled"), backfill.get("pending"), stats.get("sample"),
            _esc("、".join((payload.get("calibration") or {}).get("paused") or []) or "无"),
            formula_html),
        "<div class='card'><h2>告警与说明</h2>%s</div>" % warn_html,
        "</body></html>",
    ]
    return "".join(parts)


# ---------------- 公式共振清单 ----------------
# 推荐名单里公式为「主信号 · 防过热+加速」「五项共振选股」的票单独出一份清单，
# 这两个公式与「策略选股」页（jrsds_xuangu/index.html 的 PRESETS）逐条同源：
# 同一套条件、同一份快照字段，两边命中结果天然一致，清单只是把名单按公式拆开看。

RESONANCE_TITLES = (
    ("both", "双公式共振（两个都命中）"),
    ("main", "仅主信号 · 防过热+加速"),
    ("five", "仅五项共振选股"),
)

MD_HEADER = ["代码", "名称", "级别", "总分", "收盘", "涨跌%", "换手%",
             "额(亿)", "主板块", "五维", "失效条件"]


def resonance_groups(payload):
    """把推荐名单按预设公式命中情况拆成三组：双共振 / 仅主信号 / 仅五项共振。

    新结果直接读每只票的 preset_hits（L3 按策略选股页预设公式同口径算好，
    不受情绪路由限制）；旧结果没有该字段时退回用命中公式（formulas）判断。
    """
    groups = {"both": [], "main": [], "five": []}
    main_name, five_name = config.RESONANCE_NAMES
    for item in payload.get("picks") or []:
        if "preset_hits" in item:
            names = set(item.get("preset_hits") or [])
        else:
            names = set(item.get("formulas") or [])
        has_main = main_name in names
        has_five = five_name in names
        if has_main and has_five:
            groups["both"].append(item)
        elif has_main:
            groups["main"].append(item)
        elif has_five:
            groups["five"].append(item)
    return groups


def _md_cell(value):
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _md_row(item):
    dims = item.get("dims") or {}
    five = "趋%s/量%s/位%s/板%s/挤%s" % (
        dims.get("trend"), dims.get("volume"), dims.get("position"),
        dims.get("sector"), dims.get("crowd"))
    cells = [
        item.get("code"), item.get("name"),
        GRADE_CN.get(item.get("grade"), item.get("grade")),
        item.get("score"), item.get("close"), item.get("pct_chg"),
        item.get("turnover_rate"), item.get("amount_yi"),
        item.get("sector") or "", five, item.get("invalidate_if") or "",
    ]
    return "| " + " | ".join(_md_cell(c) for c in cells) + " |"


def resonance_markdown(payload):
    """生成人读的共振清单（Markdown）。"""
    groups = resonance_groups(payload)
    total = sum(len(rows) for rows in groups.values())
    picks = payload.get("picks") or []
    state = payload.get("state") or {}
    route = payload.get("route") or []
    main_name, five_name = config.RESONANCE_NAMES
    summary = payload.get("preset_resonance") or {}
    market = summary.get("market") or {}

    lines = [
        "# 公式共振清单 · %s" % (payload.get("trade_date") or "—"),
        "",
        "> 口径：从「每日自动选股」当日推荐名单（%d 只）里，挑出满足「策略选股」页预设公式"
        "前两项（「%s」「%s」）的股票。" % (len(picks), main_name, five_name),
        "> 这两个公式与「策略选股」页（`/xuangu/`）的预设条件是同一套字段，命中口径完全一致；",
        "> 本清单按全市场快照字段直接比对，**不受情绪状态路由限制**（非进攻期也会列出命中的票）。",
        "",
        "情绪温度 %s ｜ %s ｜ 置信度 %s ｜ 本次路由公式 %s" % (
            state.get("score") or "—", state.get("state_cn") or "—",
            state.get("confidence") or "—", " / ".join(route) or "—"),
        "",
    ]
    if market:
        lines.append("全市场命中：%s %s 只、%s %s 只（与策略选股页同口径）" % (
            five_name, market.get(five_name, 0), main_name, market.get(main_name, 0)))
        lines.append("")
    lines.extend([
        "**名单 %d 只 → 命中这两个预设公式 %d 只**：" % (len(picks), total),
        "",
        "| 分组 | 只数 |",
        "|---|---|",
    ])
    for key, title in RESONANCE_TITLES:
        lines.append("| %s | %d |" % (title, len(groups[key])))
    lines.append("")

    for index, (key, title) in enumerate(RESONANCE_TITLES, 1):
        rows = groups[key]
        lines.append("## %d. %s · %d 只" % (index, title, len(rows)))
        lines.append("")
        if not rows:
            lines.append("（无）")
            lines.append("")
            continue
        lines.append("| " + " | ".join(MD_HEADER) + " |")
        lines.append("|" + "---|" * len(MD_HEADER))
        for item in rows:
            lines.append(_md_row(item))
        lines.append("")

    return "\n".join(lines)


def _resonance_card(payload):
    """latest.html 里的共振清单卡片（与 resonance/*.md 同一份口径）。"""
    groups = resonance_groups(payload)
    total = sum(len(rows) for rows in groups.values())
    main_name, five_name = config.RESONANCE_NAMES
    summary = payload.get("preset_resonance") or {}
    market = summary.get("market") or {}
    parts = [
        "<p class='sub'>推荐名单 %d 只 → 命中「%s」和/或「%s」"
        "（策略选股页预设口径直接比对，不受情绪路由限制） %d 只 ｜ "
        "双公式 %d、仅主信号 %d、仅五项共振 %d</p>" % (
            len(payload.get("picks") or []), _esc(main_name), _esc(five_name), total,
            len(groups["both"]), len(groups["main"]), len(groups["five"])),
    ]
    if market:
        parts.append("<p class='sub'>全市场命中：%s %s 只、%s %s 只（与策略选股页同口径）</p>" % (
            _esc(five_name), market.get(five_name, 0),
            _esc(main_name), market.get(main_name, 0)))
    for key, title in RESONANCE_TITLES:
        parts.append("<h3 style='font-size:13px;color:#cfd5e4;margin:14px 0 6px'>%s · %d 只</h3>"
                     % (_esc(title), len(groups[key])))
        parts.append(_picks_table(groups[key], "无"))
    return "".join(parts)


def write_resonance(payload):
    """单独落一份共振清单：latest.md 覆盖写，另按交易日留档一份。"""
    text = resonance_markdown(payload)
    config.RESONANCE_DIR.mkdir(parents=True, exist_ok=True)
    latest = config.RESONANCE_DIR / "latest.md"
    _write_atomic(latest, text)
    day = config.RESONANCE_DIR / ("%s.md" % (payload.get("trade_date") or "unknown"))
    _write_atomic(day, text)
    return {"resonance_md": str(latest), "day_resonance_md": str(day)}


def append_state_history(state):
    path = config.RESULTS_DIR / "state_history.jsonl"
    config.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    record = {"date": state.get("trade_date"), "score": state.get("score"),
              "state": state.get("state"), "confidence": state.get("confidence")}
    lines = []
    if path.exists():
        with open(path, encoding="utf-8") as f:
            lines = [line for line in f if line.strip()]
    lines = [line for line in lines if json.loads(line).get("date") != record["date"]]
    lines.append(json.dumps(record, ensure_ascii=False) + "\n")
    _write_atomic(path, "".join(lines))


def save(payload, backtest=False):
    trade_date = payload.get("trade_date") or "unknown"
    payload.setdefault("generated_at", datetime.now().isoformat(timespec="seconds"))
    payload.setdefault("mode", "backtest" if backtest else "live")
    payload["version"] = config.VERSION
    payload["watch_changes"] = _watch_changes(payload, backtest)
    payload["status_text"] = STATUS_CN.get(payload.get("status"), payload.get("status"))

    paths = _paths(trade_date, backtest)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    _write_atomic(paths["day_json"], text)
    write_csv(paths["day_csv"], (payload.get("picks") or []) + (payload.get("watch") or []))
    html = render_html(payload)
    _write_atomic(paths["day_html"], html)
    # latest / state_history 只服务实盘；回测碰了会让首页显示一个历史日期
    if not backtest:
        _write_atomic(paths["latest_json"], text)
        _write_atomic(paths["latest_html"], html)
        if payload.get("state"):
            append_state_history(payload["state"])
        # 共振清单跟实盘走；回测不写，避免 latest.md 显示一个历史日期
        paths.update(write_resonance(payload))
    return {key: str(value) for key, value in paths.items()}

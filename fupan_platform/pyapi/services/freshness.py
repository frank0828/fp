# -*- coding: utf-8 -*-
"""数据新鲜度巡检：各节点的“数据日期”与底层日线最新交易日一览。

为什么需要它：平台里一大半页面背后是**落盘快照**（阴阳谱、星空图、形态选股、
自动选股、板块热度资金流…），日更只把日线/面板更新到最新交易日，并不会顺手
重算这些快照。于是很容易出现“K线看盘已经是 12-11，星空图还停在 12-02”
这种各说各话的情况。这里把每份产物自己的 data_date 摆在一张表里，
跟日线基准一对比，谁落后了一眼就能看出来。
"""
import json
import os
from datetime import datetime

from .scan import _enumerate_daily, market_latest_date


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return None


def _norm_date(value):
    """20261211 / '2026-12-11 00:00:00' / '2026-12-11' 统一成 2026-12-11。"""
    d = str(value or '').strip()
    if len(d) >= 10 and d[4] == '-' and d[7] == '-':
        return d[:10]
    digits = ''.join(ch for ch in d if ch.isdigit())
    if len(digits) >= 8:
        return '%s-%s-%s' % (digits[:4], digits[4:6], digits[6:8])
    return d


def overview():
    """[{id,name,date,stale,count,note}]，按“行情 → 选股 → 扫描 → 数据源”排序。"""
    from . import alert, autosel, bkhot, margin, northsel, pattern, snapshot, spirit, starsky, techsel, yinyangpu

    latest = market_latest_date()
    rows = []

    def add(node_id, name, date, count=None, note=''):
        d = _norm_date(date)
        rows.append({
            'id': node_id,
            'name': name,
            'date': d,
            'latest': latest,
            'stale': bool(latest and d and d < latest),
            'count': count,
            'note': note,
        })

    # ---------- 行情基准 ----------
    try:
        add('daily', '日线行情（本地CSV）', latest, len(_enumerate_daily()),
            '所有节点新鲜度的基准（全市场取最新一根K线）')
    except Exception as exc:  # noqa: BLE001
        add('daily', '日线行情（本地CSV）', '', None, '读取失败：%s' % exc)

    try:
        m = snapshot.meta()
        add('panel', '面板截面（策略选股/K线/自选股）', m.get('last_date'), m.get('days'),
            '历史面板按月分区，日更重算')
    except Exception as exc:  # noqa: BLE001
        add('panel', '面板截面（策略选股/K线/自选股）', '', None, '读取失败：%s' % exc)

    # ---------- 秒级/日级快照 ----------
    try:
        bm = bkhot.meta()
        add('bkhot', '板块热度（资金流快照）', bm.get('date'), bm.get('stock_count'),
            '抓取于 %s' % (bm.get('fetched_at') or '—'))
    except Exception as exc:  # noqa: BLE001
        add('bkhot', '板块热度（资金流快照）', '', None, '读取失败：%s' % exc)

    try:
        d = _read_json(os.path.join(yinyangpu.RESULT_ROOT, 'latest.json')) or {}
        add('yinyangpu', '阴阳谱', d.get('data_date'), d.get('stock_count'),
            '窗口 %s 日 · 日更末尾自动重算' % (d.get('window') or '—'))
    except Exception as exc:  # noqa: BLE001
        add('yinyangpu', '阴阳谱', '', None, '读取失败：%s' % exc)

    try:
        d = _read_json(os.path.join(autosel.RESULTS, 'latest.json')) or {}
        add('autosel', '每日自动选股', d.get('trade_date'), len(d.get('picks') or []),
            '状态 %s · 推荐 %d 只 / 观察 %d 只' % (
                d.get('status') or '—', len(d.get('picks') or []), len(d.get('watch') or [])))
    except Exception as exc:  # noqa: BLE001
        add('autosel', '每日自动选股', '', None, '读取失败：%s' % exc)

    # ---------- 手动扫描（日更不重算，最容易被遗忘） ----------
    try:
        d = _read_json(os.path.join(starsky.RESULT_ROOT, 'latest.json')) or {}
        add('starsky', '星空图', d.get('data_date'), d.get('count'),
            '板块 %s · 上次扫描 %s' % (d.get('block') or '—', d.get('scan_date') or '—'))
    except Exception as exc:  # noqa: BLE001
        add('starsky', '星空图', '', None, '读取失败：%s' % exc)

    try:
        d = _read_json(os.path.join(pattern.RESULT_ROOT, 'latest.json')) or {}
        add('pattern', '形态选股', d.get('data_date'), d.get('matched_count'),
            '模板 %s 根 · 上次扫描 %s' % (d.get('window') or '—', d.get('scan_date') or '—'))
    except Exception as exc:  # noqa: BLE001
        add('pattern', '形态选股', '', None, '读取失败：%s' % exc)

    try:
        d = _read_json(os.path.join(techsel.RESULT_ROOT, 'latest.json')) or {}
        add('techsel', '技术选股', d.get('data_date') or d.get('scan_date'), d.get('triggered_count'),
            '上次扫描 %s %s' % (d.get('scan_date') or '—', d.get('scan_time') or ''))
    except Exception as exc:  # noqa: BLE001
        add('techsel', '技术选股', '', None, '读取失败：%s' % exc)

    try:
        d = _read_json(os.path.join(northsel.RESULT_ROOT, 'latest.json')) or {}
        quarters = d.get('data_dates') or []
        # 北向持股是季度口径，季度末日期天然早于最新交易日；这里按“上次扫描”判新鲜，
        # 季度口径放到说明里，避免整行永远标红造成误报。
        add('northsel', '北向选股', d.get('scan_date'), d.get('triggered_count'),
            '季度口径 %s · 上次扫描 %s %s' % (' vs '.join(quarters) or '—',
                                          d.get('scan_date') or '—', d.get('scan_time') or ''))
    except Exception as exc:  # noqa: BLE001
        add('northsel', '北向选股', '', None, '读取失败：%s' % exc)

    # ---------- 数据源（没有就没有页面内容） ----------
    try:
        m = spirit.meta()
        dates = m.get('dates') or []
        add('spirit', '短线精灵（1分钟K线）', dates[-1] if dates else '', m.get('universe'),
            '无数据属正常：本地未下载 data/1min' if not m.get('universe') else '1分钟历史K线')
    except Exception as exc:  # noqa: BLE001
        add('spirit', '短线精灵（1分钟K线）', '', None, '读取失败：%s' % exc)

    try:
        m = margin.meta()
        snap = m.get('snapshot') or {}
        add('margin', '两融（Tushare每日快照 + 东财补抓）', snap.get('latest') or '', snap.get('rows'),
            '快照 %s 个交易日 · 快照抓取于 %s · 东财缓存 %s 只' % (
                snap.get('dates') or 0, snap.get('fetched_at') or '—', m.get('cached')))
    except Exception as exc:  # noqa: BLE001
        add('margin', '两融（Tushare每日快照 + 东财补抓）', '', None, '读取失败：%s' % exc)

    try:
        m = alert.meta()
        fr = m.get('freshness') or []
        ready = [x for x in fr if x.get('available')]
        add('alert', '预警数据源（龙虎榜/评级/公告/调研/解禁/回购/增减持/质押）', '',
            len(ready),
            '已就绪 %d/%d 类 · 日更自动刷新，也可在预警中心手动拉取' % (len(ready), len(fr)))
    except Exception as exc:  # noqa: BLE001
        add('alert', '预警数据源（龙虎榜/评级/公告/调研/解禁/回购/增减持/质押）', '', None, '读取失败：%s' % exc)

    bad = [r for r in rows if r['stale']]
    return {
        'ok': True,
        'latest': latest,
        'checked_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'rows': rows,
        'stale_count': len(bad),
        'note': '“数据日期”是这份产物自己算出来的最新交易日；落后于日线基准即标红（stale）。'
                '扫描类（星空图/形态选股/技术选股/北向选股）是手动触发的结果，日更会自动追平星空图和形态选股。',
    }

# -*- coding: utf-8 -*-
"""板块指标 · 按日期回算服务。

板块指标不是用成分股聚合出来的，而是直接读各板块自己的指数日线
（data/concept_data_new、industry_data/sw_industry、ths_industry_data），
所以历史任意日期都能精确回算，不存在「用当前成分倒推历史」的偏差。

复用 jrsds_build_sectors.py 的计算逻辑（build_one），这里只负责
枚举板块、按 asof 截断、缓存结果。
"""
import csv
import glob
import json
import os
import sys
import threading

from .. import MIGRATION_ROOT

XUANGU = os.path.join(MIGRATION_ROOT, 'fupan_platform', 'jrsds_xuangu')
if XUANGU not in sys.path:
    sys.path.insert(0, XUANGU)

import jrsds_build_sectors as SB  # noqa: E402

FIELDS = ['pos20', 'pos60', 'pos120', 'chg5', 'chg20', 'chg60', 'chg120',
          'dd60', 'dd120', 'amp120', 'consol60', 'volRatio',
          'ma5', 'ma20', 'ma60', 'ma120', 'above20', 'above60', 'above120']

_lock = threading.Lock()
_CATALOG = None
_CACHE = {}
CACHE_MAX = 8


def _norm(d):
    s = ''.join(ch for ch in str(d or '') if ch.isdigit())
    return '%s-%s-%s' % (s[:4], s[4:6], s[6:]) if len(s) == 8 else ''


def catalog():
    """[(path, name, code, kind)]，顺序与 jrsds_build_sectors.main 一致（概念优先，code 去重）。"""
    global _CATALOG
    if _CATALOG is not None:
        return _CATALOG
    items = []
    seen = set()

    if os.path.isdir(SB.CONCEPT_DIR):
        for p in sorted(glob.glob(os.path.join(SB.CONCEPT_DIR, '*_daily.csv'))):
            base = os.path.basename(p)[:-len('_daily.csv')]
            if '_' not in base:
                continue
            name, code = base.rsplit('_', 1)
            if code in seen:
                continue
            seen.add(code)
            items.append((p, name, code, 'concept'))

    sw_names = {}
    for lv in ('L1', 'L2', 'L3'):
        fp = os.path.join(os.path.dirname(SB.SW_DIR), 'sw_industry_%s_20260319.csv' % lv)
        if not os.path.exists(fp):
            continue
        try:
            with open(fp, 'r', encoding='utf-8-sig', newline='') as f:
                for row in csv.DictReader(f):
                    ic = (row.get('index_code') or '').split('.')[0].strip()
                    nm = (row.get('industry_name') or '').strip()
                    if ic and nm:
                        sw_names[ic] = nm
        except Exception:
            continue
    if os.path.isdir(SB.SW_DIR):
        for p in sorted(glob.glob(os.path.join(SB.SW_DIR, '*_daily.csv'))):
            code = os.path.basename(p)[:-len('_daily.csv')]
            if not code.isdigit() or code in seen:
                continue
            seen.add(code)
            items.append((p, sw_names.get(code, '申万' + code), code, 'sw'))

    if os.path.isdir(SB.THS_DIR):
        for p in sorted(glob.glob(os.path.join(SB.THS_DIR, '*_daily.csv'))):
            base = os.path.basename(p)[:-len('_daily.csv')]
            if '_' not in base:
                continue
            name, code = base.rsplit('_', 1)
            if code in seen:
                continue
            seen.add(code)
            items.append((p, name, code, 'ths'))

    _CATALOG = items
    return items


def day(date):
    """某一天的板块截面；date 为空则用数据里最新的交易日。"""
    d = _norm(date)
    with _lock:
        if d and d in _CACHE:
            return _CACHE[d]

    items = []
    used = []
    for p, name, code, kind in catalog():
        try:
            res = SB.build_one(p, name, code, kind, asof=d or None)
        except Exception:
            continue
        if not res:
            continue
        r, last = res
        items.append(r)
        if last:
            used.append(last)

    if not d:
        raw = max(used) if used else ''
        d = _norm(raw) or raw

    payload = {'date': d, 'count': len(items), 'fields': FIELDS, 'items': items}
    if d:
        with _lock:
            _CACHE[d] = payload
            while len(_CACHE) > CACHE_MAX:
                _CACHE.pop(next(iter(_CACHE)))
    return payload


def as_js(date):
    """与 sectors.js 同格式的脚本体（便于前端直接 eval 替换）。"""
    return 'var SECTORS = ' + json.dumps(day(date), ensure_ascii=False,
                                         separators=(',', ':')) + ';'

# -*- coding: utf-8 -*-
"""个股融资融券（两融）日频明细 + 区间融资净买入。

数据源：东财 datacenter RPTA_WEB_RZRQ_GGMX（官方日频，含 RZJME 融资净买入额）。
本地无个股两融历史（data/margin 原不存在），按 data.md 规则首次查询时抓取并
统一存档 数据目录/margin/{code}.csv，之后优先读缓存；缓存末日早于查询
区间末日时重新抓取全量历史（每股每日至多一次）。

口径：区间融资净买入额 = Σ 区间内每日 RZJME（= 融资买入额 RZMRE - 融资偿还额
RZCHE，官方字段，非推断）。融资余额变动 = 末日余额 - 首日余额，含利息费用，
与净买入额不完全相等，前端分开标注。非两融标的返回 eligible=False。
"""
import json
import os
import threading
import time

import pandas as pd
import requests

MARGIN_ROOT = os.path.join(os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data'))), 'margin')
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'
URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
PAGE_SIZE = 500
FETCH_LOCK = threading.Lock()

COLS = ['date', 'rzye', 'rzmre', 'rzche', 'rzjme', 'rqye', 'spj']


def _meta_path():
    return os.path.join(MARGIN_ROOT, 'meta.json')


def _load_meta():
    try:
        with open(_meta_path(), encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return {'fetched_at': None, 'codes': {}}


def _save_meta(meta):
    os.makedirs(MARGIN_ROOT, exist_ok=True)
    with open(_meta_path(), 'w', encoding='utf-8') as fp:
        json.dump(meta, fp, ensure_ascii=False, indent=1)


def _cache_path(code):
    return os.path.join(MARGIN_ROOT, '%s.csv' % code)


def _load_cache(code):
    path = _cache_path(code)
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_csv(path, dtype={'date': str})
        return df if len(df) else None
    except Exception:
        return None


def _fetch_remote(code):
    """抓全量历史（DATE 降序分页），返回 (rows, name)；rows 按日期升序。"""
    rows, name, page = [], '', 1
    while True:
        params = {
            'reportName': 'RPTA_WEB_RZRQ_GGMX', 'columns': 'ALL',
            'filter': '(SCODE="%s")' % code,
            'pageNumber': str(page), 'pageSize': str(PAGE_SIZE),
            'sortColumns': 'DATE', 'sortTypes': '-1',
            'source': 'WEB', 'client': 'WEB',
        }
        r = requests.get(URL, params=params, headers={'User-Agent': UA}, timeout=30)
        r.raise_for_status()
        d = r.json()
        if not d.get('success'):
            raise RuntimeError('东财两融接口返回失败: %s' % d.get('message'))
        res = d.get('result') or {}
        batch = res.get('data') or []
        if not batch:
            break
        for x in batch:
            name = name or str(x.get('SECNAME') or '')
            rows.append({
                'date': str(x.get('DATE'))[:10],
                'rzye': float(x.get('RZYE') or 0),
                'rzmre': float(x.get('RZMRE') or 0),
                'rzche': float(x.get('RZCHE') or 0),
                'rzjme': float(x.get('RZJME') or 0),
                'rqye': float(x.get('RQYE') or 0),
                'spj': float(x.get('SPJ') or 0),
            })
        pages = int(res.get('pages') or 1)
        if page >= pages:
            break
        page += 1
        time.sleep(0.2)
    rows.sort(key=lambda x: x['date'])
    return rows, name


def _ensure(code, to):
    """返回 (df, meta_rec, warning)；缓存不够新时抓取。网络失败且有缓存则降级用缓存并带 warning。"""
    meta = _load_meta()
    rec = meta.get('codes', {}).get(code)
    df = _load_cache(code)
    if rec and rec.get('eligible') is False:
        return None, rec, None
    if df is not None and rec and str(rec.get('last', '')) >= to:
        return df, rec, None
    warning = None
    with FETCH_LOCK:
        meta = _load_meta()
        rec = meta.get('codes', {}).get(code)
        df = _load_cache(code)
        if rec and rec.get('eligible') is False:
            return None, rec, None
        if df is not None and rec and str(rec.get('last', '')) >= to:
            return df, rec, None
        try:
            rows, name = _fetch_remote(code)
        except Exception as e:
            if df is not None and rec:
                return df, rec, '两融数据更新失败（%s），使用缓存截至 %s' % (e, rec.get('last'))
            raise RuntimeError('两融数据抓取失败：%s' % e)
        if not rows:
            rec = {'name': '', 'eligible': False, 'first': None, 'last': None, 'rows': 0,
                   'fetched_at': time.strftime('%Y-%m-%d %H:%M:%S')}
            meta.setdefault('codes', {})[code] = rec
            meta['fetched_at'] = rec['fetched_at']
            _save_meta(meta)
            return None, rec, None
        df = pd.DataFrame(rows, columns=COLS)
        os.makedirs(MARGIN_ROOT, exist_ok=True)
        df.to_csv(_cache_path(code), index=False, encoding='utf-8-sig')
        rec = {'name': name, 'eligible': True, 'first': rows[0]['date'], 'last': rows[-1]['date'],
               'rows': len(rows), 'fetched_at': time.strftime('%Y-%m-%d %H:%M:%S')}
        meta.setdefault('codes', {})[code] = rec
        meta['fetched_at'] = rec['fetched_at']
        _save_meta(meta)
    return df, rec, warning


def interval(code, from_s, to_s):
    code = str(code or '').strip().zfill(6)
    if not (len(code) == 6 and code.isdigit()):
        raise ValueError('code 必须是 6 位数字')
    frm, to = str(from_s or '')[:10], str(to_s or '')[:10]
    for d in (frm, to):
        if len(d) != 10 or d[4] != '-' or d[7] != '-':
            raise ValueError('from/to 必须是 YYYY-MM-DD 日期')
    if frm > to:
        raise ValueError('from 不能晚于 to')

    df, rec, warning = _ensure(code, to)
    base = {'ok': True, 'code': code, 'name': rec.get('name') or '', 'from': frm, 'to': to,
            'source': '东财 RPTA_WEB_RZRQ_GGMX（官方日频）', 'fetched_at': rec.get('fetched_at')}
    if df is None:
        base.update(eligible=False, days=0, netbuy=None, netbuy_yi=None,
                    note='非融资融券标的（东财无该股两融明细）', warning=warning)
        return base
    sub = df[(df['date'] >= frm) & (df['date'] <= to)]
    days = int(len(sub))
    netbuy = float(sub['rzjme'].sum()) if days else 0.0
    rzye_start = float(sub['rzye'].iloc[0]) if days else None
    rzye_end = float(sub['rzye'].iloc[-1]) if days else None
    base.update({
        'eligible': True, 'days': days,
        'netbuy': round(netbuy, 2), 'netbuy_yi': round(netbuy / 1e8, 4),
        'rzye_start': rzye_start, 'rzye_end': rzye_end,
        'balance_change': round(rzye_end - rzye_start, 2) if days else None,
        'data_first': rec.get('first'), 'data_last': rec.get('last'),
        'note': '融资净买入额=Σ区间内每日官方净买额（买入-偿还）；余额变动含利息费用，与净买入额口径不同。',
        'warning': warning,
    })
    return base


def meta():
    m = _load_meta()
    codes = m.get('codes', {})
    return {'ok': True, 'root': MARGIN_ROOT, 'cached': len(codes),
            'eligible': sum(1 for r in codes.values() if r.get('eligible')),
            'fetched_at': m.get('fetched_at'),
            'note': '个股两融明细按需抓取并缓存于 data/margin/；数据源东财 RPTA_WEB_RZRQ_GGMX。'}
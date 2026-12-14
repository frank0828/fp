# -*- coding: utf-8 -*-
"""星空图：展示个股在所属分类板块中的多维指标位置。

板块成分取自 jrsds_xuangu/block_members.json；个股指标取本地不复权日线
最后一根与 daily_indicators 最后一行。一次算出板块全部成分股指标，
前端切换 X/Y/气泡大小轴即时重绘，换轴不重算。

形态：后台线程 + 模块级 state + 进度轮询；按板块名做内存缓存。
结果落盘 数据目录/starsky_results/latest.json，重启后可恢复上一板块。
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import pandas as pd

from .scan import Busy, _enumerate_daily, _new_state, _finish, _start, progress, fresh_info, market_latest_date

DATA_BASE = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))
DATA_ROOT = os.path.join(DATA_BASE, 'stock_data')
MEMBERS_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'jrsds_xuangu', 'block_members.json'))
RESULT_ROOT = os.path.join(DATA_BASE, 'starsky_results')

STATE = _new_state()

# 可选轴：id / 名称 / 单位。price~amount 来自日线，float_mcap~pb 来自 daily_indicators。
AXES = [
    {'id': 'price', 'name': '现价', 'unit': '元'},
    {'id': 'pct', 'name': '当日涨幅', 'unit': '%'},
    {'id': 'amp', 'name': '振幅', 'unit': '%'},
    {'id': 'float_mcap', 'name': '流通市值', 'unit': '亿'},
    {'id': 'turnover', 'name': '换手率', 'unit': '%'},
    {'id': 'vol_ratio', 'name': '量比', 'unit': ''},
    {'id': 'chg5', 'name': '5日涨幅', 'unit': '%'},
    {'id': 'chg20', 'name': '20日涨幅', 'unit': '%'},
    {'id': 'amount', 'name': '成交额', 'unit': '亿'},
    {'id': 'pe_ttm', 'name': 'PE(TTM)', 'unit': ''},
    {'id': 'pb', 'name': 'PB', 'unit': ''},
]
DEFAULTS = {'x': 'pct', 'y': 'amp', 'size': 'float_mcap'}

NOTE = ('星空图：板块内个股二维散点/气泡图。X/Y/气泡大小可任选指标，换轴即时重绘不重算。'
        '指标取本地不复权日线最后一根（现价/涨幅/振幅/5日20日涨幅/成交额/量比）与 '
        'daily_indicators 最后一行（流通市值/换手率/PE/PB）。点击散点跳转K线，'
        'PageUp/PageDown 按当前板块成分顺序循环切换。成分来自 block_members.json。')

_lock = threading.Lock()
_MEMBERS = None
_CACHE = {}
CACHE_MAX = 12


def _members():
    global _MEMBERS
    if _MEMBERS is not None:
        return _MEMBERS
    if not os.path.exists(MEMBERS_PATH):
        raise FileNotFoundError('缺少板块成分文件 block_members.json')
    with open(MEMBERS_PATH, encoding='utf-8') as fp:
        _MEMBERS = json.load(fp)
    return _MEMBERS


def meta():
    bm = _members()
    blocks = [{'name': k, 'count': len(v)} for k, v in bm['blocks'].items()]
    blocks.sort(key=lambda b: b['name'])
    return {'ok': True, 'blocks': blocks, 'axes': AXES, 'defaults': DEFAULTS, 'note': NOTE}


def _ind_path(code, name):
    return os.path.join(DATA_ROOT, '%s_%s' % (code, name), '日线', '%s_daily_indicators.csv' % code)


def _compute_one(code, name, csv_path):
    try:
        df = pd.read_csv(csv_path, usecols=['timestamps', 'close', 'high', 'low',
                                            'pre_close', 'pct_chg', 'volume', 'amount', 'vol_ratio_5'])
        df = df.dropna(subset=['close'])
        df = df[df['close'] > 0]
        if len(df) < 2:
            return None
        c = df['close'].values.astype(float)
        last = df.iloc[-1]
        price = round(float(c[-1]), 2)
        pct = round(float(last['pct_chg']), 2) if pd.notna(last['pct_chg']) else round((c[-1] / c[-2] - 1) * 100, 2)
        pre = float(last['pre_close']) if pd.notna(last['pre_close']) and last['pre_close'] > 0 else c[-2]
        amp = round((float(last['high']) - float(last['low'])) / pre * 100, 2) if pre > 0 else None
        chg5 = round((c[-1] / c[-6] - 1) * 100, 2) if len(c) >= 6 else None
        chg20 = round((c[-1] / c[-21] - 1) * 100, 2) if len(c) >= 21 else None
        amount = round(float(last['amount']) / 1e8, 3) if pd.notna(last['amount']) else None
        vol_ratio = round(float(last['vol_ratio_5']), 2) if pd.notna(last['vol_ratio_5']) else None

        row = {'code': code, 'name': name, 'date': str(last['timestamps'])[:10],
               'price': price, 'pct': pct, 'amp': amp, 'chg5': chg5, 'chg20': chg20,
               'amount': amount, 'vol_ratio': vol_ratio,
               'float_mcap': None, 'turnover': None, 'pe_ttm': None, 'pb': None}

        ipath = _ind_path(code, name)
        if os.path.exists(ipath):
            try:
                ind = pd.read_csv(ipath, usecols=['circ_mv', 'turnover_rate', 'pe_ttm', 'pb'])
                ind = ind.dropna(how='all')
                if len(ind):
                    r = ind.iloc[-1]
                    if pd.notna(r['circ_mv']):
                        row['float_mcap'] = round(float(r['circ_mv']) / 1e4, 2)
                    if pd.notna(r['turnover_rate']):
                        row['turnover'] = round(float(r['turnover_rate']), 2)
                    if pd.notna(r['pe_ttm']):
                        row['pe_ttm'] = round(float(r['pe_ttm']), 2)
                    if pd.notna(r['pb']):
                        row['pb'] = round(float(r['pb']), 2)
            except Exception:
                pass
        return row
    except Exception:
        return None


def _disk():
    path = os.path.join(RESULT_ROOT, 'latest.json')
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return None


def _run(block):
    """重算一个板块（同步）：结果写进 STATE 与磁盘，进度只动 STATE 的 total/done。"""
    latest = market_latest_date()
    with _lock:
        cached = _CACHE.get(block)
    # 缓存必须跟“数据日期”挂钩：日线一更新，旧缓存就得作废重算，
    # 否则长跑的 pyapi 进程会一直把上次的结果当成新的发出去。
    if cached is not None and cached.get('data_date') == latest:
        STATE['total'] = cached['count']
        STATE['done'] = cached['count']
        STATE['results'] = cached
        return cached
    local = {s[0]: s for s in _enumerate_daily()}
    members = _members()['blocks'][block]
    picked = [local[c] for c in members if c in local]
    missing = [c for c in members if c not in local]
    STATE['total'] = len(picked)
    rows, done = [], 0
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(picked)))) as ex:
        futs = [ex.submit(_compute_one, it[0], it[1], it[2]) for it in picked]
        for fut in as_completed(futs):
            done += 1
            STATE['done'] = done
            try:
                row = fut.result()
                if row:
                    rows.append(row)
            except Exception:
                pass
    rows.sort(key=lambda r: r['code'])
    now = datetime.now()
    data_date = max((r['date'] for r in rows), default='')
    payload_out = {
        'block': block,
        'member_count': len(members),
        'count': len(rows),
        'data_date': data_date,
        'scan_date': now.strftime('%Y-%m-%d'),
        'scan_time': now.strftime('%H:%M:%S'),
        'elapsed_seconds': round(time.time() - STATE['start_time'], 1) if STATE['start_time'] else 0,
        'missing_codes': missing,
        'axes': AXES,
        'defaults': DEFAULTS,
        'items': rows,
    }
    STATE['results'] = payload_out
    with _lock:
        _CACHE[block] = payload_out
        while len(_CACHE) > CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
    _save(payload_out)
    return payload_out


def start(payload):
    if STATE['running']:
        raise Busy('星空图正在计算中，请等待完成')
    block = str(payload.get('block') or '').strip()
    bm = _members()
    if block not in bm['blocks']:
        raise ValueError('未知板块: %s' % block)
    members = bm['blocks'][block]

    def work():
        _start(STATE)
        try:
            _run(block)
        except Exception as e:
            STATE['error'] = str(e)
        finally:
            _finish(STATE)

    threading.Thread(target=work, daemon=True).start()
    return {'ok': True, 'msg': '星空图已启动（%s，%d 只成分）' % (block, len(members)),
            'block': block, 'member_count': len(members)}


def _last_block():
    return str((_disk() or {}).get('block') or '').strip()


def refresh():
    """按上次用的板块重算一次（前端发现结果落后时的自动追平）。"""
    if STATE['running']:
        raise Busy('星空图正在计算中，请等待完成')
    block = _last_block()
    if not block:
        return {'ok': False, 'msg': '还没有历史结果，无法自动追平'}
    start({'block': block})
    return {'ok': True, 'msg': '已按上次板块「%s」重算' % block, 'block': block}


def refresh_sync(timeout=600):
    """同步重算上次板块：日更末尾调用，等算完再返回（失败不影响主流程）。"""
    block = _last_block()
    if not block:
        return {'ok': False, 'msg': '还没有历史结果'}
    if STATE['running']:
        return {'ok': False, 'msg': '正在计算中，跳过'}
    start({'block': block})
    deadline = time.time() + timeout
    while STATE['running'] and time.time() < deadline:
        time.sleep(0.3)
    data = STATE['results'] or {}
    return {'ok': not STATE['error'], 'block': block, 'count': data.get('count'),
            'data_date': data.get('data_date'), 'elapsed_seconds': data.get('elapsed_seconds'),
            'error': STATE['error']}


def _save(data):
    try:
        os.makedirs(RESULT_ROOT, exist_ok=True)
        with open(os.path.join(RESULT_ROOT, 'latest.json'), 'w', encoding='utf-8') as fp:
            fp.write(json.dumps(data, ensure_ascii=False))
    except Exception:
        pass


def results():
    data = STATE['results']
    info = fresh_info((data or {}).get('data_date'))
    if data and info['stale']:
        # 日线已更新：内存里的旧结果作废，改读磁盘（磁盘也旧就如实标 stale 让前端重算）
        data = None
    if not data:
        data = _disk()
        info = fresh_info((data or {}).get('data_date'))
    if not data:
        raise FileNotFoundError('暂无结果，请先选择板块')
    return {'ok': True, **data, **info}
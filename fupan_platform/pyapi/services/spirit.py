# -*- coding: utf-8 -*-
"""短线精灵：基于全市场1分钟历史K线的异动检测与回放。

本地无实时行情，使用 data/1min 全市场1分钟历史K线做异动检测，
前端按分钟时钟回放，页面明确标注「历史回放 · 非实时」。

异动类型（分钟口径）：
- surge  急涨：1分钟涨幅 ≥ 阈值（默认 +1.0%）
- plunge 急跌：1分钟涨幅 ≤ 阈值（默认 -1.0%）
- volspike 放量：成交量 ≥ 前5分钟均量×倍数（默认5×）且成交额 ≥ 下限（默认500万）
- newhigh 盘中新高：最高价严格超过当日此前所有分钟最高价
- newlow  盘中新低：最低价严格低于当日此前所有分钟最低价
首分钟无前收/前量，不参与急涨急跌/放量/新高新低判定。

性能：首次扫描某日把全市场该日分钟切片缓存为 data/spirit_cache/{date}.parquet
（派生数据，统一存 data/），改阈值重扫直接读缓存，秒级。
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import pandas as pd

from .scan import Busy, _enumerate_daily, _new_state, _finish, _start, normalize_codes, progress

DATA_BASE = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))
MIN_ROOT = os.path.join(DATA_BASE, '1min')
CACHE_ROOT = os.path.join(DATA_BASE, 'spirit_cache')
STATE = _new_state()
EVENT_CAP = 20000

TYPES = [
    {'id': 'surge', 'name': '急涨', 'desc': '1分钟涨幅 ≥ 阈值'},
    {'id': 'plunge', 'name': '急跌', 'desc': '1分钟涨幅 ≤ 阈值'},
    {'id': 'volspike', 'name': '放量', 'desc': '量 ≥ 前5分钟均量×倍数 且 额 ≥ 下限'},
    {'id': 'newhigh', 'name': '盘中新高', 'desc': '最高价严格超过当日此前所有分钟高点'},
    {'id': 'newlow', 'name': '盘中新低', 'desc': '最低价严格低于当日此前所有分钟低点'},
]
TYPE_IDS = [t['id'] for t in TYPES]
TYPE_NAMES = {t['id']: t['name'] for t in TYPES}
DEFAULTS = {'surge_pct': 1.0, 'plunge_pct': -1.0, 'vol_mult': 5.0, 'vol_min_amt': 5000000.0}


def _minute_files():
    out = []
    if not os.path.isdir(MIN_ROOT):
        return out
    for f in sorted(os.listdir(MIN_ROOT)):
        if not f.endswith('.csv') or len(f) != 12:
            continue
        code = f[2:8]
        if code.isdigit():
            out.append((code, os.path.join(MIN_ROOT, f)))
    return out


def meta():
    dates = []
    ref = os.path.join(MIN_ROOT, 'sz000001.csv')
    if os.path.exists(ref):
        try:
            d = pd.read_csv(ref, usecols=['日期'], dtype={'日期': str})
            dates = sorted(d['日期'].dropna().unique().tolist())
        except Exception:
            dates = []
    return {
        'ok': True, 'dates': dates, 'types': TYPES, 'defaults': DEFAULTS,
        'universe': len(_minute_files()),
        'source': 'data/1min 全市场1分钟历史K线',
        'note': '历史回放 · 非实时：本地无实时 tick/分钟推送，异动由 1 分钟历史K线检测，前端按分钟时钟回放。'
                '日期轴取自参考股 sz000001（平安银行）的交易日。',
    }


def _cache_path(date):
    return os.path.join(CACHE_ROOT, '%s.parquet' % date.replace('-', ''))


def _build_cache(date, files, prog_cb):
    """全市场读该日分钟切片 → parquet。prog_cb(done, total)。"""
    def one(code, path):
        try:
            df = pd.read_csv(path, usecols=['日期', '时间', '开盘', '最高', '最低', '收盘', '成交量', '成交额'],
                             dtype={'日期': str, '时间': str})
            df = df[df['日期'] == date]
            if not len(df):
                return None
            df = df.rename(columns={'时间': 'time', '开盘': 'open', '最高': 'high', '最低': 'low',
                                    '收盘': 'close', '成交量': 'volume', '成交额': 'amount'})
            df['code'] = code
            return df[['code', 'time', 'open', 'high', 'low', 'close', 'volume', 'amount']]
        except Exception:
            return None

    parts, done = [], 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(one, c, p) for c, p in files]
        for fut in as_completed(futs):
            done += 1
            if prog_cb:
                prog_cb(done, len(files))
            r = fut.result()
            if r is not None:
                parts.append(r)
    if not parts:
        raise FileNotFoundError('该日全市场无分钟数据：%s' % date)
    frame = pd.concat(parts, ignore_index=True)
    frame = frame.sort_values(['code', 'time']).reset_index(drop=True)
    os.makedirs(CACHE_ROOT, exist_ok=True)
    frame.to_parquet(_cache_path(date), index=False)
    return frame


def _load_date_frame(date, files, prog_cb):
    path = _cache_path(date)
    if os.path.exists(path):
        try:
            return pd.read_parquet(path), True
        except Exception:
            pass
    return _build_cache(date, files, prog_cb), False


def _detect(frame, names, types, th):
    events = []
    for code, g in frame.groupby('code', sort=False):
        c = g['close'].values.astype(float)
        h = g['high'].values.astype(float)
        l = g['low'].values.astype(float)
        v = g['volume'].values.astype(float)
        a = g['amount'].values.astype(float)
        t = g['time'].values
        n = len(g)
        if n < 2:
            continue
        prev_c = c[:-1]
        pct1 = (c[1:] / prev_c - 1) * 100
        prev5 = pd.Series(v).shift(1).rolling(5).mean().values
        cum_h = pd.Series(h).shift(1).cummax().values
        cum_l = pd.Series(l).shift(1).cummin().values
        name = names.get(code, '')
        for i in range(1, n):
            hits = []
            if 'surge' in types and pct1[i - 1] >= th['surge_pct']:
                hits.append(('surge', '1分钟涨 %+.2f%%' % pct1[i - 1], None))
            if 'plunge' in types and pct1[i - 1] <= th['plunge_pct']:
                hits.append(('plunge', '1分钟跌 %+.2f%%' % pct1[i - 1], None))
            if 'volspike' in types and prev5[i] and prev5[i] > 0 and v[i] >= th['vol_mult'] * prev5[i] and a[i] >= th['vol_min_amt']:
                hits.append(('volspike', '量 %.1f× 前5分钟均量' % (v[i] / prev5[i]), round(v[i] / prev5[i], 1)))
            if 'newhigh' in types and h[i] > cum_h[i]:
                hits.append(('newhigh', '盘中新高 %.2f' % h[i], None))
            if 'newlow' in types and l[i] < cum_l[i]:
                hits.append(('newlow', '盘中新低 %.2f' % l[i], None))
            for hit in hits:
                events.append({
                    'time': str(t[i]), 'code': code, 'name': name, 'type': hit[0],
                    'type_name': TYPE_NAMES[hit[0]], 'price': round(float(c[i]), 3),
                    'pct1': round(float(pct1[i - 1]), 2), 'vol_ratio': hit[2],
                    'amount': round(float(a[i]), 2), 'detail': hit[1],
                })
    events.sort(key=lambda e: (e['time'], e['code']))
    return events


def start(payload):
    if STATE['running']:
        raise Busy('短线精灵扫描正在进行中，请等待完成')
    date = str(payload.get('date') or '')[:10]
    if len(date) != 10 or date[4] != '-' or date[7] != '-':
        raise ValueError('date 必须是 YYYY-MM-DD 日期')
    types = payload.get('types') or TYPE_IDS
    if not isinstance(types, list) or not types or any(t not in TYPE_IDS for t in types):
        raise ValueError('types 必须是 %s 的非空子集' % '/'.join(TYPE_IDS))
    th = dict(DEFAULTS)
    for k, lo, hi in (('surge_pct', 0.1, 10), ('plunge_pct', -10, -0.1), ('vol_mult', 2, 50), ('vol_min_amt', 0, 1e10)):
        if payload.get(k) is not None:
            try:
                val = float(payload[k])
            except (TypeError, ValueError):
                raise ValueError('%s 必须是数字' % k)
            if not lo <= val <= hi:
                raise ValueError('%s 必须在 %s ~ %s 之间' % (k, lo, hi))
            th[k] = val
    code_list = normalize_codes(payload.get('codes'))

    def work():
        _start(STATE)
        try:
            all_files = _minute_files()
            if not all_files:
                raise FileNotFoundError('无分钟数据文件')
            files = all_files
            if code_list:
                wanted = set(code_list)
                files = [(c, p) for c, p in all_files if c in wanted]
            names = {c: n for c, n, _ in _enumerate_daily()}

            def cb(done, total):
                STATE['done'] = done
                STATE['total'] = total

            # 缓存始终按全市场构建，自定义代码只是过滤帧，避免污染缓存
            frame, cached = _load_date_frame(date, all_files, cb)
            if code_list:
                frame = frame[frame['code'].isin(set(code_list))]
            STATE['total'] = len(all_files)
            STATE['done'] = len(all_files)
            events = _detect(frame, names, set(types), th)
            truncated = len(events) > EVENT_CAP
            events = events[-EVENT_CAP:]   # 滚动流语义：保留最近的异动
            counts = {t: 0 for t in TYPE_IDS}
            for e in events:
                counts[e['type']] += 1
            STATE['results'] = {
                'date': date, 'types': list(types), 'thresholds': th,
                'total_stocks': len(files), 'with_data': int(frame['code'].nunique()),
                'cached': cached, 'event_count': len(events), 'truncated': truncated,
                'window_start': events[0]['time'] if truncated and events else None,
                'counts': counts, 'events': events,
                'scan_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'elapsed_seconds': round(time.time() - STATE['start_time'], 1),
                'note': '历史回放 · 非实时。异动口径：1分钟K线；首分钟不参与判定；超2万条保留最近2万条。数据 data/1min。',
            }
        except Exception as e:
            STATE['error'] = str(e)
        finally:
            _finish(STATE)

    threading.Thread(target=work, daemon=True).start()
    scope = ('指定 %d 只' % len(code_list)) if code_list else '全市场 %d 只' % len(_minute_files())
    return {'ok': True, 'msg': '短线精灵扫描已启动（%s，%s）' % (scope, date)}


def run_progress():
    return progress(STATE)


def results():
    data = STATE['results']
    if not data:
        raise FileNotFoundError('暂无扫描结果，请先执行扫描')
    return {'ok': True, **data}
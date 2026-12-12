# -*- coding: utf-8 -*-
"""阴阳谱核心：基于本地不复权日线的全市场多空家数统计。

以每只个股自身交易日序列计算 N 日（默认百日）滚动最高/最低收盘价；
当日收盘价创 N 日新高或新低时分别计数，按日期汇总全 A 股家数。
阳谱为创新高家数占比，阴谱为创新低家数占比；金银手指由两类家数交叉生成。

形态：后台线程 + 模块级 state + 进度轮询；按窗口做内存缓存。
结果落盘 数据目录/yinyangpu_results/latest.json，重启后可恢复上一次。
"""
import json
import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import pandas as pd

from .scan import Busy, _enumerate_daily, _new_state, _finish, _start, progress

DATA_BASE = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))
DATA_ROOT = os.path.join(DATA_BASE, 'stock_data')
RESULT_ROOT = os.path.join(DATA_BASE, 'yinyangpu_results')

STATE = _new_state()

WINDOWS = [20, 60, 100, 120, 250]
DEFAULT_WINDOW = 100
UNIVERSE = '全A股'
ADJUST = '不复权'

NOTE = ('阴阳谱基于本地不复权日线统计：以每只个股自身交易日序列计算 N 日（默认百日）'
        '滚动最高/最低收盘价，当日收盘价==N日最高收盘记为「创新高」、==N日最低收盘记为「创新低」，'
        '按日期汇总全A股家数。yap=QSCXH/(QSCXH+QSCXL)*100（阳谱/多方占比），'
        'yip=QSCXL/(QSCXH+QSCXL)*100（阴谱/空方占比）；'
        '银手指=创新低家数上穿创新高家数（偏空），金手指=创新低家数下穿创新高家数（偏多）；'
        '区间为 BARSLAST 状态着色。')

_lock = threading.Lock()
_CACHE = {}
CACHE_MAX = 6


def meta():
    return {'ok': True, 'windows': WINDOWS, 'default_window': DEFAULT_WINDOW,
            'universe': UNIVERSE, 'adjust': ADJUST, 'approx': True, 'note': NOTE,
            'latest_date': latest_data_date_cached()}


def _compute_one(code, name, csv_path, window):
    """单只个股：返回 (创新高日期列表, 创新低日期列表, 全部交易日列表)。

    在个股自身日期序列上滚动，避免停牌造成的跨日 distortion；
    窗口不足 window 根时整只跳过（min_periods=window）。
    """
    try:
        df = pd.read_csv(csv_path, usecols=['timestamps', 'close'], encoding='utf-8-sig')
        df = df.dropna(subset=['close'])
        df = df[df['close'] > 0]
        if len(df) < window:
            return None
        close = df['close'].astype(float)
        c = close.values
        rmax = close.rolling(window, min_periods=window).max().values
        rmin = close.rolling(window, min_periods=window).min().values
        ts = df['timestamps'].astype(str).str.slice(0, 10).values
        nh = (c == rmax)            # NaN==x 为 False，自动排除窗口不足的前 window-1 根
        nl = (c == rmin)
        return (ts[nh].tolist(), ts[nl].tolist(), ts.tolist())
    except Exception:
        return None


def _build_series(dates, nh_counter, nl_counter):
    """由每日新高/新低家数构造阴阳谱 + 金银手指 + BARSLAST 区间。"""
    n = len(dates)
    qscxh = [int(nh_counter.get(d, 0)) for d in dates]
    qscxl = [int(nl_counter.get(d, 0)) for d in dates]

    yap, yip = [], []
    for h, l in zip(qscxh, qscxl):
        s = h + l
        if s > 0:
            yap.append(round(h / s * 100, 2))
            yip.append(round(l / s * 100, 2))
        else:
            yap.append(None)
            yip.append(None)

    # 银手指/金手指：QSCXL 对 QSCXH 的上穿/下穿（首根 REF 无定义 → 不成立）
    ysz = [0] * n
    jsz = [0] * n
    for i in range(1, n):
        h0, l0 = qscxh[i - 1], qscxl[i - 1]
        h1, l1 = qscxh[i], qscxl[i]
        if l1 > h1 and l0 < h0:
            ysz[i] = 1
        if l1 < h1 and l0 > h0:
            jsz[i] = 1

    # BARSLAST 区间：从未成立记为 +inf（大于任何真实周期数），保证首信号前无区间
    inf = float('inf')
    last_ysz, last_jsz = -1, -1
    yszqj = [0] * n
    jszqj = [0] * n
    for i in range(n):
        if ysz[i]:
            last_ysz = i
        if jsz[i]:
            last_jsz = i
        b_ysz = (i - last_ysz) if last_ysz >= 0 else inf
        b_jsz = (i - last_jsz) if last_jsz >= 0 else inf
        if b_ysz < b_jsz and b_ysz > 0 and b_jsz >= 0:
            yszqj[i] = 1
        if b_ysz > b_jsz and b_jsz > 0 and b_ysz >= 0:
            jszqj[i] = 1

    out = []
    for i, d in enumerate(dates):
        out.append({'date': d, 'qscxh': qscxh[i], 'qscxl': qscxl[i],
                    'yap': yap[i], 'yip': yip[i],
                    'ysz': ysz[i], 'jsz': jsz[i], 'yszqj': yszqj[i], 'jszqj': jszqj[i]})
    return out


def _tail_date(csv_path):
    """读日线文件末行首列日期（seek 尾部，不解析全表）；格式不符返回 None。"""
    try:
        with open(csv_path, 'rb') as fp:
            fp.seek(0, os.SEEK_END)
            size = fp.tell()
            fp.seek(max(0, size - 512))
            chunk = fp.read().decode('utf-8', errors='ignore')
        lines = [ln for ln in chunk.splitlines() if ln.strip()]
        if not lines:
            return None
        d = lines[-1].split(',', 1)[0][:10]
        if len(d) == 10 and d[4] == '-' and d[7] == '-':
            return d
        return None
    except Exception:
        return None


def latest_data_date():
    """全市场日线文件的最新交易日期（新鲜度判据）。"""
    items = _enumerate_daily()
    if not items:
        return None
    best = None
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(items)))) as ex:
        for d in ex.map(lambda it: _tail_date(it[2]), items):
            if d and (best is None or d > best):
                best = d
    return best


# 接口层用的带 TTL 的新鲜度判据：/meta、/results 会被反复请求，
# 每次都全量扫 5000+ 文件尾部没有必要，60 秒内的值足够判断结果是否落后。
_LATEST_TTL = 60.0
_latest_memo = {'ts': 0.0, 'value': None}


def latest_data_date_cached(ttl=_LATEST_TTL):
    now = time.time()
    if _latest_memo['value'] is not None and now - _latest_memo['ts'] < ttl:
        return _latest_memo['value']
    value = latest_data_date()
    _latest_memo['value'] = value
    _latest_memo['ts'] = now
    return value


def _load_disk():
    path = os.path.join(RESULT_ROOT, 'latest.json')
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return None


def disk_window():
    """磁盘结果当前窗口（日更挂钩沿用用户最近一次选择），无结果时回默认。"""
    d = _load_disk()
    if not d:
        return DEFAULT_WINDOW
    try:
        return int(d.get('window') or DEFAULT_WINDOW)
    except (TypeError, ValueError):
        return DEFAULT_WINDOW


def _fresh_cached(window):
    """内存→磁盘两级缓存，仅当 data_date 与底层日线最新日期一致才算命中。

    数据未更新时重选窗口/重复触发仍秒回；日线一旦更新，旧缓存自动失效重算。
    """
    latest = latest_data_date()
    if not latest:
        return None
    with _lock:
        cached = _CACHE.get(window)
    if cached is not None and cached.get('data_date') == latest:
        return cached
    disk = _load_disk()
    if disk is not None and disk.get('window') == window and disk.get('data_date') == latest:
        with _lock:
            _CACHE[window] = disk
            while len(_CACHE) > CACHE_MAX:
                _CACHE.pop(next(iter(_CACHE)))
        return disk
    return None


def _compute(window, state=None):
    """全量重算：并行读全市场日线 → 按日聚合新高/新低家数 → 构造阴阳谱序列。

    state 非 None 时同步进度（后台线程用）；返回结果 payload。
    """
    t0 = time.time()
    items = _enumerate_daily()
    if state is not None:
        state['total'] = len(items)
    nh_counter, nl_counter = Counter(), Counter()
    all_dates = set()
    done = 0
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(items)))) as ex:
        futs = [ex.submit(_compute_one, it[0], it[1], it[2], window) for it in items]
        for fut in as_completed(futs):
            done += 1
            if state is not None:
                state['done'] = done
            try:
                res = fut.result()
                if res:
                    nhd, nld, ad = res
                    nh_counter.update(nhd)
                    nl_counter.update(nld)
                    all_dates.update(ad)
            except Exception:
                pass
    dates = sorted(all_dates)
    series = _build_series(dates, nh_counter, nl_counter)
    now = datetime.now()
    return {
        'window': window,
        'universe': UNIVERSE,
        'adjust': ADJUST,
        'approx': True,
        'stock_count': len(items),
        'date_count': len(dates),
        'data_date': dates[-1] if dates else '',
        'scan_date': now.strftime('%Y-%m-%d'),
        'scan_time': now.strftime('%H:%M:%S'),
        'elapsed_seconds': round(time.time() - t0, 1),
        'note': NOTE,
        'series': series,
    }


def _run(window, state):
    """新鲜缓存命中则秒回，否则全量重算；更新 state/内存缓存/磁盘。"""
    cached = _fresh_cached(window)
    if cached is not None:
        state['total'] = cached['stock_count']
        state['done'] = cached['stock_count']
        state['results'] = cached
        _save(cached)
        return cached
    payload_out = _compute(window, state)
    state['results'] = payload_out
    # 刚算完的结果就是当前最新，顺手刷新 TTL 缓存，避免紧接着的 /results 又扫一遍文件
    _latest_memo['value'] = payload_out.get('data_date') or None
    _latest_memo['ts'] = time.time()
    with _lock:
        _CACHE[window] = payload_out
        while len(_CACHE) > CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
    _save(payload_out)
    return payload_out


def start(payload):
    if STATE['running']:
        raise Busy('阴阳谱正在计算中，请等待完成')
    try:
        window = int(payload.get('window') or DEFAULT_WINDOW)
    except (TypeError, ValueError):
        raise ValueError('窗口必须是整数')
    if window < 2 or window > 1000:
        raise ValueError('窗口需在 2~1000 之间')

    def work():
        _start(STATE)
        try:
            _run(window, STATE)
        except Exception as e:
            STATE['error'] = str(e)
        finally:
            _finish(STATE)

    threading.Thread(target=work, daemon=True).start()
    return {'ok': True, 'msg': '阴阳谱已启动（窗口%d日，全A股，不复权，近似口径）' % window,
            'window': window}


def compute_sync(window=None):
    """同步重算入口（供日更管道等外部进程调用）。

    新鲜缓存直接命中（含磁盘），否则全量重算并落盘；返回结果 payload。
    """
    try:
        window = int(window or DEFAULT_WINDOW)
    except (TypeError, ValueError):
        raise ValueError('窗口必须是整数')
    if window < 2 or window > 1000:
        raise ValueError('窗口需在 2~1000 之间')
    if STATE['running']:
        raise Busy('阴阳谱正在计算中，请等待完成')
    _start(STATE)
    try:
        return _run(window, STATE)
    finally:
        _finish(STATE)


def _save(data):
    try:
        os.makedirs(RESULT_ROOT, exist_ok=True)
        with open(os.path.join(RESULT_ROOT, 'latest.json'), 'w', encoding='utf-8') as fp:
            fp.write(json.dumps(data, ensure_ascii=False))
    except Exception:
        pass


def results():
    data = STATE['results']
    if not data:
        data = _load_disk()
    if not data:
        raise FileNotFoundError('暂无结果，请先计算阴阳谱')
    # 结果可能是很久以前算的（磁盘快照不随日线更新自动刷新）：
    # 一并返回底层日线最新日期与落后标记，前端据此自动重算，避免长期显示旧交易日。
    latest = latest_data_date_cached()
    data_date = str(data.get('data_date') or '')
    return {'ok': True, **data, 'latest_date': latest,
            'stale': bool(latest and data_date and data_date < latest)}
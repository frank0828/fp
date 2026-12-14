# -*- coding: utf-8 -*-
"""选股模块共用的扫描状态、进度与股票日线枚举工具。"""
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

from .. import EXTERNAL_DATA_ROOT

DATA_ROOT = os.path.join(EXTERNAL_DATA_ROOT, 'stock_data')


class Busy(RuntimeError):
    """同一个扫描域已有任务在跑。"""


def _new_state():
    return {'running': False, 'done': 0, 'total': 0,
            'results': None, 'error': None, 'start_time': None, 'elapsed': None}


def _start(state):
    state.update(running=True, done=0, total=0, error=None,
                 start_time=time.time(), elapsed=None, results=None)


def _finish(state):
    if state['start_time']:
        state['elapsed'] = round(time.time() - state['start_time'], 1)
    state['running'] = False


def progress(state):
    total, done = state['total'], state['done']
    if state['running']:
        elapsed = round(time.time() - state['start_time'], 1) if state['start_time'] else 0
    else:
        elapsed = state['elapsed'] if state['elapsed'] is not None else 0
    return {
        'ok': True,
        'running': state['running'],
        'done': done,
        'total': total,
        'percent': round(done / total * 100, 1) if total > 0 else 0,
        'elapsed_seconds': elapsed,
        'error': state['error'],
    }


def normalize_codes(raw_codes):
    """把 000001 / SH000001 / 000001.SH 之类统一成 6 位代码，去重保序。"""
    out, seen = [], set()
    for c in (raw_codes or []):
        m = re.search(r'\d{6}', str(c).strip())
        if not m:
            continue
        code = m.group(0)
        if code not in seen:
            seen.add(code)
            out.append(code)
    return out


def _enumerate_daily():
    """[(code, name, csv_path)]，只保留有日线文件的目录。"""
    out = []
    if not os.path.isdir(DATA_ROOT):
        return out
    for d in sorted(os.listdir(DATA_ROOT)):
        parts = d.split('_', 1)
        code = parts[0]
        name = parts[1] if len(parts) > 1 else ''
        path = os.path.join(DATA_ROOT, d, '日线', '%s_daily.csv' % code)
        if os.path.exists(path):
            out.append((code, name, path))
    return out


# ---------- 结果新鲜度：各扫描节点（星空图/形态选股/阴阳谱…）都落盘快照，
# 日更只更新日线不会重算它们，所以必须拿结果的 data_date 跟底层日线最新交易日比一下。

_MARKET_LATEST = {'ts': 0.0, 'value': None}
MARKET_LATEST_TTL = 120.0


def _tail_date(path):
    """读日线 CSV 尾部取最后一根 K 线的日期（不解析整个文件）。"""
    try:
        with open(path, 'rb') as fp:
            fp.seek(0, os.SEEK_END)
            size = fp.tell()
            fp.seek(max(0, size - 512))
            chunk = fp.read().decode('utf-8', errors='ignore')
        for line in reversed([ln for ln in chunk.splitlines() if ln.strip()]):
            d = line.split(',', 1)[0][:10]
            if len(d) == 10 and d[4] == '-' and d[7] == '-' and d[:4].isdigit():
                return d
        return None
    except Exception:
        return None


def market_latest_date(ttl=MARKET_LATEST_TTL):
    """全市场日线文件的最新交易日（全市场取最大值，带 TTL 缓存）。

    全量扫 5000+ 文件尾部只读 512 字节，一两秒内完成；接口会被反复请求，
    所以缓存 2 分钟，够判断“结果有没有落后一个交易日”。
    """
    now = time.time()
    if _MARKET_LATEST['value'] and now - _MARKET_LATEST['ts'] < ttl:
        return _MARKET_LATEST['value']
    items = _enumerate_daily()
    best = None
    if items:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for d in ex.map(lambda it: _tail_date(it[2]), items):
                if d and (best is None or d > best):
                    best = d
    _MARKET_LATEST.update(ts=now, value=best)
    return best


def fresh_info(data_date, latest=None):
    """结果新鲜度：data_date 落后于底层日线最新交易日时 stale=True。"""
    latest = latest if latest is not None else market_latest_date()
    d = str(data_date or '')
    return {'latest_date': latest, 'stale': bool(latest and d and d < latest)}

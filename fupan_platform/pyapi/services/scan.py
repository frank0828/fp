# -*- coding: utf-8 -*-
"""选股模块共用的扫描状态、进度与股票日线枚举工具。"""
import os
import re
import time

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

# -*- coding: utf-8 -*-
"""复盘平台 · 四度空间（B6：Market Profile / TPO）。

本地无逐笔 tick，使用 1 分钟K线近似：
  - 时段 A–H = 8 个 30 分钟段（按分钟bar结束时间归属）；
  - 价位档默认 0.01 元，档数超 600 时按整数 tick 聚合；
  - TPO = 触碰该价位档（分钟bar最高/最低覆盖）的不同时段数；
  - 量按分钟收盘价归集到档（推断）；
  - POC = TPO 最大档（并列比量）；价值区 = 自 POC 按上下两档 TPO 之和扩张至 70%；
  - 初始平衡 = A 段高低；范围扩展 = 后续时段突破初始平衡。
"""
import math
import os

import pandas as pd

from .scan import _enumerate_daily, normalize_codes

MIN_ROOT = os.path.join(os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data'))), '1min')
TICK = 0.01
MAX_LEVELS = 600
VA_RATIO = 0.70
PERIODS = [
    ('A', '09:31', '10:00'), ('B', '10:01', '10:30'), ('C', '10:31', '11:00'), ('D', '11:01', '11:30'),
    ('E', '13:01', '13:30'), ('F', '13:31', '14:00'), ('G', '14:01', '14:30'), ('H', '14:31', '15:00'),
]


def _prefix(code):
    if code.startswith('92') or code.startswith('8') or code.startswith('4'):
        return 'bj'
    if code.startswith(('6', '9')):
        return 'sh'
    return 'sz'


def _path(code):
    return os.path.join(MIN_ROOT, '%s%s.csv' % (_prefix(code), code))


def _read(code):
    path = _path(code)
    if not os.path.exists(path):
        raise FileNotFoundError('该股票无本地1分钟数据（data/1min：%s）' % os.path.basename(path))
    df = pd.read_csv(path, dtype={'日期': str, '时间': str})
    df = df.rename(columns={'日期': 'date', '时间': 'time', '开盘': 'open', '最高': 'high',
                            '最低': 'low', '收盘': 'close', '成交量': 'volume', '成交额': 'amount'})
    return df


def dates(code):
    codes = normalize_codes([code])
    if not codes:
        raise ValueError('code 必须是6位股票代码')
    df = _read(codes[0])
    ds = sorted(df['date'].unique().tolist())
    return {'ok': True, 'code': codes[0], 'dates': ds, 'latest': ds[-1] if ds else None}


def _period_of(t):
    for letter, a, b in PERIODS:
        if a <= t <= b:
            return letter
    return None


def compute(code, date):
    codes = normalize_codes([code])
    if not codes:
        raise ValueError('code 必须是6位股票代码')
    code = codes[0]
    date = str(date or '')[:10]
    if len(date) != 10 or date[4] != '-' or date[7] != '-':
        raise ValueError('date 必须是 YYYY-MM-DD 日期')
    df = _read(code)
    day = df[df['date'] == date]
    if day.empty:
        ds = sorted(df['date'].unique().tolist())
        err = FileNotFoundError('%s 无 %s 的1分钟数据（可用 %s ~ %s）' % (code, date, ds[0], ds[-1]))
        err.latest = ds[-1]
        raise err
    day = day.sort_values('time').reset_index(drop=True)
    names = {c: n for c, n, _ in _enumerate_daily()}

    rows = []
    for _, r in day.iterrows():
        letter = _period_of(str(r['time']))
        if letter is None:
            continue
        rows.append((letter, float(r['high']), float(r['low']), float(r['close']),
                     float(r['volume']), float(r['amount'])))
    if not rows:
        raise ValueError('%s %s 分钟bar时间不在交易时段内' % (code, date))

    lo = min(r[2] for r in rows)
    hi = max(r[1] for r in rows)
    n_raw = int(round((hi - lo) / TICK)) + 1
    step = max(1, math.ceil(n_raw / MAX_LEVELS))
    binw = step * TICK
    n = int(math.floor((hi - lo) / binw)) + 1

    tpo = [0] * n
    letters = [set() for _ in range(n)]
    vol = [0.0] * n
    amt = [0.0] * n
    per = {}
    for letter, h, l, c, v, a in rows:
        p = per.setdefault(letter, {'bars': 0, 'high': h, 'low': l, 'volume': 0.0})
        p['bars'] += 1
        p['high'] = max(p['high'], h)
        p['low'] = min(p['low'], l)
        p['volume'] += v
        i0 = int(math.floor((l - lo) / binw))
        i1 = int(math.floor((h - lo) / binw))
        for i in range(i0, i1 + 1):
            if letter not in letters[i]:
                letters[i].add(letter)
                tpo[i] += 1
        ic = min(n - 1, max(0, int(math.floor((c - lo) / binw))))
        vol[ic] += v
        amt[ic] += a

    total_tpo = sum(tpo)
    poc = max(range(n), key=lambda i: (tpo[i], vol[i], i))
    # 价值区：自 POC起，比较上下各两档 TPO 之和，向大侧扩张至 70%
    target = VA_RATIO * total_tpo
    in_va = [False] * n
    in_va[poc] = True
    acc = tpo[poc]
    up, dn = poc + 1, poc - 1
    while acc < target and (up < n or dn >= 0):
        up_sum = sum(tpo[up:min(n, up + 2)]) if up < n else -1
        dn_sum = sum(tpo[max(0, dn - 1):dn + 1]) if dn >= 0 else -1
        if up_sum >= dn_sum and up < n:
            for i in range(up, min(n, up + 2)):
                in_va[i] = True
                acc += tpo[i]
            up += 2
        elif dn >= 0:
            for i in range(max(0, dn - 1), dn + 1):
                in_va[i] = True
                acc += tpo[i]
            dn -= 2
        else:
            break
    va_idx = [i for i in range(n) if in_va[i]]
    vah = round(lo + (max(va_idx) + 1) * binw, 2)
    val = round(lo + min(va_idx) * binw, 2)

    first_letter = PERIODS[0][0] if 'A' in per else sorted(per)[0]
    ib_high = per[first_letter]['high']
    ib_low = per[first_letter]['low']
    ext_up = next((L for L, _, _ in PERIODS if L in per and per[L]['high'] > ib_high), None)
    ext_dn = next((L for L, _, _ in PERIODS if L in per and per[L]['low'] < ib_low), None)

    levels = []
    for i in range(n - 1, -1, -1):
        levels.append({
            'p_lo': round(lo + i * binw, 2), 'p_hi': round(lo + (i + 1) * binw, 2),
            'tpo': tpo[i], 'letters': ''.join(sorted(letters[i])),
            'volume': round(vol[i], 2), 'amount': round(amt[i], 2),
            'in_va': in_va[i], 'is_poc': i == poc,
        })
    close = rows[-1][3]
    return {
        'ok': True, 'code': code, 'name': names.get(code, ''), 'date': date,
        'source': 'data/1min 分钟K线（近似推断口径，精确版需逐笔tick）',
        'minutes': len(rows), 'periods': [{'letter': L, 'bars': per[L]['bars'],
                                          'high': per[L]['high'], 'low': per[L]['low'],
                                          'volume': round(per[L]['volume'], 2)}
                                         for L, _, _ in PERIODS if L in per],
        'price_low': lo, 'price_high': hi, 'bin': round(binw, 2), 'aggregated': step > 1,
        'levels': levels, 'total_tpo': total_tpo,
        'poc': round(lo + (poc + 0.5) * binw, 2), 'poc_tpo': tpo[poc],
        'poc_range': [round(lo + poc * binw, 2), round(lo + (poc + 1) * binw, 2)],
        'vah': vah, 'val': val, 'va_tpo': acc, 'va_pct': round(acc / total_tpo * 100, 1) if total_tpo else 0,
        'ib_high': ib_high, 'ib_low': ib_low, 'ib_period': first_letter,
        'ext_up': ext_up, 'ext_down': ext_dn,
        'close': close, 'volume': round(sum(r[4] for r in rows), 2), 'volume_unit': '手',
        'note': '分钟近似（推断）：TPO=30分钟时段(A–H)触碰价位档的次数；量按分钟收盘归集；'
                '价值区自POC按上下两档TPO之和扩张至70%%；初始平衡=%s段高低。' % first_letter,
    }
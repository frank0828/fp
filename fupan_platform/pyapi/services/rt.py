# -*- coding: utf-8 -*-
"""实时日线合成（日线_实时/）。

该目录由实时合成脚本写入：当天最后一根是盘中未收盘 K 线（is_intraday=True）。
本模块只读，不参与任何回测，也不改写历史日线。
"""
import os

import pandas as pd

DATA_ROOT = os.path.join(os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data'))), 'stock_data')
RT_SUBDIR = '日线_实时'


def _rt_file(code):
    code = str(code).strip().zfill(6)
    if not (len(code) == 6 and code.isdigit()):
        raise ValueError('code 必须是 6 位数字')
    for d in os.listdir(DATA_ROOT):
        if not d.startswith(code + '_'):
            continue
        full = os.path.join(DATA_ROOT, d, RT_SUBDIR)
        if not os.path.isdir(full):
            continue
        for f in sorted(os.listdir(full)):
            if f.endswith('.csv'):
                return os.path.join(full, f), d.split('_', 1)[1]
    raise FileNotFoundError('未找到 %s 的日线_实时 文件' % code)


def listing():
    """有实时合成文件的股票清单。"""
    out = []
    if not os.path.isdir(DATA_ROOT):
        return out
    for entry in sorted(os.listdir(DATA_ROOT)):
        parts = entry.split('_', 1)
        if len(parts) < 2 or len(parts[0]) != 6:
            continue
        full = os.path.join(DATA_ROOT, entry, RT_SUBDIR)
        if not os.path.isdir(full):
            continue
        files = [f for f in sorted(os.listdir(full)) if f.endswith('.csv')]
        if not files:
            continue
        out.append({
            'code': parts[0],
            'name': parts[1],
            'file': files[0],
            'daily_path': os.path.join(DATA_ROOT, entry, '日线', parts[0] + '_daily.csv'),
        })
    return out


def bars(code, limit=250):
    """返回最近 limit 根（含最后一根未收盘 K 线）与 is_intraday 标记。"""
    path, name = _rt_file(code)
    limit = max(30, min(int(limit or 250), 5000))
    df = pd.read_csv(path)
    need = ['timestamps', 'open', 'high', 'low', 'close']
    for k in need:
        if k not in df.columns:
            raise ValueError('日线_实时 缺列 %s' % k)
    df = df.dropna(subset=need).sort_values('timestamps')
    df = df.tail(limit)
    out = []
    for _, r in df.iterrows():
        out.append({
            'date': str(r['timestamps'])[:10],
            'o': round(float(r['open']), 3),
            'h': round(float(r['high']), 3),
            'l': round(float(r['low']), 3),
            'c': round(float(r['close']), 3),
            'v': float(r['volume']) if 'volume' in df.columns and pd.notna(r['volume']) else 0,
        })
    intraday = False
    if 'is_intraday' in df.columns and len(df):
        intraday = str(df.iloc[-1]['is_intraday']).strip().lower() in ('true', '1')
    return {
        'ok': True,
        'code': str(code).strip().zfill(6),
        'name': name,
        'file': os.path.basename(path),
        'bars': out,
        'intraday': intraday,
        'note': '最后一根可能是盘中未收盘 K 线，仅供盘中观察，不是交易所行情。',
    }

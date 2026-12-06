# -*- coding: utf-8 -*-
"""从历史面板生成公式引擎用的长序列（Float32 二进制 + 元信息）。

为什么单独一份二进制：
  公式引擎（jrsds_formula.js）要对每只股票取整段 OHLCV 做 REF/HHV/CROSS，
  三天量级的 JSON 会有 200MB+，容器直接读不动；Float32 定长数组 80MB，
  node 侧 readFileSync 后即是一块连续内存，不需要解析。

产物（都在 panel/ 下）：
  series.bin          Float32，按字段分段：[o][h][l][c][v]，每段 stocks×n
  series_meta.json    {n, dates, codes, fields}
  index_series.json   指数序列（与股票同一交易日历对齐）

用法：
  python jrsds_build_series.py                 # 默认读 panel/，写 panel/
  python jrsds_build_series.py --days 250      # 只保留最近 250 个交易日
"""
import argparse
import csv
import glob
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
INDEX_ROOT = os.path.join(os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data'))), 'index_data')
WANT_INDEX = {
    '000001_上证指数': '000001',
    '000300_沪深300': '000300',
    '000905_中证500': '000905',
    '000852_中证1000': '000852',
    '399001_深证成指': '399001',
    '399006_创业板指': '399006',
}
FIELDS = [('o', 'open'), ('h', 'high'), ('l', 'low'), ('c', 'close'), ('v', 'volume')]


def load_index(code_key, dirname):
    p = os.path.join(INDEX_ROOT, dirname, '日线', code_key + '_daily.csv')
    if not os.path.exists(p):
        base = os.path.join(INDEX_ROOT, dirname, '日线')
        cands = [os.path.join(base, f) for f in os.listdir(base)] if os.path.isdir(base) else []
        cands = [c for c in cands if c.endswith('.csv')]
        if not cands:
            return None
        p = cands[0]
    rows = {}
    with open(p, 'r', encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            d = (r.get('timestamps') or r.get('trade_date') or '').replace('/', '-')[:10]
            s = ''.join(ch for ch in d if ch.isdigit())
            if len(s) == 8:
                d = '%s-%s-%s' % (s[:4], s[4:6], s[6:])
            try:
                if float(r.get('close') or 0) <= 0:
                    continue
                rows[d] = (float(r.get('open') or 0), float(r.get('high') or 0),
                           float(r.get('low') or 0), float(r.get('close') or 0),
                           float(r.get('volume') or 0), float(r.get('amount') or 0))
            except (TypeError, ValueError):
                continue
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--panel', default=os.path.join(HERE, 'panel'))
    ap.add_argument('--days', type=int, default=0, help='只保留最近 N 个交易日（0=全部）')
    ap.add_argument('--min-count', type=int, default=2000,
                    help='某日股票数少于此值视为不完整截面，不进交易日历')
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(args.panel, 'ym=*', 'part-*.parquet')))
    if not files:
        sys.exit('没有找到面板分区：%s' % args.panel)

    cols = ['code', 'dt', 'date'] + [src for _, src in FIELDS]
    parts = []
    for i, p in enumerate(files, 1):
        try:
            d = pd.read_parquet(p, columns=cols)
        except Exception:
            # 首版面板没有 dt 列（按各股自身交易日切尾），用 date 兜底
            d = pd.read_parquet(p)
            if 'dt' not in d.columns:
                d['dt'] = d['date']
            d = d[cols]
        parts.append(d)
        if i % 12 == 0:
            print('  read %d/%d parts' % (i, len(files)), flush=True)
    df = pd.concat(parts, ignore_index=True)
    del parts

    # dt = 截面日期（面板已按统一交易日历补齐）；date = 该股真实最后交易日
    counts = df.groupby('dt').size()
    cal = sorted(d for d, n in counts.items() if n >= args.min_count)
    if not cal:
        sys.exit('交易日历为空（min-count=%d 太高？）' % args.min_count)
    if args.days:
        cal = cal[-args.days:]
    n = len(cal)
    dset = set(cal)
    df = df[df['dt'].isin(dset)]

    last = cal[-1]
    codes = sorted(df.loc[df['dt'] == last, 'code'].unique().tolist())
    ci = {c: i for i, c in enumerate(codes)}
    di = {d: i for i, d in enumerate(cal)}
    rows = df['code'].map(ci)
    colsidx = df['dt'].map(di)
    ok = rows.notna() & colsidx.notna()
    r = rows[ok].to_numpy(dtype=np.int64)
    c = colsidx[ok].to_numpy(dtype=np.int64)

    blocks = []
    for key, src in FIELDS:
        arr = np.full((len(codes), n), np.nan, dtype=np.float32)
        arr[r, c] = df.loc[ok, src].to_numpy(dtype=np.float32)
        blocks.append(arr.tobytes())
        nan_pct = 100.0 * np.isnan(arr).mean()
        print('  %s: %d stocks x %d days, NaN %.1f%%' % (key, len(codes), n, nan_pct))

    bin_path = os.path.join(args.panel, 'series.bin')
    # 空面板不能覆盖上一份：否则公式引擎/历史截面全部失效
    if not codes:
        sys.exit('[ERROR] 最后一交易日没有个股数据，保留上一份 panel/series.bin')
    # 原子写：108MB 的 series.bin 直接用 'wb' 覆盖会让服务端读到半截面板
    bin_temp = bin_path + '.tmp'
    with open(bin_temp, 'wb') as f:
        for b in blocks:
            f.write(b)
    os.replace(bin_temp, bin_path)
    meta = {
        'n': n,
        'dates': cal,
        'codes': codes,
        'fields': [k for k, _ in FIELDS],
        'bytes_per_field': len(codes) * n * 4,
        'built_at': pd.Timestamp.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    meta_temp = os.path.join(args.panel, 'series_meta.json')
    with open(meta_temp + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(meta_temp + '.tmp', meta_temp)

    # ---- 指数序列：与股票同一交易日历对齐 ----
    data = {}
    names = []
    for dirname, key in WANT_INDEX.items():
        rows_i = load_index(key, dirname)
        if not rows_i:
            print('  skip index %s' % dirname)
            continue
        arrs = {k: [None] * n for k in ('o', 'h', 'l', 'c', 'v', 'a')}
        for j, d in enumerate(cal):
            v = rows_i.get(d)
            if not v:
                continue
            arrs['o'][j], arrs['h'][j], arrs['l'][j] = v[0], v[1], v[2]
            arrs['c'][j], arrs['v'][j], arrs['a'][j] = v[3], v[4], v[5]
        data[key] = arrs
        names.append(key)
        print('  index %s aligned, last=%s' % (key, rows_i.get(cal[-1]) and 'ok' or 'missing'))
    index_temp = os.path.join(args.panel, 'index_series.json')
    with open(index_temp + '.tmp', 'w', encoding='utf-8') as f:
        json.dump({'n': n, 'codes': names, 'data': data}, f,
                  ensure_ascii=False, separators=(',', ':'))
    os.replace(index_temp + '.tmp', index_temp)

    print('series.bin %.1f MB  n=%d  stocks=%d  %s ~ %s'
          % (os.path.getsize(bin_path) / 1e6, n, len(codes), cal[0], cal[-1]))


if __name__ == '__main__':
    main()

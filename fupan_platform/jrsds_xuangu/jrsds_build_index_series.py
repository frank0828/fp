"""Build index series (OHLCV) aligned to the same 65-day window as stock series."""
import csv
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

ROOT = os.path.join(os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data'))), 'index_data')
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'index_series.json')
N = 65

# 目录名 -> 公式里用的键
WANT = {
    '000001_上证指数': '000001',
    '000300_沪深300': '000300',
    '000905_中证500': '000905',
    '000852_中证1000': '000852',
    '399001_深证成指': '399001',
    '399006_创业板指': '399006',
}


def load(path):
    rows = []
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        rd = csv.DictReader(f)
        for r in rd:
            try:
                c = float(r.get('close') or 0)
            except (TypeError, ValueError):
                continue
            if c <= 0:
                continue
            def fget(k):
                try:
                    return float(r.get(k) or 0)
                except (TypeError, ValueError):
                    return 0.0
            rows.append((
                r.get('timestamps') or r.get('trade_date') or '',
                fget('open'), fget('high'), fget('low'), c, fget('volume'), fget('amount'),
            ))
    rows.sort(key=lambda x: x[0])
    return rows


data = {}
names = []
for dirname, key in WANT.items():
    p = os.path.join(ROOT, dirname, '日线', key + '_daily.csv')
    if not os.path.exists(p):
        # 有些目录文件名前缀不一定等于代码
        cands = []
        base = os.path.join(ROOT, dirname, '日线')
        if os.path.isdir(base):
            cands = [os.path.join(base, f) for f in os.listdir(base) if f.endswith('.csv')]
        if not cands:
            print('skip', dirname)
            continue
        p = cands[0]
    rows = load(p)
    if len(rows) < 10:
        print('too short', dirname, len(rows))
        continue
    tail = rows[-N:]
    pad = N - len(tail)
    o = [None] * pad + [r[1] for r in tail]
    h = [None] * pad + [r[2] for r in tail]
    l = [None] * pad + [r[3] for r in tail]
    c = [None] * pad + [r[4] for r in tail]
    v = [None] * pad + [r[5] for r in tail]
    a = [None] * pad + [r[6] for r in tail]
    data[key] = {'o': o, 'h': h, 'l': l, 'c': c, 'v': v, 'a': a}
    names.append(key)
    print('%-8s %d rows, last %s' % (key, len(tail), tail[-1][0]))

payload = {'n': N, 'codes': names, 'data': data}
# 原子写：避免服务端/页面读到重写中的半截 JSON
temp = OUT + '.tmp'
with open(temp, 'w', encoding='utf-8') as f:
    json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))
os.replace(temp, OUT)
print('\nwrote %s (%.1f KB)  indices=%d' % (OUT, os.path.getsize(OUT) / 1024, len(names)))

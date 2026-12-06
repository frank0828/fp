"""Build sector (concept / industry) snapshot for "一句话选股" sector queries.

Reads concept_data_new/*.csv and industry_data/sw_industry/*.csv,
computes position / drawdown / consolidation metrics, writes sectors.js.

Fields per sector:
  code, name, kind, days
  close, pct, amount
  ma5/10/20/60/120, above20/60/120
  chg5/10/20/60/120         区间涨幅 %
  pos20/60/120              区间位置 0-100
  dd60/120                  距高点回撤 %（负数）
  amp120                    120日振幅 %（(hi-lo)/lo*100）
  consol60                  60日内收盘价在 ±band% 内的最长连续天数
  volRatio                  近5日均量 / 前20日均量
"""
import csv
import datetime
import glob
import json
import os
import sys

ROOT = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sectors.js')

CONCEPT_DIR = os.path.join(ROOT, 'concept_data_new')
SW_DIR = os.path.join(ROOT, 'industry_data', 'sw_industry')
THS_DIR = os.path.join(ROOT, 'ths_industry_data')
CONCEPT_LIST = os.path.join(CONCEPT_DIR, 'concept_list.csv')

LOOKBACK = 120
MIN_DAYS = 60


def load_csv(path):
    """兼容两种格式：
      A) trade_time,open,high,low,close,volume,amount
      B) trade_date,close,amount   （申万行业只有收盘价）
    返回 (rows, has_ohlc)
    """
    rows = []
    has_ohlc = False
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        rd = csv.DictReader(f)
        cols = set(rd.fieldnames or [])
        has_ohlc = {'open', 'high', 'low'} <= cols
        for r in rd:
            try:
                c = float(r.get('close') or 0)
            except (TypeError, ValueError):
                continue
            if c <= 0:
                continue
            try:
                if has_ohlc:
                    lo = float(r.get('low') or c)
                    hi = float(r.get('high') or c)
                else:
                    lo = hi = c
                v = float(r.get('volume') or 0)
                a = float(r.get('amount') or 0)
            except (TypeError, ValueError):
                continue
            d = r.get('trade_time') or r.get('trade_date') or r.get('date') or ''
            rows.append((d, lo, hi, c, v, a))
    rows.sort(key=lambda x: x[0])
    return rows, has_ohlc


def ma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def pct(a, b):
    if not b:
        return None
    return round((a / b - 1) * 100, 2)


def pos(close, hi, lo):
    if hi == lo:
        return 50.0
    return round((close - lo) / (hi - lo) * 100, 1)


def longest_consol(closes, band_pct=3.0):
    """最长连续区间，使收盘价相对区间中值的偏离都 <= band_pct."""
    best = 0
    n = len(closes)
    for i in range(n):
        for j in range(i + best + 1, min(i + 61, n)):
            seg = closes[i:j + 1]
            mid = sum(seg) / len(seg)
            if mid <= 0:
                break
            if max(abs(x / mid - 1) * 100 for x in seg) <= band_pct:
                best = max(best, j - i + 1)
            else:
                break
    return best


def build_one(path, name, code, kind, stale_days=120, asof=None, loaded=None):
    """算一个板块的指标。

    asof 给定时只用到该日（含）为止的数据，用于「按日期回看板块」；
    loaded 可直接传 (rows, has_ohlc)，供服务端复用已读进内存的序列。
    """
    if loaded is not None:
        rows, has_ohlc = loaded
    else:
        rows, has_ohlc = load_csv(path)
    if asof:
        a = str(asof).replace('-', '')[:8]
        rows = [r for r in rows if str(r[0]).replace('-', '')[:8] <= a]
        if not rows:
            return None
    if len(rows) < MIN_DAYS:
        return None
    # 最新交易日过老的剔除（申万部分数据停在 2021；asof 模式下以 asof 为基准）
    if stale_days and rows[-1][0]:
        last = rows[-1][0].replace('-', '')
        if len(last) == 8 and last.isdigit():
            today = datetime.date.today()
            if asof:
                a = str(asof).replace('-', '')[:8]
                try:
                    today = datetime.date(int(a[:4]), int(a[4:6]), int(a[6:8]))
                except ValueError:
                    pass
            try:
                ld = datetime.date(int(last[:4]), int(last[4:6]), int(last[6:]))
                if (today - ld).days > stale_days:
                    return None
            except ValueError:
                pass
    rows = rows[-LOOKBACK:]
    closes = [r[3] for r in rows]
    highs = [r[2] for r in rows]
    lows = [r[1] for r in rows]
    # 只有收盘价的数据：用收盘价序列充当高低价，否则所有 pos 都会恒为 50
    if not has_ohlc:
        highs = closes
        lows = closes
    vols = [r[4] for r in rows]
    amounts = [r[5] for r in rows]
    n = len(closes)
    c0 = closes[-1]
    p0 = closes[-2] if n >= 2 else c0

    def window(k):
        k = min(k, n)
        return closes[-k:], highs[-k:], lows[-k:]

    out = {
        'code': code, 'name': name, 'kind': kind, 'days': n,
        'close': round(c0, 2),
        'pct': pct(c0, p0),
        'amount': round(amounts[-1] / 1e8, 2) if amounts[-1] else 0,   # 亿
    }
    for k in (5, 10, 20, 60, 120):
        m = ma(closes, k)
        out['ma%d' % k] = round(m, 2) if m else None
        if m and k in (20, 60, 120):
            out['above%d' % k] = 1 if c0 > m else 0
        if k <= n:
            out['chg%d' % k] = pct(c0, closes[-k])
    for k in (20, 60, 120):
        if k <= n:
            _, hh, ll = window(k)
            out['pos%d' % k] = pos(c0, max(hh), min(ll))
            out['dd%d' % k] = pct(c0, max(hh))
    if n >= 120:
        _, hh, ll = window(120)
        out['amp120'] = round((max(hh) - min(ll)) / min(ll) * 100, 2) if min(ll) > 0 else None
    if n >= 60:
        out['consol60'] = longest_consol(closes[-60:])
    if n >= 25:
        v5 = sum(vols[-5:]) / 5
        v20 = sum(vols[-25:-5]) / 20
        out['volRatio'] = round(v5 / v20, 2) if v20 else None

    # ---- 数据质量闸门 ----
    # 部分板块（如“昨日涨停”类指数化板块）的收盘价与均线量级错位百万倍，
    # 会让 pos120=0 / chg120=-100 并把它们顶到“极低位”榜首，必须剔除。
    for k in (20, 60, 120):
        m = out.get('ma%d' % k)
        if m and c0:
            ratio = m / c0
            if ratio > 3 or ratio < 0.33:
                return None
    for k in (20, 60, 120):
        v = out.get('chg%d' % k)
        if v is not None and (v < -95 or v > 300):
            return None
    # “昨日涨停/连板表现”类策略指数每日重算基准，会出现 chg60=1098%、dd120=-99.99 这类值，
    # 它们不是真实板块，一并剔除。
    for k in (60, 120):
        v = out.get('dd%d' % k)
        if v is not None and v < -90:
            return None
    if c0 <= 0 or c0 > 1e7:
        return None

    return out, rows[-1][0]


def main():
    items = []
    seen = set()
    dates = []

    # 概念板块：文件名形如 名称_代码_daily.csv
    if os.path.isdir(CONCEPT_DIR):
        for p in sorted(glob.glob(os.path.join(CONCEPT_DIR, '*_daily.csv'))):
            base = os.path.basename(p)[:-len('_daily.csv')]
            if '_' not in base:
                continue
            name, code = base.rsplit('_', 1)
            if code in seen:
                continue
            res = build_one(p, name, code, 'concept')
            if res:
                r, d = res
                seen.add(code)
                items.append(r)
                if d:
                    dates.append(d)

    # 申万行业：文件名 801010_daily.csv / 850336_daily.csv，名称从 L1/L2/L3 映射表取
    sw_names = {}
    for lv in ('L1', 'L2', 'L3'):
        fp = os.path.join(os.path.dirname(SW_DIR), 'sw_industry_%s_20260319.csv' % lv)
        if not os.path.exists(fp):
            continue
        with open(fp, 'r', encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                ic = (row.get('index_code') or '').split('.')[0].strip()
                nm = (row.get('industry_name') or '').strip()
                if ic and nm:
                    sw_names[ic] = nm
    if os.path.isdir(SW_DIR):
        for p in sorted(glob.glob(os.path.join(SW_DIR, '*_daily.csv'))):
            code = os.path.basename(p)[:-len('_daily.csv')]
            if not code.isdigit() or code in seen:
                continue
            name = sw_names.get(code, '申万' + code)
            res = build_one(p, name, code, 'sw')
            if res:
                r, d = res
                seen.add(code)
                items.append(r)
                if d:
                    dates.append(d)

    # 同花顺行业（可能含财务预增等，一并收）
    if os.path.isdir(THS_DIR):
        for p in sorted(glob.glob(os.path.join(THS_DIR, '*_daily.csv'))):
            base = os.path.basename(p)[:-len('_daily.csv')]
            if '_' not in base:
                continue
            name, code = base.rsplit('_', 1)
            if code in seen:
                continue
            res = build_one(p, name, code, 'ths')
            if res:
                r, d = res
                seen.add(code)
                items.append(r)
                if d:
                    dates.append(d)

    raw_date = max(dates) if dates else ''
    if len(raw_date) == 8 and raw_date.isdigit():
        date = '%s-%s-%s' % (raw_date[:4], raw_date[4:6], raw_date[6:])
    else:
        date = raw_date

    payload = {
        'date': date,
        'count': len(items),
        'fields': ['pos20', 'pos60', 'pos120', 'chg5', 'chg20', 'chg60', 'chg120',
                   'dd60', 'dd120', 'amp120', 'consol60', 'volRatio',
                   'ma5', 'ma20', 'ma60', 'ma120', 'above20', 'above60', 'above120'],
        'items': items,
    }
    js = 'var SECTORS = ' + json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + ';\n'
    js += 'if (typeof module !== "undefined") module.exports = SECTORS;\n'
    # 空板块不能覆盖上一份：否则板块页/策略选股会直接空白
    if not items:
        print('[ERROR] 板块为空（找不到板块日线），保留上一份 sectors.js', file=sys.stderr)
        raise SystemExit(1)
    # 原子写：先写 .tmp 再替换，避免每日更新重写期间前端拿到半截 sectors.js
    temp = OUT + '.tmp'
    with open(temp, 'w', encoding='utf-8') as f:
        f.write(js)
    os.replace(temp, OUT)
    print('sectors: %d  date=%s  -> %s (%.1f MB)'
          % (len(items), date, OUT, os.path.getsize(OUT) / 1e6))
    if items:
        s = items[0]
        print('sample:', json.dumps({k: s[k] for k in list(s)[:14]}, ensure_ascii=False))


if __name__ == '__main__':
    main()

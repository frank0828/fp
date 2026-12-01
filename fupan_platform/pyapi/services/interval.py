# -*- coding: utf-8 -*-
"""区间全市场排名：资金、换手率与涨跌幅三个维度，仅日线、个股。

后台线程扫描全市场日线，一次扫描算齐三维，排名接口内存排序。

口径（与 Node /api/rangestat 完全一致）：
- 涨跌幅 = (区间末收 - 区间首收) / 区间首收 × 100
- 资金 = 区间成交额合计（元）
- 换手 = Σ 区间内每日 成交量 / 当日流通股本（daily_indicators float_share 万股）×100；
  缺指标文件或区间内无股本记录的股票换手为 null，不参与换手排名。
不复权，本地历史数据。状态只在进程内存，重启即丢（重扫即可）。
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import pandas as pd

from .scan import Busy, _enumerate_daily, _new_state, _finish, _start, normalize_codes, progress

DATA_ROOT = os.path.join(os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data'))), 'stock_data')
STATE = _new_state()
METRICS = ('amount', 'turnover', 'pct')
METRIC_NAMES = {'amount': '资金(成交额)', 'turnover': '换手率', 'pct': '涨跌幅'}


def _one(code, name, path, frm, to):
    try:
        df = pd.read_csv(path, usecols=['timestamps', 'close', 'volume', 'amount'])
        df = df.dropna(subset=['close'])
        df = df[(df['timestamps'] >= frm) & (df['timestamps'] <= to) & (df['close'] > 0)]
        if not len(df):
            return None
        c = df['close'].values.astype(float)
        v = df['volume'].values.astype(float)
        a = df['amount'].values.astype(float)
        pct = round(float(c[-1] / c[0] - 1) * 100, 2)
        amount = round(float(a.sum()), 2)

        turnover = None
        ipath = os.path.join(os.path.dirname(path), '%s_daily_indicators.csv' % code)
        if os.path.exists(ipath):
            try:
                ind = pd.read_csv(ipath, usecols=['trade_date', 'float_share'])
                ind = ind.dropna()
                ind = ind[ind['float_share'] > 0]
                fmap = {str(d): float(f) for d, f in zip(ind['trade_date'].astype(str), ind['float_share'])}
                total, hit = 0.0, 0
                for d, vol in zip(df['timestamps'].astype(str), v):
                    f = fmap.get(d.replace('-', ''))
                    if f:
                        total += vol / (f * 1e4) * 100
                        hit += 1
                if hit:
                    turnover = round(total, 2)
            except Exception:
                pass
        return {'code': code, 'name': name, 'amount': amount, 'pct': pct,
                'turnover': turnover, 'days': int(len(df))}
    except Exception:
        return None


def start(payload):
    if STATE['running']:
        raise Busy('区间排名扫描正在进行中，请等待完成')
    frm = str(payload.get('from') or '')[:10]
    to = str(payload.get('to') or '')[:10]
    for d in (frm, to):
        if len(d) != 10 or d[4] != '-' or d[7] != '-':
            raise ValueError('from/to 必须是 YYYY-MM-DD 日期')
    if frm > to:
        raise ValueError('from 不能晚于 to')
    code_list = normalize_codes(payload.get('codes'))

    def work():
        _start(STATE)
        try:
            universe = _enumerate_daily()
            if code_list:
                wanted = set(code_list)
                universe = [it for it in universe if it[0] in wanted]
            STATE['total'] = len(universe)
            rows, done = [], 0
            with ThreadPoolExecutor(max_workers=min(8, max(1, len(universe)))) as ex:
                futs = [ex.submit(_one, c, n, p, frm, to) for c, n, p in universe]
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
            STATE['results'] = {
                'from': frm, 'to': to,
                'total_stocks': len(universe), 'scanned': done,
                'rankable': len(rows),
                'scan_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'elapsed_seconds': round(time.time() - STATE['start_time'], 1),
                'rows': rows,
            }
        except Exception as e:
            STATE['error'] = str(e)
        finally:
            _finish(STATE)

    threading.Thread(target=work, daemon=True).start()
    scope = ('指定 %d 只' % len(code_list)) if code_list else '全市场'
    return {'ok': True, 'msg': '区间排名扫描已启动（%s，%s ~ %s）' % (scope, frm, to)}


def run_progress():
    return progress(STATE)


def _sorted_rows(rows, metric):
    valid = [r for r in rows if r.get(metric) is not None]
    valid.sort(key=lambda r: r[metric], reverse=True)
    return valid


def rank(metric='amount', top=50, code=None):
    data = STATE['results']
    if not data:
        raise FileNotFoundError('暂无区间排名结果，请先执行扫描')
    metric = str(metric or 'amount')
    if metric not in METRICS:
        raise ValueError('metric 必须是 amount/turnover/pct')
    try:
        top = max(1, min(int(top or 50), 500))
    except (TypeError, ValueError):
        raise ValueError('top 必须是整数')
    rows = data['rows']
    ordered = _sorted_rows(rows, metric)
    out = []
    for i, r in enumerate(ordered[:top]):
        out.append({'rank': i + 1, **r})
    self_info = None
    if code:
        code = str(code).strip().zfill(6)
        ranks = {}
        row = None
        for m in METRICS:
            lst = _sorted_rows(rows, m)
            idx = next((i for i, r in enumerate(lst) if r['code'] == code), None)
            ranks[m] = (idx + 1) if idx is not None else None
            if m == metric and idx is not None:
                row = lst[idx]
        if any(ranks.values()) or any(r['code'] == code for r in rows):
            self_info = {'code': code, 'ranks': ranks, 'row': row,
                         'totals': {m: len(_sorted_rows(rows, m)) for m in METRICS}}
    return {'ok': True, 'metric': metric, 'metric_name': METRIC_NAMES[metric],
            'from': data['from'], 'to': data['to'],
            'rankable': len(ordered), 'total_stocks': data['total_stocks'],
            'scan_time': data['scan_time'], 'results': out, 'self': self_info}
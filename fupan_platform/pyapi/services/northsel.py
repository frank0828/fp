# -*- coding: utf-8 -*-
"""北向选股：陆股通18条规则的季度口径改造。

2024-08-18 沪深港通信息披露改革后，个股持股由每日披露改为季度披露。
季度披露——tushare hk_hold 日频止于 2024-08-17，之后仅季末快照；东财
RPT_MUTUAL_HOLDSTOCKNORTH_STA 同样只剩季末。原 18 条中昨日/5日/20日三档
合并为季度一档，4 周连续买入/流出两条无法计算（标注断供）。

数据：数据目录/northbound/holdings_YYYYMMDD.csv（fetch_northbound.py 下载，
tushare hk_hold，vol=持股数量(股)，ratio=持股占流通股比(%)）。
流通股本取本地 daily_indicators.csv 季末值；季度均价 VWAP=季度成交额/成交量
（本地不复权日线，amount 单位元、volume 单位股）。净买入额=持股差分×季度VWAP，
为推断口径（官方每日净买额已断供）。

形态：后台线程 + 模块级 state + 进度轮询（与 scan.py / techsel.py 一致）；
结果落盘 数据目录/northsel_results/，重启后可从 latest.json 恢复。
"""
import glob
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import pandas as pd

from .scan import Busy, _enumerate_daily, _new_state, _finish, _start, normalize_codes, progress

DATA_BASE = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))
DATA_ROOT = os.path.join(DATA_BASE, 'stock_data')
NB_ROOT = os.path.join(DATA_BASE, 'northbound')
RESULT_ROOT = os.path.join(DATA_BASE, 'northsel_results')

STATE = _new_state()

# 原 18 条 → 季度口径 8 条；desc 写明映射关系与推断口径
RULES = [
    {'id': 'buy_1pct', 'name': '季度大买超流通盘1%', 'kind': 'filter', 'sort': 'add_pct', 'reverse': True,
     'desc': '原883940「20日前持股很少、近20日买入超流通盘1%」的季度口径：上季持股占流通盘<0.5%'
             '（含上季无持股/本季新进），本季净买入量≥流通盘1%。「很少」阈值0.5%为推断。'},
    {'id': 'double_add', 'name': '季度加仓超1倍', 'kind': 'filter', 'sort': 'delta_pct', 'reverse': True,
     'desc': '原883941「20日前持股较多、近20日加仓超1倍」的季度口径：上季持股占流通盘≥0.5%'
             '（「较多」阈值0.5%为推断），本季持股较上季增加≥100%。'},
    {'id': 'netbuy_top', 'name': '季度净买入额前十', 'kind': 'rank', 'sort': 'netbuy_yi', 'reverse': True,
     'desc': '原883942/943/944（昨日/5日/20日净买入额前十）合并为季度口径：净买入额=（本季持股-上季持股）'
             '×本季成交均价（VWAP=季度成交额/成交量，本地不复权日线）。推断口径：官方每日净买额'
             '2024-08-18起断供，以持股差分推算，含送转/增发导致的持股变动，非真实买入金额。'},
    {'id': 'add_top', 'name': '季度增仓前十', 'kind': 'rank', 'sort': 'add_pct', 'reverse': True,
     'desc': '原883945/946/947（昨日/5日/20日增仓前十）合并为季度口径：增仓=（本季持股-上季持股）'
             '/季末流通股本（本地 daily_indicators），按占流通盘比排名。'},
    {'id': 'reduce_40_80', 'name': '季度减仓4-8成', 'kind': 'filter', 'sort': 'delta_pct', 'reverse': False,
     'desc': '原883948「近20日减仓4-8成」的季度口径：本季持股较上季减少40%~80%（含边界）。'},
    {'id': 'reduce_80', 'name': '季度减仓超8成', 'kind': 'filter', 'sort': 'delta_pct', 'reverse': False,
     'desc': '原883949「近20日减仓超8成」的季度口径：本季持股较上季减少超过80%'
             '（含清仓：上季有持股、本季未披露，记为减仓100%）。'},
    {'id': 'netsell_top', 'name': '季度净卖出额前十', 'kind': 'rank', 'sort': 'netbuy_yi', 'reverse': False,
     'desc': '原883951/952/953（昨日/5日/20日净卖出额前十）合并为季度口径：净卖出额最大前十，'
             '口径同净买入额（持股差分×季度VWAP，推断）。'},
    {'id': 'reduce_top', 'name': '季度减仓幅度前十', 'kind': 'rank', 'sort': 'delta_pct', 'reverse': False,
     'desc': '原883954/955/956（昨日/5日/20日减仓前十）合并为季度口径：减仓幅度=（上季持股-本季持股）'
             '/上季持股，最大前十（含清仓=100%）。'},
]
RULE_BY_ID = {r['id']: r for r in RULES}

UNAVAILABLE = [
    {'name': '最近4周每周陆股通持续买入（原883939）',
     'reason': '日频持股2024-08-18起断供改季度披露，周频连续性无法计算'},
    {'name': '最近4周每周净流出（原883950）',
     'reason': '日频持股2024-08-18起断供改季度披露，周频连续性无法计算'},
]

NOTE = ('北向个股持股自2024-08-18起改为季度披露（改革前日频数据止于2024-08-17，tushare/东财实测一致）。'
        '本页全部规则为季度口径：以最新两季持股快照计算，昨日/5日/20日三档合并为季度一档。'
        '净买入额=持股差分×季度成交均价，为推断值，非官方净买额（已断供）。'
        '数据：tushare hk_hold，本地存档 数据目录/northbound/，可用 fetch_northbound.py 更新。')


def _load_meta():
    path = os.path.join(NB_ROOT, 'meta.json')
    if os.path.exists(path):
        try:
            with open(path, encoding='utf-8') as fp:
                return json.load(fp)
        except Exception:
            pass
    return None


def _holding_dates():
    files = sorted(glob.glob(os.path.join(NB_ROOT, 'holdings_*.csv')), reverse=True)
    dates = [os.path.basename(f)[9:17] for f in files]
    return dates[:2]


def meta():
    m = _load_meta()
    dates = _holding_dates()
    return {
        'ok': True,
        'rules': [{k: r[k] for k in ('id', 'name', 'kind', 'desc')} for r in RULES],
        'unavailable': UNAVAILABLE,
        'data_dates': dates,
        'fetched_at': (m or {}).get('fetched_at'),
        'note': NOTE,
    }


# ---------- 数据加载 ----------

def _load_holdings():
    dates = _holding_dates()
    if len(dates) < 2:
        raise FileNotFoundError('北向持股数据不足两季，请先运行 fetch_northbound.py 下载')
    now_d, prev_d = dates[0], dates[1]
    recs = {}
    for d, slot in ((prev_d, 'prev'), (now_d, 'now')):
        df = pd.read_csv(os.path.join(NB_ROOT, 'holdings_%s.csv' % d), dtype={'code': str})
        for r in df.itertuples(index=False):
            rec = recs.setdefault(r.code, {'vol_prev': 0, 'ratio_prev': 0.0, 'vol_now': 0, 'ratio_now': 0.0})
            rec['vol_' + slot] = int(r.vol)
            rec['ratio_' + slot] = float(r.ratio)
    return recs, now_d, prev_d


def _quarter_range(d):
    """季末日期 YYYYMMDD → (季度首日, 季末日) YYYY-MM-DD。"""
    y, m = int(d[:4]), int(d[4:6])
    qm = (m - 1) // 3 * 3 + 1
    return '%d-%02d-01' % (y, qm), '%s-%s-%s' % (d[:4], d[4:6], d[6:8])


def _float_at(ind, d):
    sub = ind[ind['trade_date'] <= d]
    if len(sub):
        return float(sub['float_share'].iloc[-1])
    return None


def _compute_one(code, name, csv_path, rec, q_start, q_end, now_d, prev_d):
    try:
        df = pd.read_csv(csv_path, usecols=['timestamps', 'close', 'volume', 'amount'])
        df = df.dropna(subset=['close'])
        df = df[df['close'] > 0]
        if len(df) < 2:
            return None
        c = df['close'].values.astype(float)
        close = round(float(c[-1]), 2)
        pct = round(float(c[-1] / c[-2] - 1) * 100, 2)

        q = df[(df['timestamps'] >= q_start) & (df['timestamps'] <= q_end)]
        vwap = None
        qv = q['volume'].sum()
        if qv > 0:
            vwap = float(q['amount'].sum() / qv)

        vol_prev, vol_now = rec['vol_prev'], rec['vol_now']
        delta = vol_now - vol_prev
        delta_pct = round(delta / vol_prev * 100, 2) if vol_prev > 0 else None

        # 流通股本（万股→股）：季末本地指标优先，缺失用 tushare ratio 反推
        float_now = float_prev = None
        ipath = os.path.join(DATA_ROOT, '%s_%s' % (code, name), '日线', '%s_daily_indicators.csv' % code)
        if os.path.exists(ipath):
            try:
                ind = pd.read_csv(ipath, usecols=['trade_date', 'float_share'])
                ind = ind.dropna()
                ind = ind[ind['float_share'] > 0]
                ind['trade_date'] = ind['trade_date'].astype(str)
                if len(ind):
                    float_now = _float_at(ind, now_d) or float(ind['float_share'].iloc[-1])
                    float_prev = _float_at(ind, prev_d) or float_now
            except Exception:
                pass
        if not float_now and rec['ratio_now'] > 0:
            float_now = vol_now / (rec['ratio_now'] / 100) / 1e4
        if not float_prev and rec['ratio_prev'] > 0:
            float_prev = vol_prev / (rec['ratio_prev'] / 100) / 1e4

        add_pct = round(delta / (float_now * 1e4) * 100, 2) if float_now else None
        netbuy_yi = round(delta * vwap / 1e8, 4) if vwap is not None else None

        return {
            'code': code, 'name': name, 'close': close, 'pct': pct,
            'vol_prev': vol_prev, 'vol_now': vol_now, 'delta': delta,
            'delta_pct': delta_pct,
            'ratio_prev': round(rec['ratio_prev'], 2), 'ratio_now': round(rec['ratio_now'], 2),
            'add_pct': add_pct, 'netbuy_yi': netbuy_yi,
        }
    except Exception:
        return None


def _match(rule_id, m):
    if rule_id == 'buy_1pct':
        return m['ratio_prev'] < 0.5 and m['add_pct'] is not None and m['add_pct'] >= 1
    if rule_id == 'double_add':
        return m['ratio_prev'] >= 0.5 and m['delta_pct'] is not None and m['delta_pct'] >= 100
    if rule_id == 'reduce_40_80':
        return m['delta_pct'] is not None and -80 <= m['delta_pct'] <= -40
    if rule_id == 'reduce_80':
        return m['delta_pct'] is not None and m['delta_pct'] < -80
    return m[RULE_BY_ID[rule_id]['sort']] is not None


# ---------- 任务 ----------

def start(payload):
    if STATE['running']:
        raise Busy('北向选股正在进行中，请等待完成')
    rule_id = str(payload.get('rule') or '')
    if rule_id not in RULE_BY_ID:
        raise ValueError('未知规则: %s' % rule_id)
    rule = RULE_BY_ID[rule_id]
    try:
        top = int(payload.get('top') or 10)
    except (TypeError, ValueError):
        raise ValueError('排名数量必须是整数')
    if not 1 <= top <= 500:
        raise ValueError('排名数量必须在 1~500 之间')
    code_list = normalize_codes(payload.get('codes'))

    def work():
        _start(STATE)
        try:
            recs, now_d, prev_d = _load_holdings()
            q_start, q_end = _quarter_range(now_d)
            local = {s[0]: s for s in _enumerate_daily()}
            union = set(recs)
            if code_list:
                picked = [local[c] for c in code_list if c in union and c in local]
                missing = [c for c in code_list if c not in union or c not in local]
            else:
                picked = [local[c] for c in sorted(union & set(local))]
                missing = sorted(union - set(local))
            STATE['total'] = len(picked)
            rows, done = [], 0
            with ThreadPoolExecutor(max_workers=min(8, max(1, len(picked)))) as ex:
                futs = [ex.submit(_compute_one, it[0], it[1], it[2], recs[it[0]],
                                  q_start, q_end, now_d, prev_d) for it in picked]
                for fut in as_completed(futs):
                    done += 1
                    STATE['done'] = done
                    try:
                        row = fut.result()
                        if row and _match(rule_id, row):
                            rows.append(row)
                    except Exception:
                        pass
            rows.sort(key=lambda r: r['code'])
            rows.sort(key=lambda r: r[rule['sort']], reverse=rule['reverse'])
            if rule['kind'] == 'rank':
                rows = rows[:top]
            now = datetime.now()
            STATE['results'] = {
                'rule': {k: rule[k] for k in ('id', 'name', 'kind', 'desc')},
                'top': top if rule['kind'] == 'rank' else None,
                'data_dates': [now_d, prev_d],
                'scan_date': now.strftime('%Y-%m-%d'),
                'scan_time': now.strftime('%H:%M:%S'),
                'total_stocks': len(picked),
                'scanned': done,
                'triggered_count': len(rows),
                'elapsed_seconds': round(time.time() - STATE['start_time'], 1),
                'missing_codes': missing,
                'results': rows,
            }
            _save(STATE['results'])
        except Exception as e:
            STATE['error'] = str(e)
        finally:
            _finish(STATE)

    threading.Thread(target=work, daemon=True).start()
    scope = ('指定 %d 只' % len(code_list)) if code_list else '全市场'
    return {'ok': True, 'msg': '北向选股已启动（%s，%s）' % (scope, rule['name'])}


def _save(data):
    try:
        os.makedirs(RESULT_ROOT, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        payload = json.dumps(data, ensure_ascii=False)
        with open(os.path.join(RESULT_ROOT, 'northsel_%s.json' % stamp), 'w', encoding='utf-8') as fp:
            fp.write(payload)
        with open(os.path.join(RESULT_ROOT, 'latest.json'), 'w', encoding='utf-8') as fp:
            fp.write(payload)
    except Exception:
        pass


def results():
    data = STATE['results']
    if not data:
        path = os.path.join(RESULT_ROOT, 'latest.json')
        if os.path.exists(path):
            try:
                with open(path, encoding='utf-8') as fp:
                    data = json.load(fp)
            except Exception:
                data = None
    if not data:
        raise FileNotFoundError('暂无结果，请先执行选股')
    return {'ok': True, **data}
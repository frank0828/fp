# -*- coding: utf-8 -*-
"""形态选股：以K线走势为模板，在全市场做相似度匹配。

模板可来自K线看盘框选，或按代码与窗口自动选取最近N根。
匹配对全市场每只个股最近N根收盘价计算相似度并取前top名。
相似度口径：相关系数、归一化欧氏距离、动态时间规整距离。
序列按首点归一化，只比较走势形状；可选仅保留与模板源股有共有板块的个股。

形态：后台线程 + 模块级 state + 进度轮询；
结果落盘 数据目录/pattern_results/，重启后可从 latest.json 恢复。
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import numpy as np
import pandas as pd

from .scan import Busy, _enumerate_daily, _new_state, _finish, _start, normalize_codes, progress, fresh_info

DATA_BASE = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))
DATA_ROOT = os.path.join(DATA_BASE, 'stock_data')
MEMBERS_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'jrsds_xuangu', 'block_members.json'))
RESULT_ROOT = os.path.join(DATA_BASE, 'pattern_results')

STATE = _new_state()

METHODS = [
    {'id': 'corr', 'name': '相关系数', 'desc': '皮尔逊相关系数：衡量两段走势形状的线性相关，范围[-1,1]，越大越相似。对价格量级不敏感，默认口径。'},
    {'id': 'euclid', 'name': '欧氏距离', 'desc': '归一化形态（各点除以首点）的均方根距离，越小越相似。对逐点偏离敏感。'},
    {'id': 'dtw', 'name': 'DTW距离', 'desc': '动态时间规整距离（除以长度归一），允许时间轴局部伸缩后再比对，越小越相似。'},
]
METHOD_BY_ID = {m['id']: m for m in METHODS}
DEFAULTS = {'method': 'corr', 'top': 30, 'window': 30}

NOTE = ('形态选股：以一段K线收盘走势为模板，在全市场最近N根中找最相似的个股。'
        '相似度采用相关系数、欧氏距离或DTW。'
        '序列按首点归一化只比形状。可选「仅共有板块」：用 block_members.json 只保留与模板源股有共有板块的个股；'
        '计算共有板块时剔除覆盖≥90%个股的全市场catch-all板块'
        '（如「同花顺全A」），否则「都是A股」会让任意两股都算共有板块、过滤失去意义。数据为本地不复权日线。')

# 覆盖个股数 ≥ 此比例 × 全部代码数 的板块视为全市场catch-all，不计入「共有板块」。
BROAD_FRACTION = 0.9

_lock = threading.Lock()
_MEMBERS = None


def _members():
    global _MEMBERS
    if _MEMBERS is not None:
        return _MEMBERS
    if os.path.exists(MEMBERS_PATH):
        try:
            with open(MEMBERS_PATH, encoding='utf-8') as fp:
                _MEMBERS = json.load(fp)
                return _MEMBERS
        except Exception:
            pass
    _MEMBERS = {'blocks': {}, 'codes': {}}
    return _MEMBERS


def meta():
    return {'ok': True, 'methods': METHODS, 'defaults': DEFAULTS, 'note': NOTE}


def _read_closes(csv_path, n=None):
    df = pd.read_csv(csv_path, usecols=['timestamps', 'close', 'pct_chg'])
    df = df.dropna(subset=['close'])
    df = df[df['close'] > 0]
    if n:
        df = df.tail(n)
    return df


def template(code, window):
    """按源码取最近 window 根收盘价做模板（无需去K线框选，便于独立使用与测试）。"""
    code = (normalize_codes([code]) or [''])[0]
    if not code:
        raise ValueError('未解析到有效的 6 位股票代码')
    try:
        window = int(window or DEFAULTS['window'])
    except (TypeError, ValueError):
        raise ValueError('窗口必须是整数')
    if not 3 <= window <= 250:
        raise ValueError('窗口必须在 3~250 之间')
    local = {s[0]: s for s in _enumerate_daily()}
    if code not in local:
        raise FileNotFoundError('本地无该个股日线: %s' % code)
    _, name, path = local[code]
    df = _read_closes(path, window)
    if len(df) < window:
        raise ValueError('该个股历史不足 %d 根（实际 %d 根）' % (window, len(df)))
    closes = [round(float(v), 3) for v in df['close'].values]
    dates = [str(v)[:10] for v in df['timestamps'].values]
    return {'ok': True, 'code': code, 'name': name, 'window': window,
            'closes': closes, 'dates': dates, 'from': dates[0], 'to': dates[-1]}


def _norm(arr):
    a = np.asarray(arr, dtype=float)
    if a[0] <= 0:
        return None
    return a / a[0]


def _dtw(a, b):
    n, m = len(a), len(b)
    cost = np.abs(a[:, None] - b[None, :])
    D = np.full((n + 1, m + 1), np.inf)
    D[0, 0] = 0.0
    for i in range(1, n + 1):
        Di, Dp = D[i], D[i - 1]
        ci = cost[i - 1]
        for j in range(1, m + 1):
            Di[j] = ci[j - 1] + min(Dp[j], Di[j - 1], Dp[j - 1])
    return float(D[n, m] / n)


def _score(t_norm, c_norm, method):
    if method == 'corr':
        if np.std(t_norm) == 0 or np.std(c_norm) == 0:
            return None
        v = float(np.corrcoef(t_norm, c_norm)[0, 1])
        return None if np.isnan(v) else round(v, 4)
    if method == 'euclid':
        return round(float(np.sqrt(np.mean((t_norm - c_norm) ** 2))), 4)
    if method == 'dtw':
        return round(_dtw(t_norm, c_norm), 4)
    return None


def _compute_one(code, name, csv_path, t_norm, n, method, source_blocks, codes_map):
    try:
        df = _read_closes(csv_path, n)
        if len(df) < n:
            return None
        c = df['close'].values.astype(float)
        c_norm = _norm(c)
        if c_norm is None:
            return None
        score = _score(t_norm, c_norm, method)
        if score is None:
            return None
        last = df.iloc[-1]
        shared = []
        if source_blocks:
            mine = codes_map.get(code) or []
            shared = [b for b in mine if b in source_blocks]
        return {
            'code': code, 'name': name,
            'close': round(float(c[-1]), 2),
            'pct': round(float(last['pct_chg']), 2) if pd.notna(last['pct_chg']) else None,
            'date': str(last['timestamps'])[:10],
            'score': score,
            'shared_count': len(shared),
            'shared_blocks': shared[:8],
        }
    except Exception:
        return None


def start(payload):
    if STATE['running']:
        raise Busy('形态选股正在进行中，请等待完成')
    raw = payload.get('template')
    if not isinstance(raw, (list, tuple)) or len(raw) < 3:
        raise ValueError('模板至少需要 3 个收盘价点')
    try:
        tpl = [float(v) for v in raw]
    except (TypeError, ValueError):
        raise ValueError('模板必须是数值序列')
    if any(v <= 0 for v in tpl):
        raise ValueError('模板收盘价必须均为正数')
    n = len(tpl)
    if n > 250:
        raise ValueError('模板长度不能超过 250')
    t_norm = _norm(tpl)
    if t_norm is None:
        raise ValueError('模板首点必须为正数')

    method = str(payload.get('method') or DEFAULTS['method'])
    if method not in METHOD_BY_ID:
        raise ValueError('未知相似度口径: %s' % method)
    try:
        top = int(payload.get('top') or DEFAULTS['top'])
    except (TypeError, ValueError):
        raise ValueError('排名数量必须是整数')
    if not 1 <= top <= 500:
        raise ValueError('排名数量必须在 1~500 之间')

    source_code = (normalize_codes([payload.get('source_code')]) or [''])[0]
    only_shared = bool(payload.get('only_shared_blocks'))
    code_list = normalize_codes(payload.get('codes'))
    bm = _members()
    codes_map = bm.get('codes') or {}
    blocks_map = bm.get('blocks') or {}
    total_codes = len(codes_map) or 1
    broad = {k for k, v in blocks_map.items() if len(v) >= BROAD_FRACTION * total_codes}
    source_blocks = (set(codes_map.get(source_code) or []) - broad) if source_code else set()
    if only_shared and not source_blocks:
        raise ValueError('「仅共有板块」需要模板源股代码（source_code），且源股需有非全市场板块')

    def work():
        _start(STATE)
        try:
            local = {s[0]: s for s in _enumerate_daily()}
            if code_list:
                picked = [local[c] for c in code_list if c in local]
                missing = [c for c in code_list if c not in local]
            else:
                picked = [local[c] for c in sorted(local)]
                missing = []
            if only_shared:
                picked = [it for it in picked if set(codes_map.get(it[0]) or []) & source_blocks]
            STATE['total'] = len(picked)
            rows, done = [], 0
            with ThreadPoolExecutor(max_workers=min(8, max(1, len(picked)))) as ex:
                futs = [ex.submit(_compute_one, it[0], it[1], it[2], t_norm, n,
                                  method, source_blocks, codes_map) for it in picked]
                for fut in as_completed(futs):
                    done += 1
                    STATE['done'] = done
                    try:
                        row = fut.result()
                        if row:
                            rows.append(row)
                    except Exception:
                        pass
            reverse = (method == 'corr')
            rows.sort(key=lambda r: r['code'])
            rows.sort(key=lambda r: r['score'], reverse=reverse)
            rows = rows[:top]
            now = datetime.now()
            data_date = max((str(r.get('date') or '') for r in rows), default='')
            STATE['results'] = {
                'method': {k: METHOD_BY_ID[method][k] for k in ('id', 'name', 'desc')},
                'top': top,
                'window': n,
                'template': [round(v, 3) for v in tpl],
                'source_code': source_code or None,
                'source_name': (local.get(source_code) or (None, None, None))[1] if source_code else None,
                'only_shared_blocks': only_shared,
                'source_blocks': sorted(source_blocks)[:20],
                'data_date': data_date,
                'scan_date': now.strftime('%Y-%m-%d'),
                'scan_time': now.strftime('%H:%M:%S'),
                'total_stocks': len(picked),
                'scanned': done,
                'matched_count': len(rows),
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
    scope = ('指定 %d 只' % len(code_list)) if code_list else ('仅共有板块' if only_shared else '全市场')
    return {'ok': True, 'msg': '形态选股已启动（%s，%s，模板%d根）' % (scope, METHOD_BY_ID[method]['name'], n)}


def _save(data):
    try:
        os.makedirs(RESULT_ROOT, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        payload = json.dumps(data, ensure_ascii=False)
        with open(os.path.join(RESULT_ROOT, 'pattern_%s.json' % stamp), 'w', encoding='utf-8') as fp:
            fp.write(payload)
        with open(os.path.join(RESULT_ROOT, 'latest.json'), 'w', encoding='utf-8') as fp:
            fp.write(payload)
    except Exception:
        pass


def _disk():
    path = os.path.join(RESULT_ROOT, 'latest.json')
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return None


def _last_payload():
    """用上一次的参数（模板/口径/源股）重组一份请求，供自动追平重算。"""
    d = _disk() or {}
    tpl = d.get('template') or []
    if not isinstance(tpl, list) or len(tpl) < 3:
        return None
    method = ((d.get('method') or {}).get('id') or DEFAULTS['method'])
    return {
        'template': tpl,
        'method': method if method in METHOD_BY_ID else DEFAULTS['method'],
        'top': d.get('top') or DEFAULTS['top'],
        'source_code': d.get('source_code'),
        'only_shared_blocks': bool(d.get('only_shared_blocks')),
    }


def refresh():
    """按上次模板重算一次（前端发现结果落后时的自动追平）。"""
    if STATE['running']:
        raise Busy('形态选股正在进行中，请等待完成')
    payload = _last_payload()
    if not payload:
        return {'ok': False, 'msg': '还没有历史模板，无法自动追平'}
    start(payload)
    return {'ok': True, 'msg': '已按上次模板（%d 根）重算' % len(payload['template'])}


def refresh_sync(timeout=1800):
    """同步重算上次模板：日更末尾调用，等算完再返回（失败不影响主流程）。"""
    payload = _last_payload()
    if not payload:
        return {'ok': False, 'msg': '还没有历史模板'}
    if STATE['running']:
        return {'ok': False, 'msg': '正在计算中，跳过'}
    start(payload)
    deadline = time.time() + timeout
    while STATE['running'] and time.time() < deadline:
        time.sleep(0.5)
    data = STATE['results'] or {}
    return {'ok': not STATE['error'], 'data_date': data.get('data_date'),
            'matched': data.get('matched_count'), 'elapsed_seconds': data.get('elapsed_seconds'),
            'error': STATE['error']}


def results():
    data = STATE['results']
    info = fresh_info((data or {}).get('data_date'))
    if data and info['stale']:
        # 日线已更新：内存里的旧结果作废，改读磁盘（磁盘也旧就如实标 stale 让前端重算）
        data = None
    if not data:
        data = _disk()
        info = fresh_info((data or {}).get('data_date'))
    if not data:
        raise FileNotFoundError('暂无结果，请先执行形态选股')
    return {'ok': True, **data, **info}
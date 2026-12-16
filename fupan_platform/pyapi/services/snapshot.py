# -*- coding: utf-8 -*-
"""策略选股 · 历史面板切片服务。

数据源是 `jrsds_xuangu/panel/`（由 jrsds_build_panel.py 生成的按月分区 parquet），
按日期切出一整张截面，字段名与前端 `fields.js` 的 id 一一对应。

对外三件事：
  meta()          可用日期清单（下拉框用）
  day(date)       某一天的截面（与旧 snapshot.js 结构完全一致）
  panel_frame()   给定月份的分区 DataFrame（带 LRU，供其他模块复用）
"""
import glob
import gzip
import json
import math
import os
import threading
import time

import pandas as pd

PANEL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'jrsds_xuangu', 'panel')
PANEL_DIR = os.path.abspath(PANEL_DIR)

# 布尔字段一律输出 1/0（不是 true/false）：
# lists.html 的打分用 `v[x] === 1` 严格比较，index.html 的筛选用 `v > 0`，两边都得成立。
BOOL_COLS = [
    'is_limit_up', 'is_limit_down', 'is_ex_dividend',
    'sig_macd_gold', 'sig_macd_dead', 'sig_macd_gold_above0', 'sig_macd_gold_below0',
    'sig_macd_above0', 'sig_macd_below0', 'sig_macd_bar_up',
    'sig_kdj_gold', 'sig_kdj_dead', 'sig_kdj_oversold', 'sig_kdj_overbought',
    'sig_ma_bull', 'sig_ma_bear',
    'sig_cross_ma5', 'sig_cross_ma10', 'sig_cross_ma20', 'sig_cross_ma60',
    'sig_break_ma5', 'sig_break_ma10', 'sig_break_ma20', 'sig_break_ma60',
    'sig_high20', 'sig_high60', 'sig_low20', 'sig_low60',
    'sig_vol_surge', 'sig_vol_shrink', 'sig_rsi_oversold', 'sig_rsi_overbought',
    'sig_boll_up', 'sig_boll_down',
    'bb_bull', 'gs_zone', 'radar_bull', 'trend_pos_ok', 'org_active',
]

# 「策略选股」页预设公式前两项（与 index.html 的 PRESETS、autosel/formulas.py 同口径）
PRESET_MAIN = '主信号 · 防过热+加速'
PRESET_FIVE = '五项共振选股'

_lock = threading.Lock()
META = None
_META_SIG = None                       # 生成 META 时两个 meta 文件的签名
_MONTH = {'ym': None, 'sig': None, 'df': None}   # 只留最近一个月，约 100MB
_DAYS = {}                             # date -> gzip bytes（单日约 3.4MB）
_DAYS_ORDER = []
DAY_CACHE_MAX = 6
_PRESET_CACHE = {}                     # (date, month_sig) -> preset_hits 结果
PRESET_CACHE_MAX = 8
_ROW_CACHE = {}                        # (date, code) -> stock_row 结果（不缓存 None 之外的键）
ROW_CACHE_MAX = 64


def _sig(path):
    """文件的 (mtime, size) 签名；不存在返回 None。用于判断缓存是否还新鲜。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (int(st.st_mtime), st.st_size)


def _month_sig(ym):
    """某月分区全量 part 的签名：任一 part 被重写（--append/redo）都会变。"""
    files = sorted(glob.glob(os.path.join(PANEL_DIR, 'ym=%s' % ym, 'part-*.parquet')))
    return tuple((os.path.basename(p),) + _sig(p) for p in files)


def _norm(date):
    """'20261026' / '2026-10-26' / '2026/10/26' → '2026-10-26'。"""
    s = ''.join(ch for ch in str(date or '') if ch.isdigit())
    if len(s) == 8:
        return '%s-%s-%s' % (s[:4], s[4:6], s[6:8])
    return ''


def meta(force=False):
    """面板元信息；面板不存在时返回 {'ok': False}。

    _meta.json 或 series_meta.json 一变就重读（原来只在进程内缓存一次，
    面板每天 append 之后必须重启 pyapi 才看得见新日期）。
    """
    global META, _META_SIG
    p = os.path.join(PANEL_DIR, '_meta.json')
    sm = os.path.join(PANEL_DIR, 'series_meta.json')
    sig = (_sig(p), _sig(sm))
    if META is not None and not force and sig == _META_SIG:
        return META
    _META_SIG = sig
    if not os.path.exists(p):
        META = {'ok': False, 'error': '面板未构建：python jrsds_build_panel.py'}
        return META
    with open(p, encoding='utf-8') as f:
        m = json.load(f)
    m['ok'] = True
    # 交易日历以 panel/_meta.json 的 all_dates 为底（构建面板时记录的全量日期），
    # series_meta.json 只做并集兜底。
    # 原来这里是「series_meta 有就整体覆盖」，而 series_meta 由 jrsds_build_series.py
    # 单独生成、不跟每日更新走，结果面板已经有 10-30 了、可选日期却卡在 10-27。
    dates = m.get('all_dates') or m.get('dates') or []
    if os.path.exists(sm):
        try:
            with open(sm, encoding='utf-8') as f:
                s = json.load(f)
            if s.get('dates'):
                dates = sorted(set(dates) | set(s['dates']))
        except Exception:
            pass
    available_months = {
        os.path.basename(os.path.dirname(p))[3:]
        for p in glob.glob(os.path.join(PANEL_DIR, 'ym=*', 'part-*.parquet'))
    }
    dates = [d for d in dates if d[:7] in available_months]
    m['dates'] = dates
    m['days'] = len(dates)
    m['fields'] = len(m.get('fields') or [])
    if dates:
        m['first_date'] = dates[0]
        m['last_date'] = dates[-1]
    else:
        m['first_date'] = None
        m['last_date'] = None
    META = m
    return META


def _month_frame(ym):
    """取某月分区（多 part 合并），LRU 只留一个月。

    分区文件一旦被重写（panel --append 会重写当月 part），签名变化即重新读取，
    并顺手清掉 _DAYS —— 单日 gzip 是从这个 DataFrame 切出来的，会跟着过期。
    """
    sig = _month_sig(ym)
    if _MONTH['ym'] == ym and _MONTH['sig'] == sig:
        return _MONTH['df']
    if not sig:
        return None
    files = [os.path.join(PANEL_DIR, 'ym=%s' % ym, s[0]) for s in sig]
    df = pd.concat([pd.read_parquet(p) for p in files], ignore_index=True)
    with _lock:
        _MONTH['ym'] = ym
        _MONTH['sig'] = sig
        _MONTH['df'] = df
        _DAYS.clear()
        del _DAYS_ORDER[:]
        _ROW_CACHE.clear()
    return df


def day(date, use_cache=True):
    """某一天的截面。返回 {'ok':True,'date':...,'count':N,'rows':[...]}。

    rows 的元素形如 {'code','name','date','v':{字段:值}}，
    与旧 snapshot.js 完全同构，前端可以直接替换 SNAPSHOT。
    """
    d = _norm(date)
    m = meta()
    if not m.get('ok'):
        return m
    if not d:
        d = m.get('last_date')
    if d not in (m.get('dates') or []):
        return {'ok': False, 'error': '面板里没有这一天：%s' % (date or '')}

    with _lock:
        if use_cache and d in _DAYS:
            return {'ok': True, 'cached': True, 'payload': _DAYS[d]}

    df = _month_frame(d[:7])
    if df is None:
        return {'ok': False, 'error': '缺少分区：ym=%s' % d[:7]}
    # dt = 截面日期（停牌股也在，date 列标记它真实的最后交易日）
    key = 'dt' if 'dt' in df.columns else 'date'
    sub = df[df[key] == d]
    if sub.empty:
        return {'ok': False, 'error': '该日无数据：%s' % d}

    drop = {'code', 'name', 'date'}
    sub = sub.drop(columns=[c for c in sub.columns if c in drop])
    for c in BOOL_COLS:
        if c in sub.columns:
            sub[c] = sub[c].astype('float64')   # bool → 1.0/0.0（object 转换后是 Python float）
    sub = sub.astype(object).where(pd.notna(sub), None)
    records = sub.to_dict('records')

    base = df.loc[sub.index, ['code', 'name', 'date']]
    codes = base['code'].tolist()
    names = base['name'].tolist()
    dates = base['date'].tolist()
    rows = []
    for i, rec in enumerate(records):
        v = {k: val for k, val in rec.items() if val is not None}
        rows.append({'code': codes[i], 'name': names[i], 'date': dates[i], 'v': v})

    payload = {
        'date': d,
        'count': len(rows),
        'stocks': m.get('stocks'),
        'rows': rows,
    }
    blob = gzip.compress(json.dumps(payload, ensure_ascii=False,
                                    separators=(',', ':')).encode('utf-8'), 5)

    with _lock:
        _DAYS[d] = blob
        _DAYS_ORDER.append(d)
        while len(_DAYS_ORDER) > DAY_CACHE_MAX:
            old = _DAYS_ORDER.pop(0)
            _DAYS.pop(old, None)
    return {'ok': True, 'cached': False, 'payload': blob}


def preset_hits(date):
    """按「策略选股」页预设公式前两项给某日全市场打标（供自动选股旧结果补算）。

    条件与 jrsds_xuangu/index.html 的 PRESETS、autosel/formulas.py 逐条一致：
      五项共振选股：bb_bull=1 & gs_zone=1 & radar_bull=1 & trend_pos_ok=1 & org_active=1
      主信号 · 防过热+加速：bb_gap<15 & gs_gap<10 & radar_gap>100
    返回 {'ok': True, 'date', 'market': {公式名: 只数}, 'by_code': {code: [公式名...]}}。
    """
    d = _norm(date)
    if not d:
        return {'ok': False, 'error': '日期为空'}
    sig = _month_sig(d[:7])
    if not sig:
        return {'ok': False, 'error': '缺少分区：ym=%s' % d[:7]}
    key = (d, sig)
    with _lock:
        if key in _PRESET_CACHE:
            return _PRESET_CACHE[key]
    df = _month_frame(d[:7])
    if df is None:
        return {'ok': False, 'error': '缺少分区：ym=%s' % d[:7]}
    dkey = 'dt' if 'dt' in df.columns else 'date'
    sub = df[df[dkey] == d]
    if sub.empty:
        return {'ok': False, 'error': '该日无数据：%s' % d}

    def col(name):
        if name not in sub.columns:
            return pd.Series(float('nan'), index=sub.index)
        return pd.to_numeric(sub[name], errors='coerce')

    five = ((col('bb_bull') == 1) & (col('gs_zone') == 1) & (col('radar_bull') == 1)
            & (col('trend_pos_ok') == 1) & (col('org_active') == 1))
    main = (col('bb_gap') < 15) & (col('gs_gap') < 10) & (col('radar_gap') > 100)

    by_code = {}
    for i, code in enumerate(sub['code'].astype(str).tolist()):
        hits = []
        if bool(main.iloc[i]):
            hits.append(PRESET_MAIN)
        if bool(five.iloc[i]):
            hits.append(PRESET_FIVE)
        if hits:
            by_code[code] = hits
    result = {
        'ok': True,
        'date': d,
        'market': {PRESET_MAIN: int(main.sum()), PRESET_FIVE: int(five.sum())},
        'by_code': by_code,
    }
    with _lock:
        _PRESET_CACHE[key] = result
        while len(_PRESET_CACHE) > PRESET_CACHE_MAX:
            _PRESET_CACHE.pop(next(iter(_PRESET_CACHE)))
    return result


def _clean_val(v):
    """numpy 标量 / NaN 归一化成 JSON 友好的 Python 值；NaN 返回 None。"""
    if v is None:
        return None
    if hasattr(v, 'item'):
        try:
            v = v.item()
        except Exception:
            pass
    if isinstance(v, float) and math.isnan(v):
        return None
    if not isinstance(v, (int, float, str, bool)):
        try:
            if pd.isna(v):
                return None
            return float(v)
        except (TypeError, ValueError):
            return None
    return v


def stock_row(date, code):
    """某只股票在某日面板截面的一行（字段名与 day() 的 v 一致，bool→1/0，NaN 省略）。

    单股分析只取一行字段，不经过 day() 的整日 gzip 序列化（约 8MB）。
    面板不存在 / 该日无截面 / 该股不在该日 时返回 None。
    """
    d = _norm(date)
    code = str(code or '').strip()
    if not d or len(code) != 6:
        return None
    m = meta()
    if not m.get('ok') or d not in (m.get('dates') or []):
        return None
    key = (d, code)
    with _lock:
        if key in _ROW_CACHE:
            return _ROW_CACHE[key]
    df = _month_frame(d[:7])
    if df is None:
        return None
    dkey = 'dt' if 'dt' in df.columns else 'date'
    sub = df[(df[dkey] == d) & (df['code'].astype(str) == code)]
    row = None
    if not sub.empty:
        rec = sub.iloc[0].to_dict()
        for k in ('code', 'name', 'date', 'dt'):
            rec.pop(k, None)
        out = {}
        for k, v in rec.items():
            if k in BOOL_COLS:
                try:
                    fv = float(v)
                    out[k] = None if math.isnan(fv) else (1 if fv != 0 else 0)
                except (TypeError, ValueError):
                    out[k] = 1 if v else 0
                continue
            cv = _clean_val(v)
            if cv is not None:
                out[k] = cv
        out = {k: v for k, v in out.items() if v is not None}
        row = out
    with _lock:
        _ROW_CACHE[key] = row
        while len(_ROW_CACHE) > ROW_CACHE_MAX:
            _ROW_CACHE.pop(next(iter(_ROW_CACHE)))
    return row


def pick_rows(date, cols, codes=None):
    """某日截面按指定列取多只股票（{code: {col: val}}），供板块同侪统计。

    codes 为 None 取全市场（谨慎：全市场约 5700 行 × 少量列仍很轻）；
    面板缺失或无该日时返回 {}。
    """
    d = _norm(date)
    if not d:
        return {}
    m = meta()
    if not m.get('ok') or d not in (m.get('dates') or []):
        return {}
    df = _month_frame(d[:7])
    if df is None:
        return {}
    dkey = 'dt' if 'dt' in df.columns else 'date'
    sub = df[df[dkey] == d]
    if sub.empty:
        return {}
    if codes is not None:
        wanted = {str(c) for c in codes}
        sub = sub[sub['code'].astype(str).isin(wanted)]
    keep = [c for c in cols if c in sub.columns]
    if 'code' not in sub.columns:
        return {}
    out = {}
    for rec in sub[['code'] + keep].to_dict('records'):
        code = str(rec.pop('code'))
        out[code] = {k: _clean_val(v) for k, v in rec.items() if _clean_val(v) is not None}
    return out


def limit_up_codes(date):
    """某日面板截面里 is_limit_up=1 的股票代码集合。"""
    d = _norm(date)
    m = meta()
    if not d or not m.get('ok') or d not in (m.get('dates') or []):
        return set()
    df = _month_frame(d[:7])
    if df is None or 'is_limit_up' not in df.columns:
        return set()
    dkey = 'dt' if 'dt' in df.columns else 'date'
    sub = df[df[dkey] == d]
    if sub.empty:
        return set()
    vals = pd.to_numeric(sub['is_limit_up'], errors='coerce')
    return set(sub.loc[vals == 1, 'code'].astype(str).tolist())

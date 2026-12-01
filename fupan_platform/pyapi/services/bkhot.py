# -*- coding: utf-8 -*-
"""板块热度：按板块成分聚合个股资金流与涨跌幅。

资金流使用 tushare moneyflow 全市场个股主力净流入，按逐笔成交金额分类估算。
板块成分来自 jrsds_xuangu/block_members.json；板块主力净流入为成分股求和，
板块涨跌幅为成分股等权均值；净占比为主力净流入合计除以成交额合计。

形态：同步 + 缓存；结果按 (date, period) 缓存，快照刷新后自动失效。
"""
import glob
import json
import os
import re
import threading

import pandas as pd

MF_ROOT = os.path.join(os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data'))), 'moneyflow')
BM_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'jrsds_xuangu', 'block_members.json'))

# 宽基/全市场板块阈值：成分股≥此数视为宽基（同花顺全A/融资融券/沪深300/大盘股等），
# 默认从「热点」排名中隐藏（可前端开关显示），避免按资金Σ排序时全市场桶恒居首。
BROAD_MIN = 1000

# 统计/指数/事件类「伪板块」黑名单：预增/昨日/前十/成份股/百元股/高ROE/创历史新高/
# 股东户数/涨停/龙虎/回购增持等桶不是真实行业/概念，默认不进入热度评测（可开关显示）。
# 不匹配真实行业指数（如「计算机通信和其他电子设备制造业指数」），宽基指数名单独列出。
META_PAT = re.compile(
    r'预增|预亏|预盈|预告|业绩预'
    r'|昨日|前十|前二十|前五十'
    r'|成份股|成分股|样本股'
    r'|百元股|一元股|高价股|低价股'
    r'|高市净|低市净|高ROE|低ROE|高市盈|低市盈|破净|市盈率|市净率'
    r'|创历史新高|创历史新低|历史新高|历史新低'
    r'|股东户数'
    r'|大盘股|中盘股|小盘股|微盘股'
    r'|热股|精选|强势股|弱势股|妖股'
    r'|回购|再贷款|增持|减持|解禁|分红|送转|配股|转债|可转债|新股|次新'
    r'|ST板块|ST股|风险警示'
    r'|涨停|炸板|连板|跌停|龙虎'
    r'|换手|振幅|量比|放量|缩量'
    r'|金叉|死叉|多头排列|空头排列|突破|均线'
    r'|机构调研|调研'
    r'|中证\d|上证\d|深证\d|沪深300|上证指数|深证成指|创业板指|科创50|北证50|同花顺全A|同花顺.*指数|全A'
)

PERIODS = ('day', 'd5', 'd10')
PERIOD_NAMES = {'day': '当日', 'd5': '5日', 'd10': '10日'}
# 各档 → 通用列名（mn=主力净流入元, pc=涨跌幅%, mp=个股净占比%, amt=成交额元）
PERIOD_COLS = {
    'day': {'mn': 'main_net', 'pc': 'pct', 'mp': 'main_pct', 'amt': 'amount',
            'super': 'super_net', 'large': 'large_net', 'mid': 'mid_net', 'small': 'small_net'},
    'd5': {'mn': 'main_net5', 'pc': 'pct5', 'mp': 'main_pct5',
           'super': 'super_net5', 'large': 'large_net5', 'mid': 'mid_net5', 'small': 'small_net5'},
    'd10': {'mn': 'main_net10', 'pc': 'pct10', 'mp': 'main_pct10',
            'super': 'super_net10', 'large': 'large_net10', 'mid': 'mid_net10', 'small': 'small_net10'},
}
SORTS = ('main_net', 'pct', 'main_pct', 'amount')
SORT_NAMES = {'main_net': '主力净流入', 'pct': '涨跌幅', 'main_pct': '净占比', 'amount': '成交额'}

NOTE = ('板块热度按成分股聚合资金流与涨跌幅。'
        '资金流取 tushare moneyflow 全市场个股主力净流入（东财源，超大单+大单，按逐笔成交金额分类估算，非交易所L2逐笔BBD）；'
        '板块成分取同花顺概念/行业板块（block_members.json）。'
        '板块主力净流入=Σ成分股；板块涨跌幅=成分股等权均值（非市值加权、非板块指数）；'
        '净占比=Σ主力净流入/Σ成交额（当日精确，5/10日为真实近5/10交易日求和，非反推）。'
        '默认隐藏宽基/全市场板块（成分股≥%d，如全A/融资融券），可开关显示。'
        '默认剔除统计/指数/事件类伪板块（预增/昨日/前十/成份股/百元股/高ROE/创历史新高/股东户数/涨停/龙虎/回购增持等），'
        '仅保留真实行业/概念板块（含行业指数），可开关显示。'
        '数据快照存 数据目录/moneyflow/，用 fetch_moneyflow_tushare.py 更新。' % BROAD_MIN)

_lock = threading.Lock()
_MF = None          # (mtime, date, df indexed by code)
_BM = None          # (mtime, blocks dict, pairs DataFrame[block,code])
_AGG = {}           # (date, period) -> merged DataFrame[block,code,name,mn,pc,mp,amt,...]
_RANK = {}          # (date, period) -> sector metrics DataFrame
CACHE_MAX = 12


# ---------- 数据加载 ----------

def _mf_latest():
    """最新资金流快照路径：优先 latest.json，否则 glob 取最大日期。"""
    lj = os.path.join(MF_ROOT, 'latest.json')
    if os.path.exists(lj):
        try:
            with open(lj, encoding='utf-8') as fp:
                f = json.load(fp).get('file')
            if f:
                p = os.path.join(MF_ROOT, f)
                if os.path.exists(p):
                    return p
        except Exception:
            pass
    files = sorted(glob.glob(os.path.join(MF_ROOT, 'moneyflow_*.csv')))
    return files[-1] if files else None


def _load_mf():
    global _MF
    path = _mf_latest()
    if not path:
        raise FileNotFoundError('暂无资金流快照，请先运行 fetch_moneyflow_tushare.py 下载全市场资金流')
    mtime = os.path.getmtime(path)
    with _lock:
        if _MF and _MF[0] == mtime:
            return _MF[1], _MF[2]
    df = pd.read_csv(path, dtype={'code': str})
    df['code'] = df['code'].str.zfill(6)
    # 缺失名称读成 NaN，直接进 JSON 会输出非法的 NaN 令牌导致前端 JSON.parse 失败；填空串
    df['name'] = df['name'].fillna('')
    df = df.set_index('code')
    date = str(df['date'].iloc[0]) if 'date' in df.columns and len(df) else ''
    with _lock:
        _MF = (mtime, date, df)
    return date, df


def _load_bm():
    global _BM
    if not os.path.exists(BM_PATH):
        raise FileNotFoundError('板块成分文件缺失: %s' % BM_PATH)
    mtime = os.path.getmtime(BM_PATH)
    with _lock:
        if _BM and _BM[0] == mtime:
            return _BM[1], _BM[2]
    with open(BM_PATH, encoding='utf-8') as fp:
        d = json.load(fp)
    blocks = d.get('blocks') or {}
    rows = []
    for name, codes in blocks.items():
        for c in codes:
            rows.append((name, str(c).zfill(6)))
    pairs = pd.DataFrame(rows, columns=['block', 'code'])
    with _lock:
        _BM = (mtime, blocks, pairs)
    return blocks, pairs


def _fetched_at():
    p = os.path.join(MF_ROOT, 'meta.json')
    if os.path.exists(p):
        try:
            with open(p, encoding='utf-8') as fp:
                return json.load(fp).get('fetched_at')
        except Exception:
            pass
    return None


# ---------- 聚合 ----------

def _merged(period):
    """(板块, 个股) 长表 join 资金流，附通用列 mn/pc/mp/amt。按 (date,period) 缓存。"""
    date, mf = _load_mf()
    key = (date, period)
    with _lock:
        if key in _AGG:
            return _AGG[key]
    _, pairs = _load_bm()
    cols = PERIOD_COLS[period]
    use = ['name'] + [v for v in cols.values() if v in mf.columns]
    sub = mf[use].copy()
    ren = {v: k for k, v in cols.items() if v in sub.columns}
    sub = sub.rename(columns=ren)
    if 'amt' not in sub.columns:
        sub['amt'] = None
    m = pairs.join(sub, on='code', how='inner')  # 只保留快照中存在的成分股
    # 5/10 日成交额由真实区间净占比还原：amt = mn*100/mp（main_pct5/10=真实区间主力净额/真实区间成交额，
    # round-trip 精确；|mp|>=0.05 过滤极小净占比股，避免除零放大）
    if period != 'day':
        mp = pd.to_numeric(m['mp'], errors='coerce')
        mn = pd.to_numeric(m['mn'], errors='coerce')
        ok = mp.notna() & mn.notna() & (mp.abs() >= 0.05)
        derived = pd.Series([None] * len(m), index=m.index, dtype='float64')
        derived[ok] = mn[ok] * 100.0 / mp[ok]
        m['amt'] = derived
    for c in ('mn', 'pc', 'mp', 'amt', 'super', 'large', 'mid', 'small'):
        if c in m.columns:
            m[c] = pd.to_numeric(m[c], errors='coerce')
    with _lock:
        _AGG[key] = m
        while len(_AGG) > CACHE_MAX:
            _AGG.pop(next(iter(_AGG)))
    return m


def _sector_table(period):
    """板块级指标表。按 (date,period) 缓存。"""
    date, _ = _load_mf()
    key = (date, period)
    with _lock:
        if key in _RANK:
            return _RANK[key]
    m = _merged(period)
    blocks, _ = _load_bm()
    g = m.groupby('block', sort=False)
    agg = g.agg(
        n=('code', 'size'),
        mn_sum=('mn', 'sum'),
        pc_mean=('pc', 'mean'),
        amt_sum=('amt', 'sum'),
        up=('pc', lambda s: int((s > 0).sum())),
        down=('pc', lambda s: int((s < 0).sum())),
        flat=('pc', lambda s: int((s == 0).sum())),
    ).reset_index()
    # 领涨股（板块内涨跌幅最大者）
    lead = m.sort_values('pc', ascending=False).groupby('block', sort=False).head(1)
    lead = lead[['block', 'code', 'name', 'pc']].rename(
        columns={'code': 'lead_code', 'name': 'lead_name', 'pc': 'lead_pct'})
    agg = agg.merge(lead, on='block', how='left')
    agg['n_total'] = agg['block'].map(lambda b: len(blocks.get(b, [])))
    agg['main_net_yi'] = (agg['mn_sum'] / 1e8).round(4)
    agg['amount_yi'] = (agg['amt_sum'] / 1e8).round(4)
    agg['pct'] = agg['pc_mean'].round(2)
    agg['main_pct'] = (agg['mn_sum'] / agg['amt_sum'] * 100).where(agg['amt_sum'] > 0).round(2)
    agg['broad'] = agg['n_total'] >= BROAD_MIN
    agg['meta'] = (~agg['broad']) & agg['block'].map(lambda n: bool(META_PAT.search(n)))
    agg = agg.rename(columns={'block': 'name'})
    with _lock:
        _RANK[key] = agg
        while len(_RANK) > CACHE_MAX:
            _RANK.pop(next(iter(_RANK)))
    return agg


# ---------- 对外接口 ----------

def meta():
    date, mf = _load_mf()
    blocks, _ = _load_bm()
    return {
        'ok': True,
        'date': date,
        'fetched_at': _fetched_at(),
        'periods': [{'id': p, 'name': PERIOD_NAMES[p]} for p in PERIODS],
        'sorts': [{'id': s, 'name': SORT_NAMES[s]} for s in SORTS],
        'sector_count': len(blocks),
        'stock_count': int(len(mf)),
        'broad_min': BROAD_MIN,
        'note': NOTE,
    }


def _norm_period(p):
    p = str(p or 'day')
    if p not in PERIODS:
        raise ValueError('未知周期: %s（可选 day/d5/d10）' % p)
    return p


def _norm_sort(s):
    s = str(s or 'main_net')
    if s not in SORTS:
        raise ValueError('未知排序: %s（可选 main_net/pct/main_pct/amount）' % s)
    return s


def rank(period='day', sort='main_net', limit=100, include_broad=False, include_meta=False):
    period = _norm_period(period)
    sort = _norm_sort(sort)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        raise ValueError('limit 必须是整数')
    if not 1 <= limit <= 1212:
        raise ValueError('limit 必须在 1~1212 之间')
    date, _ = _load_mf()
    agg = _sector_table(period)
    if str(include_broad).lower() not in ('1', 'true', 'yes'):
        agg = agg[~agg['broad']]
    if str(include_meta).lower() not in ('1', 'true', 'yes'):
        agg = agg[~agg['meta']]
    col = {'main_net': 'main_net_yi', 'pct': 'pct', 'main_pct': 'main_pct', 'amount': 'amount_yi'}[sort]
    asc = sort in ('pct', 'main_pct', 'main_net', 'amount')  # 全部降序（热度高者在前）
    t = agg.sort_values(col, ascending=False, na_position='last').head(limit)
    items = []
    for r in t.itertuples(index=False):
        items.append({
            'name': r.name, 'n': int(r.n), 'n_total': int(r.n_total),
            'main_net_yi': _f(r.main_net_yi), 'amount_yi': _f(r.amount_yi),
            'pct': _f(r.pct), 'main_pct': _f(r.main_pct),
            'up': int(r.up), 'down': int(r.down), 'flat': int(r.flat),
            'lead_code': r.lead_code, 'lead_name': r.lead_name, 'lead_pct': _f(r.lead_pct),
            'broad': bool(r.broad), 'meta': bool(r.meta),
        })
    return {'ok': True, 'date': date, 'period': period, 'sort': sort,
            'count': len(items), 'total_sectors': int(len(agg)), 'items': items}


def detail(block, period='day', sort='main_net', limit=300):
    period = _norm_period(period)
    sort = _norm_sort(sort)
    block = str(block or '').strip()
    if not block:
        raise ValueError('缺少板块名 block')
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        raise ValueError('limit 必须是整数')
    if not 1 <= limit <= 6000:
        raise ValueError('limit 必须在 1~6000 之间')
    blocks, _ = _load_bm()
    if block not in blocks:
        raise FileNotFoundError('未知板块: %s' % block)
    date, mf = _load_mf()
    m = _merged(period)
    sub = m[m['block'] == block].copy()
    col = {'main_net': 'mn', 'pct': 'pc', 'main_pct': 'mp', 'amount': 'amt'}[sort]
    sub = sub.sort_values(col, ascending=False, na_position='last').head(limit)
    items = []
    for r in sub.itertuples(index=False):
        close = None
        if r.code in mf.index:
            close = _f(mf.at[r.code, 'close']) if 'close' in mf.columns else None
        items.append({
            'code': r.code, 'name': r.name, 'close': close,
            'pct': _f(r.pc), 'main_net_yi': _f(r.mn / 1e8 if pd.notna(r.mn) else None),
            'main_pct': _f(r.mp), 'amount_yi': _f(r.amt / 1e8 if pd.notna(r.amt) else None),
            'super_yi': _f(r.super / 1e8 if pd.notna(r.super) else None),
            'large_yi': _f(r.large / 1e8 if pd.notna(r.large) else None),
            'mid_yi': _f(r.mid / 1e8 if pd.notna(r.mid) else None),
            'small_yi': _f(r.small / 1e8 if pd.notna(r.small) else None),
        })
    n_total = len(blocks.get(block, []))
    return {'ok': True, 'date': date, 'period': period, 'sort': sort, 'block': block,
            'n_matched': int(len(m[m['block'] == block])), 'n_total': n_total,
            'count': len(items), 'items': items}


def _f(v):
    try:
        if v is None or pd.isna(v):
            return None
        return round(float(v), 4)
    except (TypeError, ValueError):
        return None
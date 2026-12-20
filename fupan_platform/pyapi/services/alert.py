# -*- coding: utf-8 -*-
"""预警中心：技术面、盘中、龙虎榜、评级、公告与调研事件。

接口支持配置增删改查、结果列表、计数、未读数、标记已读、移除和启停；
前端通过轮询进度与未读徽章更新状态。

触发源全部来自本地真实数据或公开端点抓取后落盘的快照。
配置与结果存于 数据目录/alert_center/。
"""
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pandas as pd

from . import alert_data, techsel
from .scan import Busy, _enumerate_daily, _finish, _new_state, _start, normalize_codes, progress

DATA_BASE = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))
DATA_ROOT = os.path.join(DATA_BASE, 'stock_data')
MINUTE_ROOT = DATA_BASE
CENTER_DIR = os.path.join(DATA_BASE, 'alert_center')
CONFIGS_PATH = os.path.join(CENTER_DIR, 'configs.json')
RESULTS_PATH = os.path.join(CENTER_DIR, 'results.json')
MEMBERS_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'jrsds_xuangu', 'block_members.json'))
RESULT_CAP = 20000

STATE = _new_state()
FETCH_STATE = _new_state()
_lock = threading.Lock()
_members_cache = None

TYPES = [
    {'id': 'tech', 'name': '技术面预警', 'source': 'local',
     'desc': '复用技术面条件库（A4 24条 + A5 一键选股），对最新一根日线判定。触发源=本地日线扫描。'},
    {'id': 'intraday', 'name': '盘中异动预警', 'source': 'local',
     'desc': '对本地历史分钟线（1min/5min）最新交易日回放判定涨幅/跌幅/放量/价格突破。非实时（无 live 推送通道）。'},
    {'id': 'lhb', 'name': '龙虎榜席位预警', 'source': 'fetch',
     'desc': '机构专用席位买入 / 知名游资席位上榜 / 龙虎榜净买额阈值。数据=Tushare 龙虎榜 top_list/top_inst（失败回退东财）。'},
    {'id': 'rating', 'name': '机构评级预警', 'source': 'fetch',
     'desc': '机构研报评级为买入/增持等。数据=东财研报评级市场级流（抓取快照）。'},
    {'id': 'news', 'name': '公告消息面预警', 'source': 'fetch',
     'desc': '公告标题命中原文事件（增持/减持/重组/回购/重大合同/补贴/高管变更等）。数据=巨潮公告（抓取快照）。'},
    {'id': 'survey', 'name': '机构调研预警', 'source': 'fetch',
     'desc': '机构扎堆调研（家数阈值）/ 私募调研 / 任意机构调研。数据=东财机构调研事件流（抓取快照）。'},
    {'id': 'unlock', 'name': '限售解禁预警', 'source': 'fetch',
     'desc': '未来 N 天内限售解禁且解禁股占总股本 ≥ 阈值。数据=Tushare share_float（抓取快照）。'},
    {'id': 'repurchase', 'name': '股份回购预警', 'source': 'fetch',
     'desc': '回购预案/进展/完成公告，按回购金额阈值筛选。数据=Tushare repurchase（抓取快照）。'},
    {'id': 'holder_trade', 'name': '股东增减持预警', 'source': 'fetch',
     'desc': '股东/高管增持或减持公告，按变动比例阈值筛选。数据=Tushare stk_holdertrade（抓取快照）。'},
]
TYPE_BY_ID = {t['id']: t for t in TYPES}

INTRADAY_METRICS = [
    {'id': 'pct_up', 'name': '当日涨幅≥', 'unit': '%', 'desc': '最新收盘相对当日首根开盘的累计涨幅 ≥ 阈值。'},
    {'id': 'pct_down', 'name': '当日跌幅≥', 'unit': '%', 'desc': '最新收盘相对当日首根开盘的累计跌幅 ≥ 阈值（取绝对值）。'},
    {'id': 'vol_surge', 'name': '放量≥', 'unit': '倍', 'desc': '最新一根成交量 ≥ 阈值 × 前5根均量。'},
    {'id': 'price_above', 'name': '价格上破', 'unit': '元', 'desc': '最新收盘 ≥ 阈值（绝对价）。'},
    {'id': 'price_below', 'name': '价格下破', 'unit': '元', 'desc': '最新收盘 ≤ 阈值（绝对价）。'},
]
LHB_MODES = [
    {'id': 'inst_buy', 'name': '机构买入', 'desc': '席位明细含机构专用（OPERATEDEPT_CODE=0）且机构净买入>0。'},
    {'id': 'famous', 'name': '知名游资席位', 'desc': '买卖席位命中10个知名游资营业部（地名短语匹配）。'},
    {'id': 'net_buy', 'name': '净买额≥', 'desc': '龙虎榜净买入额 ≥ 阈值（万元）。'},
]
SURVEY_MODES = [
    {'id': 'cluster', 'name': '机构扎堆调研', 'desc': '单次调研机构家数 ≥ 阈值。'},
    {'id': 'private', 'name': '私募调研', 'desc': '调研机构类型含「私募」。'},
    {'id': 'any', 'name': '任意机构调研', 'desc': '窗口内出现机构调研事件。'},
]
REPURCHASE_MODES = [
    {'id': 'plan', 'name': '回购预案', 'desc': '公告进度为预案（含董事会预案）。'},
    {'id': 'progress', 'name': '回购进展', 'desc': '公告进度为实施/股东大会通过。'},
    {'id': 'done', 'name': '回购完成', 'desc': '公告进度为完成。'},
    {'id': 'any', 'name': '任意回购公告', 'desc': '窗口内任意进度公告。'},
]
HOLDERTRADE_MODES = [
    {'id': 'increase', 'name': '股东增持', 'desc': 'in_de=IN（增持）。'},
    {'id': 'decrease', 'name': '股东减持', 'desc': 'in_de=DE（减持）。'},
    {'id': 'any', 'name': '任意增减持', 'desc': '增持或减持。'},
]
RATING_OPTIONS = ['买入', '增持', '中性', '减持', '卖出']


# ---------------- 持久化 ----------------

def _load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return default


def _save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, path)


def _load_configs():
    return _load_json(CONFIGS_PATH, [])


def _save_configs(cfgs):
    _save_json(CONFIGS_PATH, cfgs)


def _load_results():
    return _load_json(RESULTS_PATH, [])


def _save_results(rs):
    _save_json(RESULTS_PATH, rs)


def _now():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _members():
    global _members_cache
    if _members_cache is None:
        _members_cache = _load_json(MEMBERS_PATH, {'blocks': {}, 'codes': {}})
    return _members_cache


# ---------------- 元信息 ----------------

def meta():
    tech_groups = techsel.meta()['groups']
    return {
        'ok': True,
        'types': TYPES,
        'tech_groups': tech_groups,
        'intraday_metrics': INTRADAY_METRICS,
        'lhb_modes': LHB_MODES,
        'survey_modes': SURVEY_MODES,
        'repurchase_modes': REPURCHASE_MODES,
        'holdertrade_modes': HOLDERTRADE_MODES,
        'rating_options': RATING_OPTIONS,
        'famous_seats': alert_data.FAMOUS_SEATS,
        'news_events': alert_data.NEWS_EVENTS,
        'freshness': alert_data.freshness(),
        'defaults': {
            'tech': {'cond_ids': ['macd_gold'], 'match_all': False},
            'intraday': {'metric': 'pct_up', 'threshold': 5.0, 'period': '5min'},
            'lhb': {'mode': 'inst_buy', 'min_net_wan': 0, 'seat': '', 'date': ''},
            'rating': {'ratings': ['买入', '增持']},
            'news': {'events': ['holder_buy', 'reorg', 'contract']},
            'survey': {'mode': 'cluster', 'min_orgs': 5},
            'unlock': {'days': 30, 'min_ratio': 0},
            'repurchase': {'mode': 'any', 'min_amount_wan': 0, 'days': 30},
            'holder_trade': {'mode': 'any', 'min_ratio': 0, 'days': 30},
        },
        'note': '预警中心支持配置CRUD、未读数、标记已读、移除与启用禁用。'
                '前端通过轮询更新进度与未读徽章。tech/intraday 触发源为本地真实'
                '日线/历史分钟（intraday 为回放，非实时）；lhb/rating/news/survey 触发源为公开端点或 Tushare '
                '抓取的真实数据快照；unlock/repurchase/holder_trade 来自 Tushare 参考数据。以上均需先「更新数据」。',
    }


# ---------------- 配置 CRUD ----------------

def _validate_config(payload, existing_id=None):
    name = str(payload.get('name') or '').strip()
    if not name:
        raise ValueError('预警名称不能为空')
    ctype = str(payload.get('type') or '')
    if ctype not in TYPE_BY_ID:
        raise ValueError('未知预警类型: %s' % ctype)
    params = dict(payload.get('params') or {})
    if ctype == 'tech':
        cond_ids = params.get('cond_ids') or []
        if not isinstance(cond_ids, list) or not cond_ids:
            raise ValueError('技术面预警至少选择一个条件')
        bad = [c for c in cond_ids if c not in techsel.COND_BY_ID]
        if bad:
            raise ValueError('未知技术条件: %s' % bad)
        params['cond_ids'] = cond_ids
        params['match_all'] = bool(params.get('match_all'))
    elif ctype == 'intraday':
        metric = params.get('metric') or 'pct_up'
        if metric not in {m['id'] for m in INTRADAY_METRICS}:
            raise ValueError('未知盘中指标: %s' % metric)
        params['metric'] = metric
        params['threshold'] = float(params.get('threshold', 5))
        params['period'] = '1min' if str(params.get('period')) == '1min' else '5min'
    elif ctype == 'lhb':
        mode = params.get('mode') or 'inst_buy'
        if mode not in {m['id'] for m in LHB_MODES}:
            raise ValueError('未知龙虎榜模式: %s' % mode)
        params['mode'] = mode
        params['min_net_wan'] = float(params.get('min_net_wan', 0))
        params['seat'] = str(params.get('seat') or '')
        params['date'] = str(params.get('date') or '')
    elif ctype == 'rating':
        ratings = params.get('ratings')
        if ratings is None:
            ratings = ['买入', '增持']
        if not isinstance(ratings, list) or not ratings:
            raise ValueError('至少选择一个评级')
        params['ratings'] = [str(r) for r in ratings]
    elif ctype == 'news':
        events = params.get('events') or []
        if not isinstance(events, list) or not events:
            raise ValueError('至少选择一个消息面事件')
        bad = [e for e in events if e not in alert_data.NEWS_BY_ID]
        if bad:
            raise ValueError('未知事件: %s' % bad)
        params['events'] = events
    elif ctype == 'survey':
        mode = params.get('mode') or 'cluster'
        if mode not in {m['id'] for m in SURVEY_MODES}:
            raise ValueError('未知调研模式: %s' % mode)
        params['mode'] = mode
        params['min_orgs'] = int(params.get('min_orgs', 5))
    elif ctype == 'unlock':
        params['days'] = max(1, min(int(params.get('days', 30)), 365))
        params['min_ratio'] = max(0.0, float(params.get('min_ratio', 0)))
    elif ctype == 'repurchase':
        mode = params.get('mode') or 'any'
        if mode not in {m['id'] for m in REPURCHASE_MODES}:
            raise ValueError('未知回购模式: %s' % mode)
        params['mode'] = mode
        params['min_amount_wan'] = max(0.0, float(params.get('min_amount_wan', 0)))
        params['days'] = max(1, min(int(params.get('days', 30)), 180))
    elif ctype == 'holder_trade':
        mode = params.get('mode') or 'any'
        if mode not in {m['id'] for m in HOLDERTRADE_MODES}:
            raise ValueError('未知增减持模式: %s' % mode)
        params['mode'] = mode
        params['min_ratio'] = max(0.0, float(params.get('min_ratio', 0)))
        params['days'] = max(1, min(int(params.get('days', 30)), 180))
    universe = dict(payload.get('universe') or {'mode': 'all'})
    umode = universe.get('mode') or 'all'
    if umode not in ('all', 'codes', 'block'):
        raise ValueError('未知 universe 模式: %s' % umode)
    universe['mode'] = umode
    if umode == 'codes':
        universe['codes'] = normalize_codes(universe.get('codes'))
        if not universe['codes']:
            raise ValueError('代码子集为空')
    if umode == 'block':
        block = str(universe.get('block') or '')
        if block not in _members().get('blocks', {}):
            raise ValueError('未知板块: %s' % block)
        universe['block'] = block
    return {'name': name, 'type': ctype, 'params': params, 'universe': universe}


def configs_list():
    with _lock:
        cfgs = _load_configs()
    return {'ok': True, 'configs': cfgs, 'count': len(cfgs)}


def config_create(payload):
    fields = _validate_config(payload)
    with _lock:
        cfgs = _load_configs()
        cfg = dict(fields)
        cfg['id'] = uuid.uuid4().hex[:8]
        cfg['enabled'] = bool(payload.get('enabled', True))
        cfg['created_at'] = _now()
        cfg['updated_at'] = cfg['created_at']
        cfgs.append(cfg)
        _save_configs(cfgs)
    return {'ok': True, 'config': cfg}


def config_update(cid, payload):
    with _lock:
        cfgs = _load_configs()
        target = next((c for c in cfgs if c['id'] == cid), None)
        if target is None:
            raise FileNotFoundError('预警配置不存在: %s' % cid)
        merged = dict(target)
        merged.update(payload)
        merged['id'] = cid
        fields = _validate_config(merged)
        target.update(fields)
        if 'enabled' in payload:
            target['enabled'] = bool(payload['enabled'])
        target['updated_at'] = _now()
        _save_configs(cfgs)
    return {'ok': True, 'config': target}


def config_delete(cid):
    with _lock:
        cfgs = _load_configs()
        n = len(cfgs)
        cfgs = [c for c in cfgs if c['id'] != cid]
        if len(cfgs) == n:
            raise FileNotFoundError('预警配置不存在: %s' % cid)
        _save_configs(cfgs)
    return {'ok': True, 'deleted': cid}


def config_toggle(cid, enabled):
    with _lock:
        cfgs = _load_configs()
        target = next((c for c in cfgs if c['id'] == cid), None)
        if target is None:
            raise FileNotFoundError('预警配置不存在: %s' % cid)
        target['enabled'] = bool(enabled)
        target['updated_at'] = _now()
        _save_configs(cfgs)
    return {'ok': True, 'config': target}


# ---------------- universe 解析 ----------------

def _universe_daily(cfg):
    stocks = _enumerate_daily()
    u = cfg.get('universe') or {}
    mode = u.get('mode', 'all')
    if mode == 'codes':
        keep = set(u.get('codes') or [])
        stocks = [s for s in stocks if s[0] in keep]
    elif mode == 'block':
        keep = set(_members().get('blocks', {}).get(u.get('block'), []))
        stocks = [s for s in stocks if s[0] in keep]
    return stocks


def _minute_prefix(code):
    if code.startswith(('6', '9')):
        return 'sh'
    if code.startswith('8'):
        return 'bj'
    return 'sz'


def _minute_path(code, period):
    sub = '1min' if period == '1min' else '5min'
    return os.path.join(MINUTE_ROOT, sub, '%s%s.csv' % (_minute_prefix(code), code))


def _universe_minute(cfg):
    period = (cfg.get('params') or {}).get('period', '5min')
    out = []
    for code, name, _csv in _universe_daily(cfg):
        mp = _minute_path(code, period)
        if os.path.exists(mp):
            out.append((code, name, mp))
    return out


# ---------------- 评估：单股 ----------------

def _eval_tech_one(item, cond_ids, match_all):
    code, name, csv_path = item
    try:
        df = techsel._read_tail(csv_path)
        if len(df) < 2:
            return None
        x = techsel._ctx_of(df)
        hits = [cid for cid in cond_ids if techsel._eval_cond(cid, x)]
        ok = (len(hits) == len(cond_ids)) if match_all else bool(hits)
        if not ok:
            return None
        c = x['c']
        return {'code': code, 'name': name,
                'date': str(df['timestamps'].iloc[-1])[:10],
                'title': '、'.join(techsel.COND_BY_ID[h]['name'] for h in hits),
                'detail': '命中 %d 个技术条件' % len(hits),
                'value': round(float(c[-1] / c[-2] - 1) * 100, 2)}
    except Exception:
        return None


def _eval_intraday_one(item, metric, threshold):
    code, name, mp = item
    try:
        df = pd.read_csv(mp, usecols=['日期', '时间', '开盘', '最高', '最低', '收盘', '成交量'])
        df = df.dropna(subset=['收盘'])
        df = df[df['收盘'] > 0]
        if df.empty:
            return None
        last_date = str(df['日期'].iloc[-1])
        day = df[df['日期'] == last_date]
        if len(day) < 2:
            return None
        closes = day['收盘'].values.astype(float)
        vols = day['成交量'].values.astype(float)
        first_open = float(day['开盘'].iloc[0])
        last_close = float(closes[-1])
        day_pct = (last_close / first_open - 1) * 100 if first_open > 0 else 0
        hit = False
        val = 0.0
        if metric == 'pct_up':
            val = round(day_pct, 2)
            hit = day_pct >= threshold
        elif metric == 'pct_down':
            val = round(-day_pct, 2)
            hit = -day_pct >= threshold
        elif metric == 'vol_surge':
            base = vols[-6:-1].mean() if len(vols) >= 6 else vols[:-1].mean()
            ratio = float(vols[-1]) / base if base > 0 else 0
            val = round(ratio, 2)
            hit = ratio >= threshold
        elif metric == 'price_above':
            val = round(last_close, 2)
            hit = last_close >= threshold
        elif metric == 'price_below':
            val = round(last_close, 2)
            hit = last_close <= threshold
        if not hit:
            return None
        mname = next((m['name'] for m in INTRADAY_METRICS if m['id'] == metric), metric)
        return {'code': code, 'name': name, 'date': str(last_date),
                'title': '%s %s' % (mname, val),
                'detail': '分钟回放 %s 最新%d根，当日累计涨幅%.2f%%' % (str(day['时间'].iloc[-1]), len(day), day_pct),
                'value': val}
    except Exception:
        return None


# ---------------- 评估：数据快照类 ----------------

def _eval_lhb(cfg):
    p = cfg.get('params') or {}
    date = p.get('date') or ''
    if date:
        path = os.path.join(alert_data.LHB_DIR, 'lhb_%s.json' % date.replace('-', ''))
        data = alert_data._load_json(path, None)
        if not data:
            raise FileNotFoundError('无该交易日的龙虎榜数据: %s（请先更新数据）' % date)
    else:
        data = alert_data.latest('lhb')
    if not data:
        raise FileNotFoundError('龙虎榜数据未抓取，请先在预警中心「更新数据」')
    mode = p.get('mode', 'inst_buy')
    min_net = float(p.get('min_net_wan', 0))
    seat = p.get('seat') or ''
    date = data.get('date')
    out = []
    seen_codes = set()
    for s in data.get('stocks', []):
        code = s['code']
        if code in seen_codes:
            continue
        hit = False
        title = ''
        val = 0.0
        if mode == 'inst_buy':
            if s.get('has_inst_buy') and s.get('inst_net_wan', 0) > 0:
                hit = True
                val = s.get('inst_net_wan', 0)
                title = '机构净买入 %s万' % val
        elif mode == 'famous':
            fs = s.get('famous_seats') or []
            if seat:
                fs = [f for f in fs if f.get('name') == seat]
            if fs:
                hit = True
                val = len(fs)
                title = '知名游资上榜：%s' % '、'.join(sorted({f['name'] for f in fs}))
        elif mode == 'net_buy':
            if s.get('net_buy_wan', 0) >= min_net:
                hit = True
                val = s.get('net_buy_wan', 0)
                title = '龙虎榜净买入 %s万' % val
        if hit:
            seen_codes.add(code)
            out.append({'code': code, 'name': s['name'], 'date': date,
                        'title': title,
                        'detail': '%s | 涨跌%s%% 净买%s万 机构净买%s万' % (
                            s.get('reason', ''), s.get('change_pct'), s.get('net_buy_wan'), s.get('inst_net_wan')),
                        'value': val})
    return out


def _eval_rating(cfg):
    data = alert_data.latest('ratings')
    if not data:
        raise FileNotFoundError('机构评级数据未抓取，请先「更新数据」')
    p = cfg.get('params') or {}
    ratings = set(p.get('ratings') or ['买入', '增持'])
    out = []
    seen = set()
    for it in data.get('items', []):
        if it.get('rating') not in ratings:
            continue
        code = it.get('code')
        if not code or code == '000000':
            continue
        key = (code, it.get('publish_date'))
        if key in seen:
            continue
        seen.add(key)
        out.append({'code': code, 'name': it.get('name', ''), 'date': it.get('publish_date', ''),
                    'title': '%s评级：%s' % (it.get('org', ''), it.get('rating', '')),
                    'detail': it.get('title', ''), 'value': 0})
    return out


def _eval_news(cfg):
    data = alert_data.latest('announcements')
    if not data:
        raise FileNotFoundError('公告数据未抓取，请先「更新数据」')
    p = cfg.get('params') or {}
    events = set(p.get('events') or [])
    out = []
    for it in data.get('items', []):
        hit_events = [e for e in (it.get('events') or []) if e in events]
        if not hit_events:
            continue
        code = it.get('code')
        if not code or code == '000000':
            continue
        names = '、'.join(alert_data.NEWS_BY_ID[e]['name'] for e in hit_events)
        out.append({'code': code, 'name': it.get('name', ''), 'date': it.get('date', ''),
                    'title': names, 'detail': it.get('title', ''), 'value': 0})
    return out


def _eval_survey(cfg):
    data = alert_data.latest('survey')
    if not data:
        raise FileNotFoundError('机构调研数据未抓取，请先「更新数据」')
    p = cfg.get('params') or {}
    mode = p.get('mode', 'cluster')
    min_orgs = int(p.get('min_orgs', 5))
    best = {}
    for it in data.get('items', []):
        code = it.get('code')
        if not code or code == '000000':
            continue
        hit = False
        title = ''
        val = 0
        if mode == 'cluster':
            if it.get('num_orgs', 0) >= min_orgs:
                hit = True
                val = it.get('num_orgs', 0)
                title = '机构扎堆调研 %d家' % val
        elif mode == 'private':
            if '私募' in (it.get('org_type') or ''):
                hit = True
                title = '私募调研：%s' % (it.get('org_name') or it.get('org_type'))
        elif mode == 'any':
            hit = True
            title = '机构调研：%s' % (it.get('org_type') or '')
        if not hit:
            continue
        rec = {'code': code, 'name': it.get('name', ''), 'date': it.get('date', ''),
               'title': title,
               'detail': '%s | %s' % (it.get('org_name', ''), it.get('receive_object', '')),
               'value': val}
        prev = best.get(code)
        if prev is None or (mode == 'cluster' and val > prev['value']):
            best[code] = rec
    return list(best.values())


def _eval_unlock(cfg):
    data = alert_data.latest('share_float')
    if not data:
        raise FileNotFoundError('限售解禁数据未抓取，请先「更新数据」')
    p = cfg.get('params') or {}
    days = int(p.get('days', 30))
    min_ratio = float(p.get('min_ratio', 0))
    today = datetime.now().date()
    until = today + timedelta(days=days)
    out = []
    for it in data.get('items', []):
        code = it.get('code')
        if not code or code == '000000':
            continue
        fdate = str(it.get('float_date') or '')[:10]
        try:
            fd = datetime.strptime(fdate, '%Y-%m-%d').date()
        except ValueError:
            continue
        if fd < today or fd > until:
            continue
        ratio = float(it.get('float_ratio') or 0)
        if ratio < min_ratio:
            continue
        share_wan = float(it.get('float_share_wan') or 0)
        out.append({
            'code': code, 'name': it.get('name', ''), 'date': fdate,
            'title': '解禁 %s 万股（占总股本 %s%%）' % (round(share_wan, 1), round(ratio, 2)),
            'detail': '%s | 解禁类型 %s' % (it.get('holders') or '—', it.get('share_types') or '—'),
            'value': round(ratio, 4),
        })
    out.sort(key=lambda x: (-x['value'], x['date']))
    return out


def _eval_repurchase(cfg):
    data = alert_data.latest('repurchase')
    if not data:
        raise FileNotFoundError('股份回购数据未抓取，请先「更新数据」')
    p = cfg.get('params') or {}
    mode = p.get('mode', 'any')
    min_amount = float(p.get('min_amount_wan', 0))
    days = int(p.get('days', 30))
    since = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
    best = {}
    for it in data.get('items', []):
        code = it.get('code')
        if not code or code == '000000':
            continue
        ann = str(it.get('ann_date') or '')[:10]
        if not ann or ann < since:
            continue
        proc = str(it.get('proc') or '')
        if mode == 'plan' and '预案' not in proc:
            continue
        if mode == 'progress' and not ('实施' in proc or '股东大会' in proc):
            continue
        if mode == 'done' and '完成' not in proc:
            continue
        amount = float(it.get('amount_wan') or 0)
        if amount < min_amount:
            continue
        prev = best.get(code)
        if prev is not None and ann <= prev['date']:
            continue
        vol_wan = round(float(it.get('vol') or 0) / 10000.0, 2)
        hi, lo = it.get('high_limit'), it.get('low_limit')
        price = ('%s~%s' % (lo, hi)) if (hi or lo) else '—'
        best[code] = {
            'code': code, 'name': it.get('name', ''), 'date': ann,
            'title': '回购%s %s万元' % (proc or '公告', round(amount, 1)),
            'detail': '计划回购 %s 万股 | 价格 %s | 结束日 %s' % (vol_wan, price, it.get('end_date') or '—'),
            'value': round(amount, 2),
        }
    return list(best.values())


def _eval_holdertrade(cfg):
    data = alert_data.latest('holdertrade')
    if not data:
        raise FileNotFoundError('股东增减持数据未抓取，请先「更新数据」')
    p = cfg.get('params') or {}
    mode = p.get('mode', 'any')
    min_ratio = float(p.get('min_ratio', 0))
    days = int(p.get('days', 30))
    since = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
    best = {}
    for it in data.get('items', []):
        code = it.get('code')
        if not code or code == '000000':
            continue
        ann = str(it.get('ann_date') or '')[:10]
        if not ann or ann < since:
            continue
        in_de = str(it.get('in_de') or '').upper()
        if mode == 'increase' and in_de != 'IN':
            continue
        if mode == 'decrease' and in_de != 'DE':
            continue
        raw_ratio = float(it.get('change_ratio') or 0)
        if abs(raw_ratio) < min_ratio:
            continue
        prev = best.get(code)
        if prev is not None and abs(raw_ratio) <= abs(prev['value']):
            continue
        action = '增持' if in_de == 'IN' else ('减持' if in_de == 'DE' else '变动')
        holder = it.get('holder_name') or '—'
        best[code] = {
            'code': code, 'name': it.get('name', ''), 'date': ann,
            'title': '股东%s %s%%（%s）' % (action, round(raw_ratio, 2), holder),
            'detail': '公告日 %s | 股东类型 %s | 变动 %s 万股 | 均价 %s' % (
                ann, it.get('holder_type') or '—',
                round(float(it.get('change_vol') or 0) / 10000.0, 2), it.get('avg_price') or '—'),
            'value': round(raw_ratio, 4),
        }
    return list(best.values())


_DATA_EVAL = {'lhb': _eval_lhb, 'rating': _eval_rating, 'news': _eval_news, 'survey': _eval_survey,
              'unlock': _eval_unlock, 'repurchase': _eval_repurchase, 'holder_trade': _eval_holdertrade}


def _evaluate_config(cfg):
    ctype = cfg['type']
    if ctype in _DATA_EVAL:
        return _DATA_EVAL[ctype](cfg)
    p = cfg.get('params') or {}
    out = []
    if ctype == 'tech':
        stocks = _universe_daily(cfg)
        cond_ids = p.get('cond_ids') or []
        match_all = bool(p.get('match_all'))
        with ThreadPoolExecutor(max_workers=8) as ex:
            for r in ex.map(lambda it: _eval_tech_one(it, cond_ids, match_all), stocks):
                if r:
                    out.append(r)
    elif ctype == 'intraday':
        stocks = _universe_minute(cfg)
        metric = p.get('metric', 'pct_up')
        threshold = float(p.get('threshold', 5))
        with ThreadPoolExecutor(max_workers=8) as ex:
            for r in ex.map(lambda it: _eval_intraday_one(it, metric, threshold), stocks):
                if r:
                    out.append(r)
    out.sort(key=lambda x: x['code'])
    return out


# ---------------- 运行 ----------------

def run(payload):
    if STATE['running']:
        raise Busy('预警评估正在进行中，请等待完成')
    payload = payload or {}
    with _lock:
        cfgs = _load_configs()
    ids = payload.get('config_ids')
    if ids:
        idset = set(ids)
        targets = [c for c in cfgs if c['id'] in idset]
    else:
        targets = [c for c in cfgs if c.get('enabled')]
    if not targets:
        raise ValueError('没有可运行的预警配置（请先创建并启用）')

    def work():
        _start(STATE)
        STATE['total'] = len(targets)
        STATE['label'] = ''
        all_new = []
        try:
            for i, cfg in enumerate(targets):
                STATE['label'] = cfg['name']
                try:
                    hits = _evaluate_config(cfg)
                except Exception as e:
                    hits = []
                    STATE['error'] = '%s: %s' % (cfg['name'], e)
                for h in hits:
                    all_new.append({
                        'config_id': cfg['id'], 'config_name': cfg['name'],
                        'type': cfg['type'], 'code': h['code'], 'name': h['name'],
                        'date': h.get('date', ''), 'title': h.get('title', ''),
                        'detail': h.get('detail', ''), 'value': h.get('value', 0),
                    })
                STATE['done'] = i + 1
            with _lock:
                existing = _load_results()
                seen = {(r['config_id'], r['code'], r['date'], r['title']) for r in existing}
                added = 0
                for h in all_new:
                    key = (h['config_id'], h['code'], h['date'], h['title'])
                    if key in seen:
                        continue
                    seen.add(key)
                    rec = dict(h)
                    rec['id'] = uuid.uuid4().hex[:10]
                    rec['read'] = False
                    rec['created_at'] = _now()
                    existing.append(rec)
                    added += 1
                existing.sort(key=lambda r: r.get('created_at', ''), reverse=True)
                existing = existing[:RESULT_CAP]
                _save_results(existing)
            STATE['results'] = {'configs_run': len(targets), 'hits': len(all_new),
                                'added': added, 'unread': sum(1 for r in existing if not r['read'])}
        except Exception as e:
            STATE['error'] = '%s: %s' % (type(e).__name__, e)
        finally:
            _finish(STATE)

    threading.Thread(target=work, daemon=True).start()
    return {'ok': True, 'started': True, 'configs': len(targets)}


def run_progress():
    p = progress(STATE)
    p['label'] = STATE.get('label', '')
    p['summary'] = STATE.get('results')
    return p


# ---------------- 结果 / 未读 ----------------

def results_list(unread_only=False, ctype=None, config_id=None, limit=500):
    with _lock:
        rs = _load_results()
    if unread_only:
        rs = [r for r in rs if not r.get('read')]
    if ctype:
        rs = [r for r in rs if r.get('type') == ctype]
    if config_id:
        rs = [r for r in rs if r.get('config_id') == config_id]
    unread = sum(1 for r in _load_results() if not r.get('read'))
    total = len(rs)
    rs = rs[:int(limit)]
    return {'ok': True, 'results': rs, 'count': total, 'unread_count': unread}


def unread_count():
    with _lock:
        rs = _load_results()
    return {'ok': True, 'count': sum(1 for r in rs if not r.get('read')), 'total': len(rs)}


def mark_read(ids=None):
    with _lock:
        rs = _load_results()
        idset = set(ids) if ids else None
        n = 0
        for r in rs:
            if idset is None or r['id'] in idset:
                if not r.get('read'):
                    r['read'] = True
                    n += 1
        _save_results(rs)
    return {'ok': True, 'marked': n, 'unread_count': sum(1 for r in rs if not r.get('read'))}


def remove_results(ids=None):
    with _lock:
        rs = _load_results()
        if ids:
            idset = set(ids)
            n = len(rs)
            rs = [r for r in rs if r['id'] not in idset]
            removed = n - len(rs)
        else:
            removed = len(rs)
            rs = []
        _save_results(rs)
    return {'ok': True, 'removed': removed, 'unread_count': sum(1 for r in rs if not r.get('read'))}


# ---------------- 数据更新 ----------------

def fetch_data(payload):
    if FETCH_STATE['running']:
        raise Busy('数据更新正在进行中，请等待完成')
    payload = payload or {}
    source = str(payload.get('source') or 'all')
    days = payload.get('days')
    sources = [s['id'] for s in alert_data.SOURCES] if source == 'all' else [source]
    for s in sources:
        if s not in alert_data.SOURCE_BY_ID:
            raise ValueError('未知数据源: %s' % s)

    def work():
        _start(FETCH_STATE)
        FETCH_STATE['total'] = len(sources)
        FETCH_STATE['label'] = ''
        summaries = []
        try:
            for i, s in enumerate(sources):
                FETCH_STATE['label'] = alert_data.SOURCE_BY_ID[s]['name']

                def cb(done, total, label):
                    FETCH_STATE['sub'] = {'done': done, 'total': total, 'label': label}

                try:
                    summ = alert_data.fetch(s, days=days, cb=cb)
                    summaries.append(summ)
                except Exception as e:
                    FETCH_STATE['error'] = '%s: %s' % (s, e)
                FETCH_STATE['done'] = i + 1
            FETCH_STATE['results'] = {'sources': summaries, 'freshness': alert_data.freshness()}
        except Exception as e:
            FETCH_STATE['error'] = '%s: %s' % (type(e).__name__, e)
        finally:
            _finish(FETCH_STATE)

    threading.Thread(target=work, daemon=True).start()
    return {'ok': True, 'started': True, 'sources': sources}


def fetch_progress():
    p = progress(FETCH_STATE)
    p['label'] = FETCH_STATE.get('label', '')
    p['sub'] = FETCH_STATE.get('sub')
    p['summary'] = FETCH_STATE.get('results')
    return p
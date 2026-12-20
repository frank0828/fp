# -*- coding: utf-8 -*-
"""预警中心数据抓取（B5 龙虎榜 / B4 基本面·消息面）。

本地只有龙虎榜指数/调研指数的 OHLCV 与成员列表，没有席位明细（营业部/机构净买）
和个股评级/公告/调研事件流。本模块按 data.md 规则：确认本地无可用数据后，从公开
免费端点抓取真实数据，统一存 数据目录/{lhb,ratings,announcements,survey}/。

端点（a-stock-data 技能，全部免费无 key，已实测连通）：
- 龙虎榜市场 RPT_DAILYBILLBOARD_DETAILSNEW + 席位 RPT_BILLBOARD_DAILYDETAILSBUY/SELL（东财 datacenter）
- 机构评级 reportapi.eastmoney.com/report/list（东财研报，emRatingName）
- 公告事件 cninfo.com.cn/new/hisAnnouncement/query（巨潮，市场级）
- 机构调研 RPT_ORG_SURVEYNEW（东财 datacenter）

席位按营业部路名与城市匹配，事件按公告标题关键词匹配。
财联社 cls.cn 端点实测 404（已变更），消息面改用巨潮公告（权威披露）。
"""
import json
import os
import threading
import time
from datetime import datetime, timedelta

import requests

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
DC = "https://datacenter-web.eastmoney.com/api/data/v1/get"
DATA_ROOT = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))

LHB_DIR = os.path.join(DATA_ROOT, 'lhb')
RATINGS_DIR = os.path.join(DATA_ROOT, 'ratings')
ANN_DIR = os.path.join(DATA_ROOT, 'announcements')
SURVEY_DIR = os.path.join(DATA_ROOT, 'survey')
REFDATA_ROOT = os.path.join(DATA_ROOT, 'refdata')


def refdata_dir(name):
    return os.path.join(REFDATA_ROOT, name)


SHARE_FLOAT_DIR = refdata_dir('share_float')
REPURCHASE_DIR = refdata_dir('repurchase')
HOLDERTRADE_DIR = refdata_dir('holdertrade')
PLEDGE_DIR = refdata_dir('pledge_stat')

# 机构买入与知名游资席位按营业部路名和城市匹配。
# 以「营业部路名 + 城市」稳健匹配：券商合并更名（申银万国→申万宏源、国泰君安→国泰海通）
# 与行政区插入（如「上海虹口区溧阳路」）会让 2015 原文全称失配，但营业部路名/城市稳定。
# 路名带「路」后缀避免「东新」误命中「浦东新区」；益田路荣超用 distinctive 建筑「荣超」
# （深圳益田路有多家券商营业部，荣超商务中心才是原文华泰游资席位）；解放南路须配「宁波」
# （天津解放南路为另一席位）。name 保留原文用于展示。
FAMOUS_SEATS = [
    {'name': '中信证券(浙江)有限责任公司杭州东新路', 'road': '东新路', 'city': '杭州'},
    {'name': '中泰证券股份有限公司宁波江东北路', 'road': '江东北路', 'city': '宁波'},
    {'name': '中信证券股份有限公司上海溧阳路', 'road': '溧阳路', 'city': '上海'},
    {'name': '华泰证券股份有限公司深圳益田路荣超商务中心', 'road': '荣超', 'city': '深圳'},
    {'name': '第一创业证券股份有限公司上海巨野路', 'road': '巨野路', 'city': '上海'},
    {'name': '中信证券(浙江)有限责任公司杭州四季路', 'road': '四季路', 'city': '杭州'},
    {'name': '申银万国证券股份有限公司上海东川路', 'road': '东川路', 'city': '上海'},
    {'name': '华泰证券股份有限公司厦门厦禾路', 'road': '厦禾路', 'city': '厦门'},
    {'name': '国泰君安证券股份有限公司上海福山路', 'road': '福山路', 'city': '上海'},
    {'name': '光大证券股份有限公司宁波解放南路', 'road': '解放南路', 'city': '宁波'},
]

# news_surface id=17「今日{p}」原文事件 → 公告标题关键词（推断匹配口径，原文只有事件名）。
NEWS_EVENTS = [
    {'id': 'policy', 'name': '有政策优惠', 'keywords': ['政策优惠']},
    {'id': 'contract', 'name': '签订重大合同', 'keywords': ['重大合同', '中标']},
    {'id': 'exec_buy', 'name': '高管增持', 'keywords': ['高管增持', '董事增持', '监事增持', '高级管理人员增持']},
    {'id': 'holder_sell', 'name': '大股东减持', 'keywords': ['大股东减持', '控股股东减持', '股东减持', '减持计划', '减持股份']},
    {'id': 'reorg', 'name': '发布资产重组预案', 'keywords': ['资产重组', '重组预案', '重大资产重组']},
    {'id': 'subsidy', 'name': '收到政策的补贴', 'keywords': ['政府补助', '补贴', '补助']},
    {'id': 'exec_change', 'name': '高管变更', 'keywords': ['高管变更', '董事辞职', '监事辞职', '高级管理人员辞职', '聘任', '辞职', '法定代表人']},
    {'id': 'buyback', 'name': '回购完成', 'keywords': ['回购完成', '回购股份', '回购']},
    {'id': 'holder_buy', 'name': '大股东增持', 'keywords': ['大股东增持', '控股股东增持', '股东增持', '增持计划', '增持股份']},
]
NEWS_BY_ID = {e['id']: e for e in NEWS_EVENTS}

SOURCES = [
    {'id': 'lhb', 'name': '龙虎榜席位', 'dir': LHB_DIR, 'desc': '全市场龙虎榜 + 买卖席位明细（机构专用/知名游资），Tushare top_list/top_inst（失败回退东财）。'},
    {'id': 'ratings', 'name': '机构评级', 'dir': RATINGS_DIR, 'desc': '东财研报评级（买入/增持等），市场级近期研报流。'},
    {'id': 'announcements', 'name': '公告消息面', 'dir': ANN_DIR, 'desc': '巨潮公告市场级事件流，按 news_surface 原文事件关键词匹配。'},
    {'id': 'survey', 'name': '机构调研', 'dir': SURVEY_DIR, 'desc': '东财机构调研事件流（RPT_ORG_SURVEYNEW），含机构类型/家数。'},
    {'id': 'share_float', 'name': '限售解禁', 'dir': SHARE_FLOAT_DIR, 'desc': '未来窗口限售解禁明细（Tushare share_float），按 股票+解禁日 汇总股数与占总股本比例。'},
    {'id': 'repurchase', 'name': '股份回购', 'dir': REPURCHASE_DIR, 'desc': '近期股份回购公告（Tushare repurchase），含公告进度/金额/价格区间。'},
    {'id': 'holdertrade', 'name': '股东增减持', 'dir': HOLDERTRADE_DIR, 'desc': '近期股东/高管增减持公告（Tushare stk_holdertrade），含增减方向与变动比例。'},
    {'id': 'pledge_stat', 'name': '股权质押', 'dir': PLEDGE_DIR, 'desc': '全市场最新一期股权质押统计（Tushare pledge_stat），含质押笔数/股数与质押比例。'},
]
SOURCE_BY_ID = {s['id']: s for s in SOURCES}

_lock = threading.Lock()


def _req_json(url, params=None, data=None, headers=None, method='GET', retries=3, timeout=25):
    last = None
    for i in range(retries):
        try:
            if method == 'POST':
                r = requests.post(url, data=data, headers=headers, timeout=timeout)
            else:
                r = requests.get(url, params=params, headers=headers, timeout=timeout)
            return r.json()
        except Exception as e:
            last = e
            time.sleep(0.6 * (i + 1))
    raise RuntimeError('请求失败 %s: %s' % (url, last))


def _dc(report_name, filter_str='', page_size=500, sort_columns='', sort_types='-1', page_number=1):
    params = {'reportName': report_name, 'columns': 'ALL', 'filter': filter_str,
              'pageNumber': str(page_number), 'pageSize': str(page_size),
              'sortColumns': sort_columns, 'sortTypes': sort_types,
              'source': 'WEB', 'client': 'WEB'}
    d = _req_json(DC, params=params, headers={'User-Agent': UA})
    result = d.get('result') or {}
    return result.get('data') or [], result.get('pages') or 1, result.get('count') or 0


def _dc_all(report_name, filter_str='', sort_columns='', sort_types='-1', page_size=500, max_pages=40):
    rows = []
    page = 1
    while page <= max_pages:
        data, pages, count = _dc(report_name, filter_str, page_size, sort_columns, sort_types, page)
        rows.extend(data)
        if page >= pages or not data:
            break
        page += 1
        time.sleep(0.1)
    return rows


def _wan(v):
    try:
        return round(float(v or 0) / 10000, 1)
    except Exception:
        return 0.0


def _load_json(path, default=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return default


def _save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=1, default=str)


def _write_latest(dirpath, payload, dates):
    payload = dict(payload)
    payload['available_dates'] = sorted(dates, reverse=True)
    _save_json(os.path.join(dirpath, 'latest.json'), payload)


def _match_famous(dept_name):
    """返回命中的知名游资席位原文名列表（营业部路名+城市稳健匹配）。"""
    if not dept_name:
        return []
    hits = []
    for s in FAMOUS_SEATS:
        if s['road'] in dept_name and s['city'] in dept_name:
            hits.append(s['name'])
    return hits


def _match_events(title):
    if not title:
        return []
    return [e['id'] for e in NEWS_EVENTS if any(k in title for k in e['keywords'])]


# ---------------- 龙虎榜（B5） ----------------

def fetch_lhb(days=5, cb=None):
    """全市场龙虎榜 + 席位明细。days=最近 N 个交易日。"""
    end = datetime.now()
    start = end - timedelta(days=days * 2 + 12)
    s_str, e_str = start.strftime('%Y-%m-%d'), end.strftime('%Y-%m-%d')
    if cb:
        cb(0, 1, '拉取龙虎榜市场列表 %s~%s' % (s_str, e_str))
    market = _dc_all('RPT_DAILYBILLBOARD_DETAILSNEW',
                     "(TRADE_DATE>='%s')(TRADE_DATE<='%s')" % (s_str, e_str),
                     sort_columns='TRADE_DATE', sort_types='-1', page_size=500, max_pages=20)
    by_date = {}
    for row in market:
        dt = str(row.get('TRADE_DATE', ''))[:10]
        if not dt:
            continue
        by_date.setdefault(dt, []).append(row)
    trade_dates = sorted(by_date.keys(), reverse=True)[:days]
    if not trade_dates:
        raise RuntimeError('区间内无龙虎榜数据（非交易日或盘后未更新）')

    total_stocks = sum(len(by_date[d]) for d in trade_dates)
    done = 0
    saved_dates = []
    latest_payload = None
    for dt in trade_dates:
        stocks = []
        for row in by_date[dt]:
            code = str(row.get('SECURITY_CODE', '')).zfill(6)
            name = row.get('SECURITY_NAME_ABBR', '')
            buy_rows = _dc('RPT_BILLBOARD_DAILYDETAILSBUY',
                           "(TRADE_DATE='%s')(SECURITY_CODE=\"%s\")" % (dt, code),
                           page_size=30, sort_columns='BUY')[0]
            sell_rows = _dc('RPT_BILLBOARD_DAILYDETAILSSELL',
                            "(TRADE_DATE='%s')(SECURITY_CODE=\"%s\")" % (dt, code),
                            page_size=30, sort_columns='SELL')[0]
            time.sleep(0.05)
            seats_buy, seats_sell = [], []
            inst_buy = inst_sell = 0.0
            famous = []
            for r in buy_rows:
                dn = r.get('OPERATEDEPT_NAME', '')
                is_inst = str(r.get('OPERATEDEPT_CODE', '')) == '0'
                amt = float(r.get('BUY') or 0)
                if is_inst:
                    inst_buy += amt
                sb = {'name': dn, 'inst': is_inst, 'buy_wan': _wan(r.get('BUY')),
                      'sell_wan': _wan(r.get('SELL')), 'net_wan': _wan(r.get('NET')), 'famous': _match_famous(dn)}
                seats_buy.append(sb)
                for f in sb['famous']:
                    famous.append({'name': f, 'side': 'buy', 'dept': dn, 'net_wan': sb['net_wan']})
            for r in sell_rows:
                dn = r.get('OPERATEDEPT_NAME', '')
                is_inst = str(r.get('OPERATEDEPT_CODE', '')) == '0'
                amt = float(r.get('SELL') or 0)
                if is_inst:
                    inst_sell += amt
                ss = {'name': dn, 'inst': is_inst, 'buy_wan': _wan(r.get('BUY')),
                      'sell_wan': _wan(r.get('SELL')), 'net_wan': _wan(r.get('NET')), 'famous': _match_famous(dn)}
                seats_sell.append(ss)
                for f in ss['famous']:
                    famous.append({'name': f, 'side': 'sell', 'dept': dn, 'net_wan': ss['net_wan']})
            stocks.append({
                'code': code, 'name': name,
                'reason': row.get('EXPLANATION', ''),
                'close': row.get('CLOSE_PRICE') or 0,
                'change_pct': round(float(row.get('CHANGE_RATE') or 0), 2),
                'net_buy_wan': _wan(row.get('BILLBOARD_NET_AMT')),
                'buy_wan': _wan(row.get('BILLBOARD_BUY_AMT')),
                'sell_wan': _wan(row.get('BILLBOARD_SELL_AMT')),
                'turnover_pct': round(float(row.get('TURNOVERRATE') or 0), 2),
                'inst_buy_wan': round(inst_buy / 10000, 1),
                'inst_sell_wan': round(inst_sell / 10000, 1),
                'inst_net_wan': round((inst_buy - inst_sell) / 10000, 1),
                'has_inst_buy': inst_buy > 0,
                'famous_seats': famous,
                'seats_buy': seats_buy, 'seats_sell': seats_sell,
            })
            done += 1
            if cb:
                cb(done, total_stocks, '龙虎榜席位 %s %s' % (dt, name))
        stocks.sort(key=lambda x: x['net_buy_wan'], reverse=True)
        payload = {'source': 'lhb', 'date': dt, 'fetch_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                   'count': len(stocks), 'stocks': stocks}
        _save_json(os.path.join(LHB_DIR, 'lhb_%s.json' % dt.replace('-', '')), payload)
        saved_dates.append(dt)
        if latest_payload is None:
            latest_payload = payload
    _write_latest(LHB_DIR, latest_payload, saved_dates)
    return {'source': 'lhb', 'dates': saved_dates, 'stocks': total_stocks,
            'latest_date': saved_dates[0], 'latest_count': latest_payload['count']}


# ---------------- 机构评级（B4 基本面） ----------------

def fetch_ratings(days=10, cb=None):
    end = datetime.now()
    start = end - timedelta(days=days)
    s_str, e_str = start.strftime('%Y-%m-%d'), end.strftime('%Y-%m-%d')
    if cb:
        cb(0, 1, '拉取机构评级 %s~%s' % (s_str, e_str))
    url = 'https://reportapi.eastmoney.com/report/list'
    items = []
    page = 1
    total_pages = 1
    while page <= total_pages and page <= 60:
        params = {'industryCode': '*', 'pageSize': '100', 'industry': '*', 'rating': '*',
                  'ratingChange': '*', 'beginTime': s_str, 'endTime': e_str,
                  'pageNo': str(page), 'fields': '', 'qType': '0', 'orgCode': '', 'code': '',
                  'rcode': '', 'p': str(page), 'pageNum': str(page), 'pageNumber': str(page)}
        d = _req_json(url, params=params, headers={'User-Agent': UA, 'Referer': 'https://data.eastmoney.com/'})
        rows = d.get('data') or []
        total_pages = d.get('TotalPage') or 1
        for r in rows:
            items.append({
                'code': str(r.get('stockCode', '')).zfill(6),
                'name': r.get('stockName', ''),
                'title': r.get('title', ''),
                'org': r.get('orgSName', ''),
                'rating': r.get('emRatingName', ''),
                'rating_change': r.get('emRatingChangeName', '') or r.get('ratingChange', ''),
                'publish_date': str(r.get('publishDate', ''))[:10],
                'industry': r.get('indvInduName', ''),
                'info_code': r.get('infoCode', ''),
            })
        if cb:
            cb(page, total_pages, '机构评级 第%d/%d页' % (page, total_pages))
        if page >= total_pages or not rows:
            break
        page += 1
        time.sleep(0.15)
    items.sort(key=lambda x: x['publish_date'], reverse=True)
    dt = end.strftime('%Y%m%d')
    payload = {'source': 'ratings', 'fetch_date': end.strftime('%Y-%m-%d'),
               'window': {'from': s_str, 'to': e_str},
               'fetch_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
               'count': len(items), 'items': items}
    _save_json(os.path.join(RATINGS_DIR, 'ratings_%s.json' % dt), payload)
    _write_latest(RATINGS_DIR, payload, [end.strftime('%Y-%m-%d')])
    return {'source': 'ratings', 'count': len(items), 'window': payload['window']}


# ---------------- 公告消息面（B4） ----------------

def fetch_announcements(days=5, cb=None):
    end = datetime.now()
    start = end - timedelta(days=days)
    s_str, e_str = start.strftime('%Y-%m-%d'), end.strftime('%Y-%m-%d')
    if cb:
        cb(0, 1, '拉取巨潮公告 %s~%s' % (s_str, e_str))
    url = 'https://www.cninfo.com.cn/new/hisAnnouncement/query'
    headers = {'User-Agent': UA, 'Content-Type': 'application/x-www-form-urlencoded',
               'Referer': 'https://www.cninfo.com.cn/new/disclosure', 'Origin': 'https://www.cninfo.com.cn'}
    items = []
    page = 1
    total_pages = 1
    while page <= total_pages and page <= 400:
        payload = {'stock': '', 'tabName': 'fulltext', 'pageSize': '30', 'pageNum': str(page),
                   'column': 'szse', 'category': '', 'plate': '', 'seDate': '%s~%s' % (s_str, e_str),
                   'searchkey': '', 'secid': '', 'sortName': '', 'sortType': '', 'isHLtitle': 'true'}
        d = _req_json(url, data=payload, headers=headers, method='POST')
        anns = d.get('announcements') or []
        total_record = d.get('totalRecordNum') or 0
        total_pages = (total_record + 29) // 30 if total_record else 1
        for a in anns:
            ts = a.get('announcementTime')
            try:
                dt = datetime.fromtimestamp(int(ts) / 1000).strftime('%Y-%m-%d') if ts else ''
            except Exception:
                dt = ''
            title = a.get('announcementTitle', '') or ''
            title = title.replace('<em>', '').replace('</em>', '')
            code = str(a.get('secCode', '') or '').zfill(6)
            items.append({
                'code': code, 'name': a.get('secName', ''),
                'title': title, 'date': dt,
                'anno_id': a.get('announcementId', ''),
                'url': 'https://www.cninfo.com.cn/new/disclosure/detail?annoId=%s' % a.get('announcementId', ''),
                'events': _match_events(title),
            })
        if cb:
            cb(page, min(total_pages, 400), '巨潮公告 第%d/%d页' % (page, min(total_pages, 400)))
        if page >= total_pages or not anns:
            break
        page += 1
        time.sleep(0.12)
    items.sort(key=lambda x: x['date'], reverse=True)
    dt = end.strftime('%Y%m%d')
    payload = {'source': 'announcements', 'fetch_date': end.strftime('%Y-%m-%d'),
               'window': {'from': s_str, 'to': e_str},
               'fetch_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
               'count': len(items), 'event_count': sum(1 for x in items if x['events']),
               'items': items}
    _save_json(os.path.join(ANN_DIR, 'announcements_%s.json' % dt), payload)
    _write_latest(ANN_DIR, payload, [end.strftime('%Y-%m-%d')])
    return {'source': 'announcements', 'count': len(items), 'event_count': payload['event_count'],
            'window': payload['window']}


# ---------------- 机构调研（B4 基本面） ----------------

def fetch_survey(days=10, cb=None):
    end = datetime.now()
    start = end - timedelta(days=days)
    s_str, e_str = start.strftime('%Y-%m-%d'), end.strftime('%Y-%m-%d')
    if cb:
        cb(0, 1, '拉取机构调研 %s~%s' % (s_str, e_str))
    rows = _dc_all('RPT_ORG_SURVEYNEW',
                   "(RECEIVE_START_DATE>='%s')(RECEIVE_START_DATE<='%s')" % (s_str, e_str),
                   sort_columns='RECEIVE_START_DATE', sort_types='-1', page_size=500, max_pages=30)
    items = []
    for r in rows:
        num = r.get('NUMBERNEW') or r.get('SUM') or r.get('NUM') or 0
        try:
            num = int(num)
        except Exception:
            num = 0
        items.append({
            'code': str(r.get('SECURITY_CODE', '')).zfill(6),
            'name': r.get('SECURITY_NAME_ABBR', ''),
            'date': str(r.get('RECEIVE_START_DATE', ''))[:10],
            'notice_date': str(r.get('NOTICE_DATE', ''))[:10],
            'org_type': r.get('ORG_TYPE', ''),
            'org_name': r.get('ORG_NAME', ''),
            'num_orgs': num,
            'receive_object': r.get('RECEIVE_OBJECT', ''),
            'receive_way': r.get('RECEIVE_WAY_EXPLAIN', '') or r.get('RECEIVE_WAY', ''),
        })
    items.sort(key=lambda x: x['date'], reverse=True)
    if cb:
        cb(len(items), max(len(items), 1), '机构调研 %d 条' % len(items))
    dt = end.strftime('%Y%m%d')
    payload = {'source': 'survey', 'fetch_date': end.strftime('%Y-%m-%d'),
               'window': {'from': s_str, 'to': e_str},
               'fetch_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
               'count': len(items), 'items': items}
    _save_json(os.path.join(SURVEY_DIR, 'survey_%s.json' % dt), payload)
    _write_latest(SURVEY_DIR, payload, [end.strftime('%Y-%m-%d')])
    return {'source': 'survey', 'count': len(items), 'window': payload['window']}


# ---------------- Tushare 参考数据（解禁/回购/增减持/质押） ----------------

_PLATFORM_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


def _tushare_refresh(func_name, cb=None, **kwargs):
    """调用 fupan_platform/fetch_refdata_tushare.py 的对应刷新函数（懒加载）。"""
    import sys
    if _PLATFORM_DIR not in sys.path:
        sys.path.insert(0, _PLATFORM_DIR)
    import fetch_refdata_tushare
    fn = getattr(fetch_refdata_tushare, func_name)
    if cb is not None:
        return fn(cb=cb, **kwargs)
    return fn(**kwargs)


def fetch_lhb_tushare(days=5, cb=None):
    """龙虎榜优先走 Tushare（top_list/top_inst），失败时回退东财逐股抓取。"""
    try:
        return _tushare_refresh('refresh_lhb', cb=cb, days=days)
    except Exception as e:
        if cb:
            cb(0, 1, 'Tushare 龙虎榜不可用（%s），回退东财' % e)
        return fetch_lhb(days=days, cb=cb)


def fetch_share_float(days=90, cb=None):
    return _tushare_refresh('refresh_share_float', cb=cb, ahead_days=days)


def fetch_repurchase(days=90, cb=None):
    return _tushare_refresh('refresh_repurchase', cb=cb, lookback_days=days)


def fetch_holdertrade(days=90, cb=None):
    return _tushare_refresh('refresh_holdertrade', cb=cb, lookback_days=days)


def fetch_pledge_stat(days=1, cb=None):
    return _tushare_refresh('refresh_pledge_stat', cb=cb)


_FETCHERS = {'lhb': fetch_lhb_tushare, 'ratings': fetch_ratings,
             'announcements': fetch_announcements, 'survey': fetch_survey,
             'share_float': fetch_share_float, 'repurchase': fetch_repurchase,
             'holdertrade': fetch_holdertrade, 'pledge_stat': fetch_pledge_stat}
_FETCH_DEFAULTS = {'lhb': 5, 'ratings': 10, 'announcements': 5, 'survey': 10,
                   'share_float': 90, 'repurchase': 90, 'holdertrade': 90, 'pledge_stat': 1}
_FETCH_MAX = {'lhb': 20, 'ratings': 60, 'announcements': 60, 'survey': 60,
              'share_float': 365, 'repurchase': 365, 'holdertrade': 365, 'pledge_stat': 1}


def fetch(source, days=None, cb=None):
    if source not in _FETCHERS:
        raise ValueError('未知数据源: %s' % source)
    days = int(days or _FETCH_DEFAULTS[source])
    days = max(1, min(days, _FETCH_MAX[source]))
    return _FETCHERS[source](days=days, cb=cb)


def latest(source):
    if source not in SOURCE_BY_ID:
        raise ValueError('未知数据源: %s' % source)
    path = os.path.join(SOURCE_BY_ID[source]['dir'], 'latest.json')
    if not os.path.exists(path):
        return None
    with open(path, encoding='utf-8') as fp:
        return json.load(fp)


def freshness():
    out = []
    for s in SOURCES:
        path = os.path.join(s['dir'], 'latest.json')
        info = {'id': s['id'], 'name': s['name'], 'desc': s['desc'], 'available': False}
        if os.path.exists(path):
            try:
                with open(path, encoding='utf-8') as fp:
                    d = json.load(fp)
                info.update(available=True, fetch_time=d.get('fetch_time'),
                            count=d.get('count'), date=d.get('date') or d.get('fetch_date'),
                            window=d.get('window'), available_dates=d.get('available_dates'))
            except Exception:
                pass
        out.append(info)
    return out


def meta():
    return {'ok': True, 'sources': SOURCES, 'freshness': freshness(),
            'famous_seats': FAMOUS_SEATS, 'news_events': NEWS_EVENTS,
            'note': 'B5/B4 及参考数据为公开端点或 Tushare 抓取的真实数据快照（非实时推送）。'
                    '龙虎榜优先 Tushare top_list/top_inst（失败回退东财）；每日更新会自动刷新参考数据，'
                    '也可在预警中心「更新数据」手动拉取。知名游资以营业部地名短语稳健匹配（券商合并更名后全称可能变化）；'
                    '公告事件为标题关键词推断匹配。财联社端点实测 404，消息面改用巨潮公告。'}
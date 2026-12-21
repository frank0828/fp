# -*- coding: utf-8 -*-
"""个股综合分析 · 数据聚合 + 规则打分 + AI 点评上下文。

超短线 / 打板视角：市场情绪周期 + 涨停/连板/炸板 + 板块地位 + 量价承接 +
技术信号 + 资金消息。所有可选数据源缺失时自动降级并在 sources 标注，
单股分析只强依赖该股日线；其余（面板/龙虎榜/两融/1分钟/TPO 等）均为可选。
"""
import glob
import json
import math
import os
import sys
import threading
import time
from datetime import datetime, timedelta

import pandas as pd

from .. import EXTERNAL_DATA_ROOT  # noqa: F401 （保持与其它服务一致的导入位置）
from . import ai_llm, alert, alert_data, autosel, bkhot, margin, profile, rt, scan, sectors, snapshot, spirit, techsel

PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # fupan_platform/pyapi
PLATFORM_DIR = os.path.dirname(PACKAGE_DIR)                                 # fupan_platform
REPO_ROOT = os.path.dirname(PLATFORM_DIR)                                   # 仓库根
BLOCK_MEMBERS = os.path.join(PLATFORM_DIR, 'jrsds_xuangu', 'block_members.json')
if REPO_ROOT not in sys.path:
    sys.path.append(REPO_ROOT)
try:
    from fupan_platform.autosel import formulas as autosel_formulas
except Exception:  # noqa: BLE001 —— 公式模块缺失时公式命中降级为空
    autosel_formulas = None

_lock = threading.Lock()
_DAILY_MAP = {'ts': 0.0, 'map': {}}
_DAILY_MAP_TTL = 120.0
_BLOCKS = {'mtime': None, 'blocks': {}, 'by_code': {}, 'error': None}
_ANALYSIS_CACHE = {}
ANALYSIS_TTL = 60.0
ANALYSIS_CACHE_MAX = 32

DISCLAIMER = ('以上内容由本地规则、历史数据与（可选）大模型自动生成，仅供复盘参考，'
              '不构成任何投资建议。A 股为 T+1 交易，涨跌停/停牌可能导致无法按计划成交或止损；'
              '股市有风险，决策请独立判断并自担风险。')

PANEL_KEEP = [
    'is_limit_up', 'is_limit_down', 'volume_ratio', 'vol_ratio_5', 'amt_ratio_20', 'turnover_rate',
    'pe_ttm', 'pb', 'total_mv', 'circ_mv', 'DIF', 'DEA', 'MACD', 'K', 'D', 'J',
    'MA5', 'MA10', 'MA20', 'MA60', 'chg5', 'chg10', 'chg20', 'chg60',
    'dev_ma10', 'dev_ma20', 'pos20', 'pos60', 'amplitude', 'mx_prev', 'mx_peak10', 'close_gt_open',
    'bb_bull', 'bb_gap', 'gs_zone', 'gs_gap', 'radar_bull', 'radar_gap',
    'trend_pos_ok', 'trend_pos', 'org_active', 'org_mx', 'five_score',
]

DIM_WEIGHTS = [
    ('env', '市场环境', 20),
    ('strength', '个股强度·涨停基因', 25),
    ('volume', '量价承接', 20),
    ('technical', '技术形态', 15),
    ('capital', '资金消息', 20),
]

STATE_ADJ = {'进攻期': 10, '上升期': 8, '企稳期': 4, '修复期': 4,
             '分歧期': -6, '退潮期': -16, '冰点期': -12}

LIMIT_TIERS = (5, 10, 20, 30)
CONF_CN = {'high': '较高', 'medium': '中等', 'low': '偏低'}

# techsel 条件的多空属性（用于技术面评分；未列出的按中性处理）
_BULL_IDS = {
    'box_break', 'vol_break', 'ma_bull', 'ycs_duotou',
    'macd_gold', 'kdj_gold', 'obv_gold', 'macd_gold2', 'kdj_gold2',
    'macd_gold_low', 'kdj_gold_low', 'macd_gold_zero',
    'cross_ma5', 'cross_ma20', 'cross_ma60', 'cross_ma120', 'cross_ma250',
    'kdj_div', 'skdj_div',
    'pat_yiyang3', 'pat_2needle', 'pat_uptrend', 'pat_barefoot', 'pat_needle', 'pat_engulf',
    'pat_bald', 'pat_marubozu', 'pat_red3', 'pat_morning', 'pat_hammer', 'pat_doji_low',
    'pat_gapup', 'pat_yizi',
    'ycs_short_up', 'ycs_mid_up',
}
_BEAR_IDS = {
    'ma_bear', 'macd_dead', 'kdj_dead', 'obv_dead',
    'macd_dead_zero', 'macd_dead_low', 'kdj_dead_low',
    'pat_upshadow', 'pat_star', 'pat_bigyin', 'pat_crow3', 'pat_evening', 'pat_yinbao',
    'pat_longyang', 'pat_fakeyin',
    'ycs_short_dn', 'ycs_mid_dn',
}


# ---------- 通用小工具 ----------

def _num(v, default=None):
    if v is None:
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(f) or math.isinf(f):
        return default
    return f


def _clamp(x, lo=0.0, hi=100.0):
    return max(lo, min(hi, x))


def _norm_date(s):
    digits = ''.join(ch for ch in str(s or '') if ch.isdigit())
    if len(digits) == 8:
        return '%s-%s-%s' % (digits[:4], digits[4:6], digits[6:8])
    return ''


def _dedupe(lst):
    out = []
    for x in lst:
        if x and x not in out:
            out.append(x)
    return out


def _js_round(x):
    """复刻 JS Math.round(x * 100) / 100（正数四舍五入）。"""
    return math.floor(x * 100 + 0.5) / 100


def _finite(obj):
    """递归清理 NaN/Inf，避免输出 JSON 含非法字面量 NaN/Infinity（前端 JSON.parse 会报错）。"""
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def _bias_of(cid):
    if cid in _BULL_IDS:
        return 'bull'
    if cid in _BEAR_IDS:
        return 'bear'
    return 'neutral'


# ---------- 数据枚举 / 读取 ----------

def _daily_map():
    now = time.time()
    if _DAILY_MAP['map'] and now - _DAILY_MAP['ts'] < _DAILY_MAP_TTL:
        return _DAILY_MAP['map']
    try:
        items = scan._enumerate_daily()
    except Exception:
        items = []
    mp = {}
    for code, name, path in items:
        if code not in mp:
            mp[code] = (name, path)
    _DAILY_MAP['ts'] = now
    _DAILY_MAP['map'] = mp
    return mp


def _block_index():
    try:
        mtime = os.path.getmtime(BLOCK_MEMBERS)
    except OSError:
        return {}, {}, '缺少板块成分文件：block_members.json'
    with _lock:
        if _BLOCKS['mtime'] == mtime and _BLOCKS['blocks']:
            return _BLOCKS['blocks'], _BLOCKS['by_code'], _BLOCKS['error']
    try:
        with open(BLOCK_MEMBERS, encoding='utf-8') as fp:
            d = json.load(fp)
        blocks = d.get('blocks') or {}
        by_code = d.get('codes') or {}
    except Exception as e:  # noqa: BLE001
        return {}, {}, '读取 block_members.json 失败：%s' % e
    with _lock:
        _BLOCKS.update(mtime=mtime, blocks=blocks, by_code=by_code, error=None)
    return blocks, by_code, None


def _read_daily(csv_path):
    df = None
    for enc in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            df = pd.read_csv(csv_path, encoding=enc)
            break
        except Exception:
            df = None
    if df is None or 'timestamps' not in df.columns:
        return pd.DataFrame()
    df = df.copy()
    df['timestamps'] = df['timestamps'].astype(str).str[:10]
    df = df.dropna(subset=['open', 'high', 'low', 'close'])
    df = df[df['close'] > 0].sort_values('timestamps').reset_index(drop=True)
    return df


def _read_indicators(code, name, asof):
    path = os.path.join(scan.DATA_ROOT, '%s_%s' % (code, name), '日线', '%s_daily_indicators.csv' % code)
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_csv(path)
    except Exception:
        return None
    if df.empty:
        return None
    if 'trade_date' in df.columns:
        df['trade_date'] = df['trade_date'].astype(str)
        if asof:
            df = df[df['trade_date'] <= asof.replace('-', '')]
        if df.empty:
            return None
    r = df.iloc[-1].to_dict()
    out = {}
    for k in ('trade_date', 'turnover_rate', 'volume_ratio', 'pe', 'pe_ttm', 'pb',
              'total_share', 'float_share', 'total_mv', 'circ_mv'):
        if k in r:
            out[k] = snapshot._clean_val(r[k])
    raw_td = str(out.get('trade_date') or '')
    nd = _norm_date(raw_td)
    out['trade_date_norm'] = nd
    out['trade_date'] = nd or raw_td
    return out


# ---------- 涨停 / 连板 / 炸板（口径对齐 fupan/server.js calcLimitPools） ----------

def _hit_limit(prev, price):
    for t in LIMIT_TIERS:
        p = _js_round(prev * (1 + t / 100.0))
        if abs(price - p) < 0.005:
            return t
    return 0


def _hit_down(prev, price):
    for t in LIMIT_TIERS:
        p = _js_round(prev * (1 - t / 100.0))
        if abs(price - p) < 0.005:
            return t
    return 0


def _guess_limit_pct(code, name):
    if code[:2] in ('30', '68'):
        return 20
    if code[:1] in ('8', '4'):
        return 30
    if 'ST' in (name or '').upper():
        return 5
    return 10


def _limit_state(code, name, closes, highs):
    n = len(closes)
    close = float(closes[-1]) if n else 0.0
    prev = float(closes[-2]) if n >= 2 else close
    high = float(highs[-1]) if n else 0.0
    pct_chg = round((close / prev - 1) * 100, 2) if prev else 0.0
    up_t = _hit_limit(prev, close) if n >= 2 else 0
    down_t = _hit_down(prev, close) if n >= 2 else 0
    is_up = up_t > 0
    is_down = down_t > 0
    lim_t = up_t if is_up else _guess_limit_pct(code, name)
    up_price = _js_round(prev * (1 + lim_t / 100.0)) if prev else close
    down_price = _js_round(prev * (1 - lim_t / 100.0)) if prev else close
    touched = bool(n >= 2 and high >= up_price - 0.005)
    boards = 0
    if is_up:
        boards = 1
        for k in range(2, min(n - 1, 20) + 1):
            ck = float(closes[n - k])
            ck1 = float(closes[n - k - 1])
            if not ck or not ck1:
                break
            if _hit_limit(ck1, ck) > 0:
                boards += 1
            else:
                break
    broken = bool(touched and not is_up and not is_down)
    dist_up = round((up_price / close - 1) * 100, 2) if close and up_price else None
    return {
        'is_limit_up': bool(is_up), 'is_limit_down': bool(is_down),
        'touched': touched, 'broken': broken, 'boards': boards,
        'limit_pct': lim_t,
        'limit_up_price': round(up_price, 2), 'limit_down_price': round(down_price, 2),
        'next_limit_price': _js_round(close * (1 + lim_t / 100.0)) if close else None,
        'prev_close': round(prev, 2), 'pct_chg': pct_chg,
        'dist_limit_up_pct': dist_up,
        'is_st': 'ST' in (name or '').upper(),
    }


# ---------- 策略公式命中 ----------

def _formula_hits(row, formulas_mod):
    if not row or formulas_mod is None:
        return []
    ops = getattr(formulas_mod, '_OPS', {})
    hits = []
    for item in formulas_mod.FORMULAS:
        ok = True
        for cond in item['conds']:
            col = cond.get('fieldId')
            op = cond.get('op')
            val = cond.get('value')
            v = _num(row.get(col))
            fn = ops.get(op)
            if v is None or fn is None:
                ok = False
                break
            try:
                if not fn(v, val):
                    ok = False
                    break
            except Exception:
                ok = False
                break
        if ok:
            hits.append({'key': item['key'], 'name': item['name']})
    return hits


# ---------- 五维打分 ----------

def _score_env(market, reasons, risks):
    st_data = (market or {}).get('state') or {}
    if not st_data:
        return None
    raw = _num(st_data.get('score'), 50.0)
    scn = str(st_data.get('state_cn') or '')
    score = raw + STATE_ADJ.get(scn, 0)
    d3 = _num(st_data.get('direction_3d'), 0.0)
    score += max(-10.0, min(10.0, d3 / 4.0))
    if scn:
        reasons.append('市场情绪：%s（温度 %.0f，3日方向 %+.1f）' % (scn, raw, d3))
    if st_data.get('allow_tradeable') is False:
        score = min(score, 45.0)
        risks.append('情绪模型判定当前不允许开仓（allow_tradeable=false），短线仓位从严')
    return _clamp(score)


def _score_strength(basic, limit, strength, sector, reasons, risks):
    score = 50.0
    pct = _num(basic.get('pct_chg'), 0.0)
    chg5 = _num(strength.get('chg5'))
    chg20 = _num(strength.get('chg20'))
    pos20 = _num(strength.get('pos20'))
    close = _num(basic.get('close'), 0.0)
    ma20 = _num(strength.get('ma20'))
    ma60 = _num(strength.get('ma60'))
    boards = int(limit.get('boards') or 0)
    if limit.get('is_limit_up'):
        score += 24 + min(12, max(0, boards - 1) * 5)
        if boards > 1:
            reasons.append('今日 %d 连板涨停，身位靠前' % boards)
        else:
            reasons.append('今日首板涨停，短线人气标的')
    elif limit.get('broken'):
        score += 4
        risks.append('盘中触板炸板（涨停价 %.2f 未封住），分歧加大' % (_num(limit.get('limit_up_price'), 0)))
    elif limit.get('is_limit_down'):
        score -= 20
        risks.append('今日跌停，短线形态破坏')
    if chg5 is not None:
        if chg5 >= 25:
            score += 12
            reasons.append('近5日涨幅 %.1f%%，短线强势' % chg5)
        elif chg5 >= 10:
            score += 8
        elif chg5 >= 3:
            score += 4
        elif chg5 <= -10:
            score -= 8
            risks.append('近5日跌幅 %.1f%%，短线走弱' % chg5)
        elif chg5 <= -3:
            score -= 4
    if chg20 is not None:
        if chg20 >= 50:
            score += 8
            reasons.append('近20日涨幅 %.1f%%，趋势强' % chg20)
        elif chg20 >= 20:
            score += 5
        elif chg20 <= -20:
            score -= 8
            risks.append('近20日跌幅 %.1f%%，弱势明显' % chg20)
        elif chg20 <= -8:
            score -= 4
    if pos20 is not None:
        if pos20 >= 85:
            score += 5
        elif pos20 <= 15:
            score -= 4
    primary = (sector or {}).get('primary') or {}
    spct = _num(primary.get('pct'))
    if spct is not None and primary.get('name'):
        diff = pct - spct
        if diff >= 2:
            score += 4
            reasons.append('强于主板块「%s」（板块 %.2f%%，个股 %.2f%%）' % (primary.get('name'), spct, pct))
        elif diff <= -2:
            score -= 3
    lim_cnt = _num((sector or {}).get('limit_up_count'))
    if lim_cnt is not None and lim_cnt >= 3 and limit.get('is_limit_up'):
        score += 2
    if ma20 and ma60 and close > ma20 > ma60:
        score += 3
    return _clamp(score)


def _score_volume(basic, strength, reasons, risks):
    score = 50.0
    pct = _num(basic.get('pct_chg'), 0.0)
    vr = _num(strength.get('vol_ratio'))
    turnover = _num(basic.get('turnover_rate'))
    amount_yi = _num(basic.get('amount_yi'))
    close = _num(basic.get('close'), 0.0)
    ma10 = _num(strength.get('ma10'))
    ma20 = _num(strength.get('ma20'))
    if vr is not None:
        if vr >= 2.5:
            score += 10
            reasons.append('量比 %.2f，明显放量' % vr)
        elif vr >= 1.3:
            score += 6
            reasons.append('量比 %.2f，温和放量' % vr)
        elif vr < 0.5:
            score -= 6
        elif vr < 0.8:
            score -= 2
        if pct >= 3 and vr >= 1.5:
            score += 8
        if pct <= -4 and vr >= 1.5:
            score -= 12
            risks.append('放量长阴（跌 %.1f%%，量比 %.2f），抛压沉重' % (pct, vr))
        if pct <= 0.5 and vr <= 0.8 and ma10 and ma20 and close >= ma20 and close >= ma10 * 0.97:
            score += 4
            reasons.append('缩量回踩，抛压有限')
    if turnover is not None:
        if turnover >= 25:
            score -= 2
            risks.append('换手率 %.1f%% 过高，筹码博弈激烈' % turnover)
        elif turnover >= 5:
            score += 4
            reasons.append('换手率 %.1f%%，交投活跃' % turnover)
        elif turnover < 1:
            score -= 5
            risks.append('换手率仅 %.2f%%，流动性偏弱' % turnover)
    if amount_yi is not None:
        if amount_yi < 0.5:
            score -= 4
            risks.append('成交额仅 %.2f 亿元，流动性不足' % amount_yi)
        elif amount_yi >= 5:
            score += 3
    amp = _num(strength.get('amplitude'))
    if amp is not None and amp >= 15:
        score -= 3
        risks.append('当日振幅 %.1f%%，分时波动大' % amp)
    return _clamp(score)


def _score_technical(close, strength, signals, reasons, risks):
    tech = (signals or {}).get('techsel') or []
    bull = [t['name'] for t in tech if t.get('bias') == 'bull']
    bear = [t['name'] for t in tech if t.get('bias') == 'bear']
    score = 50.0 + min(22.0, len(bull) * 4.0) - min(28.0, len(bear) * 5.0)
    if bull:
        reasons.append('技术信号偏多：%s' % '、'.join(bull[:5]))
    if bear:
        risks.append('技术信号偏空：%s' % '、'.join(bear[:5]))
    ma5 = _num(strength.get('ma5'))
    ma10 = _num(strength.get('ma10'))
    ma20 = _num(strength.get('ma20'))
    dev = _num(strength.get('dev_ma20'))
    if close and ma20:
        score += 4 if close > ma20 else -4
    if ma5 and ma10 and ma20:
        if ma5 > ma10 > ma20:
            score += 5
        elif ma5 < ma10 < ma20:
            score -= 5
    if dev is not None:
        if dev > 15:
            score -= 5
            risks.append('股价偏离20日线 +%.1f%%，乖离过大易回踩' % dev)
        elif dev < -12:
            score += 2
    return _clamp(score)


def _score_capital(funds, reasons, risks):
    funds = funds or {}
    lhb = funds.get('lhb') or {}
    records = lhb.get('records') or []
    margin_d = funds.get('margin') or {}
    anns = (funds.get('announcements') or {}).get('items') or []
    ratings = (funds.get('ratings') or {}).get('items') or []
    surveys = (funds.get('survey') or {}).get('items') or []
    alerts = (funds.get('alerts') or {}).get('items') or []
    spirit_d = funds.get('spirit') or {}
    tpo = funds.get('profile') or {}
    unlock_items = (funds.get('unlock') or {}).get('items') or []
    repo_items = (funds.get('repurchase') or {}).get('items') or []
    ht_items = (funds.get('holdertrade') or {}).get('items') or []
    pledge_item = (funds.get('pledge') or {}).get('item') or {}
    has_any = bool(records or margin_d.get('available') or anns or ratings or surveys or alerts
                   or unlock_items or repo_items or ht_items or pledge_item
                   or (spirit_d.get('available') and spirit_d.get('count')) or tpo.get('available'))
    if not has_any:
        return None
    score = 50.0
    if records:
        rec = records[0]
        nb = _num(rec.get('net_buy_wan'), 0.0)
        if nb >= 5000:
            score += 14
            reasons.append('龙虎榜净买入 %.0f 万，资金抢筹' % nb)
        elif nb >= 1000:
            score += 8
            reasons.append('龙虎榜净买入 %.0f 万' % nb)
        elif nb <= -3000:
            score -= 12
            risks.append('龙虎榜净卖出 %.0f 万' % abs(nb))
        elif nb <= -500:
            score -= 5
            risks.append('龙虎榜净卖出 %.0f 万' % abs(nb))
        inst = _num(rec.get('inst_net_wan'), 0.0)
        if inst > 0:
            score += 4
            reasons.append('机构席位净买 %.0f 万' % inst)
        elif inst < 0:
            score -= 4
            risks.append('机构席位净卖 %.0f 万' % abs(inst))
        famous = rec.get('famous_seats') or []
        fbuy = [f for f in famous if f.get('side') == 'buy']
        fsell = [f for f in famous if f.get('side') == 'sell']
        if fbuy:
            score += 5
            reasons.append('知名游资席位买入：%s' % '、'.join(str(f.get('name')) for f in fbuy[:2]))
        if fsell:
            score -= 4
            risks.append('知名游资席位卖出：%s' % '、'.join(str(f.get('name')) for f in fsell[:2]))
    if margin_d.get('available') and margin_d.get('eligible'):
        n5 = _num(margin_d.get('netbuy5'))
        if n5 is not None:
            if n5 > 0:
                score += min(8.0, 2.0 + n5 / 5e7 * 3.0)
                reasons.append('近5日融资净买入 %.2f 亿元' % (n5 / 1e8))
            elif n5 < 0:
                score -= min(8.0, 2.0 + abs(n5) / 5e7 * 3.0)
                risks.append('近5日融资净卖出 %.2f 亿元' % (abs(n5) / 1e8))
    today = datetime.now().date()
    for u in unlock_items:
        try:
            fd = datetime.strptime(str(u.get('float_date') or '')[:10], '%Y-%m-%d').date()
        except ValueError:
            continue
        days_left = (fd - today).days
        ratio_u = _num(u.get('float_ratio'), 0.0) or 0.0
        if 0 <= days_left <= 30 and ratio_u >= 3:
            score -= min(8.0, 2.0 + ratio_u * 0.3)
            risks.append('%d 天后解禁 %.2f%%（%s）' % (days_left, ratio_u, u.get('float_date')))
            break
    if repo_items:
        r0 = repo_items[0]
        proc = str(r0.get('proc') or '')
        amt = _num(r0.get('amount_wan'), 0.0) or 0.0
        if amt > 0:
            if any(k in proc for k in ('完成', '实施', '股东大会')):
                score += min(6.0, 2.0 + amt / 50000)
                reasons.append('近期回购%s %.0f 万元' % (proc, amt))
            elif '预案' in proc:
                score += min(4.0, 1.0 + amt / 50000)
                reasons.append('披露回购预案 %.0f 万元' % amt)
    recent_ht = [x for x in ht_items
                 if str(x.get('ann_date') or '') >= (today - timedelta(days=30)).isoformat()]
    if recent_ht:
        h0 = recent_ht[0]
        ratio_h = abs(_num(h0.get('change_ratio'), 0.0) or 0.0)
        hname = str(h0.get('holder_name') or '')[:20]
        if h0.get('in_de') == 'DE' and ratio_h >= 0.5:
            score -= min(8.0, 2.0 + ratio_h * 0.5)
            risks.append('股东减持 %.2f%%（%s）' % (ratio_h, hname))
        elif h0.get('in_de') == 'IN' and ratio_h >= 0.5:
            score += min(5.0, 1.5 + ratio_h * 0.4)
            reasons.append('股东增持 %.2f%%（%s）' % (ratio_h, hname))
    if pledge_item:
        pr = _num(pledge_item.get('pledge_ratio'), 0.0) or 0.0
        if pr >= 50:
            score -= min(6.0, 2.0 + (pr - 50) / 10.0)
            risks.append('股东质押比例 %.2f%%（%s）' % (pr, pledge_item.get('end_date')))
    pos_ev, neg_ev, ev_names = 0, 0, []
    for a in anns:
        title = str(a.get('title') or '')
        for ev in a.get('events') or []:
            eid = ev.get('id')
            if eid in ('contract', 'reorg', 'buyback', 'holder_buy'):
                pos_ev += 4
                ev_names.append(str(ev.get('name')))
            elif eid in ('subsidy', 'exec_buy', 'policy'):
                pos_ev += 3
                ev_names.append(str(ev.get('name')))
            elif eid == 'holder_sell':
                neg_ev += 6
                risks.append('公告事件：%s（%s）' % (ev.get('name'), title[:28]))
            elif eid == 'exec_change':
                neg_ev += 2
    if pos_ev:
        score += min(12, pos_ev)
        reasons.append('公告利好：%s' % '、'.join(ev_names[:3]))
    if neg_ev:
        score -= min(12, neg_ev)
    buy_ratings = [r for r in ratings if any(k in str(r.get('rating') or '') for k in ('买入', '增持', '推荐', '强烈'))]
    sell_ratings = [r for r in ratings if any(k in str(r.get('rating') or '') for k in ('减持', '卖出', '回避'))]
    if len(buy_ratings) >= 2:
        score += 5
        reasons.append('近期 %d 家机构给出买入/增持评级' % len(buy_ratings))
    elif len(buy_ratings) == 1:
        score += 2
    if sell_ratings:
        score -= 4
        risks.append('研报出现减持/卖出评级')
    if surveys:
        score += min(4, len(surveys) * 2)
        reasons.append('近期有机构调研（%d 条）' % len(surveys))
    if spirit_d.get('available'):
        counts = spirit_d.get('counts') or {}
        up_n = sum(int(_num(counts.get(k), 0)) for k in ('surge', 'volspike', 'newhigh'))
        dn_n = sum(int(_num(counts.get(k), 0)) for k in ('plunge', 'newlow'))
        diff = up_n - dn_n
        if diff > 0:
            score += min(4, diff)
            reasons.append('盘中异动偏多（急涨/放量/新高 %d 次）' % up_n)
        elif diff < 0:
            score -= min(4, -diff)
            risks.append('盘中异动偏空（急跌/新低 %d 次）' % dn_n)
    return _clamp(score)


def _style_of(limit, strength, close):
    boards = int(limit.get('boards') or 0)
    if boards >= 2:
        return '连板接力'
    if limit.get('is_limit_up'):
        return '首板打板'
    if limit.get('broken'):
        return '炸板反包观察'
    ma5 = _num(strength.get('ma5'))
    ma10 = _num(strength.get('ma10'))
    ma20 = _num(strength.get('ma20'))
    vr = _num(strength.get('vol_ratio'), 0.0)
    high20_prev = _num(strength.get('high20_prev'))
    chg20 = _num(strength.get('chg20'))
    dev = _num(strength.get('dev_ma20'))
    if close and high20_prev and close > high20_prev and vr >= 1.2:
        return '强势突破'
    if close and ma5 and ma10 and ma20:
        if close >= ma20 and dev is not None and -1 <= dev <= 6 and close <= ma5 * 1.03:
            return '回踩低吸'
        if chg20 is not None and chg20 <= -20 and close < ma20 * 0.88:
            return '超跌反抽'
        if close > ma5 > ma10 > ma20:
            return '趋势跟随'
    return '观望等待'


def _build_advice(data):
    """超短线/打板视角规则引擎：五维加权 + 加减分 + 买卖建议。"""
    basic = data['basic']
    limit = data['limit']
    strength = data['strength']
    market = data['market']
    signals = data['signals']
    autosel_info = data.get('autosel')
    sector = data.get('sector') or {}
    fundamentals = data.get('funds_news') or {}
    sources = data.get('sources') or {}

    close = _num(basic.get('close'), 0.0)
    pct = _num(basic.get('pct_chg'), 0.0)
    ma5 = _num(strength.get('ma5'))
    ma10 = _num(strength.get('ma10'))
    ma20 = _num(strength.get('ma20'))
    high20_prev = _num(strength.get('high20_prev'))
    high60 = _num(strength.get('high60'))
    vr = _num(strength.get('vol_ratio'))
    reasons, risks = [], []

    scores = {
        'env': _score_env(market, reasons, risks),
        'strength': _score_strength(basic, limit, strength, sector, reasons, risks),
        'volume': _score_volume(basic, strength, reasons, risks),
        'technical': _score_technical(close, strength, signals, reasons, risks),
        'capital': _score_capital(fundamentals, reasons, risks),
    }
    dims, num, den = [], 0.0, 0.0
    for key, name, weight in DIM_WEIGHTS:
        sc = scores.get(key)
        avail = sc is not None
        dims.append({'key': key, 'name': name,
                     'score': None if sc is None else round(sc, 1), 'weight': weight, 'available': avail})
        if avail:
            num += sc * weight
            den += weight
    total = (num / den) if den else 50.0

    extra_reasons, extra_risks = [], []
    adj = 0.0
    if autosel_info:
        if autosel_info.get('in_pick'):
            grade = str(autosel_info.get('grade') or '')
            adj += 8.0
            extra_reasons.append('入选每日自动选股推荐（%s 级，评分 %.1f）'
                                 % (grade or '-', _num(autosel_info.get('score'), 0)))
            if grade == 'A':
                adj += 4.0
        elif autosel_info.get('in_watch'):
            adj += 4.0
            extra_reasons.append('进入每日自动选股观察池（评分 %.1f）' % _num(autosel_info.get('score'), 0))
    preset_hits = [str(x) for x in ((signals.get('formulas') or {}).get('preset') or [])]
    for nm in preset_hits:
        adj += 4.0
        extra_reasons.append('命中策略选股预设公式：%s' % nm)
    if len(preset_hits) >= 2:
        adj += 1.0
    fhits = (signals.get('formulas') or {}).get('hits') or []
    if len(fhits) >= 2:
        adj += min(6.0, 2.0 + (len(fhits) - 2) * 2.0)
        extra_reasons.append('命中 %d 条策略公式（%s）'
                             % (len(fhits), '、'.join(str(h.get('name')) for h in fhits[:3])))
    elif len(fhits) == 1 and not preset_hits:
        adj += 1.0
    if basic.get('is_st'):
        adj -= 15.0
        extra_risks.append('名称含 ST/风险警示，涨跌停幅度受限且有退市风险，谨慎参与')
    if limit.get('broken'):
        adj -= 6.0
    pos20 = _num(strength.get('pos20'))
    if pos20 is not None and pos20 >= 92 and not limit.get('is_limit_up'):
        adj -= 5.0
        extra_risks.append('20日位置 %.0f%% 处阶段高位，拥挤度偏高' % pos20)
    if close and ma10 and ma20 and close < ma10 and close < ma20:
        adj -= 8.0
        extra_risks.append('收盘跌破 MA10（%.2f）与 MA20（%.2f），短线趋势转弱' % (ma10, ma20))
    if pct <= -5 and vr is not None and vr >= 1.5:
        adj -= 6.0
    dims_as = (autosel_info or {}).get('dims') or {}
    crowd = _num(dims_as.get('crowd'))
    if crowd is not None and crowd < 60:
        adj -= 4.0
        extra_risks.append('自动选股拥挤度维度仅 %.0f 分，资金拥挤' % crowd)
    if (sources.get('daily') or {}).get('stale_vs_market'):
        adj -= 5.0
        extra_risks.append('该股日线最新日期落后全市场最新交易日（可能停牌或数据未更新）')
    total = _clamp(total + adj)
    score = round(total, 1)

    market_state = (market or {}).get('state') or {}
    allow = market_state.get('allow_tradeable') is not False
    is_breakout = bool(high20_prev and close > high20_prev and (vr or 0) >= 1.5)
    if score >= 72 and (limit.get('is_limit_up') or int(limit.get('boards') or 0) >= 2 or is_breakout):
        verdict = '打板关注'
    elif score >= 58:
        verdict = '低吸关注'
    elif score >= 45:
        verdict = '观察'
    else:
        verdict = '回避'
    if not allow:
        if verdict == '打板关注':
            verdict = '低吸关注'
            extra_reasons.append('情绪模型不允许开仓，评级由「打板关注」降级为「低吸关注」')
        elif verdict == '低吸关注':
            verdict = '观察'
            extra_reasons.append('情绪模型不允许开仓，评级由「低吸关注」降级为「观察」')
    if basic.get('is_st') and verdict in ('打板关注', '低吸关注'):
        verdict = '观察'
        extra_reasons.append('ST 标的风险偏高，评级下调为「观察」')

    state_conf = str(market_state.get('confidence') or '').lower()
    if not market_state:
        confidence = 'low'
    elif state_conf == 'low' or not allow:
        confidence = 'low'
    elif state_conf == 'high':
        confidence = 'high' if (score >= 65 or score <= 35) else 'medium'
    else:
        confidence = 'medium'
    if (sources.get('panel') or {}).get('ok') is False and confidence == 'high':
        confidence = 'medium'

    style = _style_of(limit, strength, close)

    limit_up_price = _num(limit.get('limit_up_price'))
    limit_pct = _num(limit.get('limit_pct'), 10.0)
    next_limit = _num(limit.get('next_limit_price'))
    if not next_limit and close:
        next_limit = _js_round(close * (1 + limit_pct / 100.0))

    # ---- 参考买点 ----
    if verdict == '打板关注':
        if limit.get('is_limit_up'):
            low = round(close * 1.02, 2) if close else None
            high = round(close * 1.06, 2) if close else None
            buy_text = ('次日竞价高开 2%%~6%%（%s~%s）且竞价量能配合时考虑接力/打板确认；'
                        '一字板或高开 >7%% 不追；涨停价参考 %s'
                        % (_fmt(low), _fmt(high), _fmt(limit_up_price)))
        elif limit.get('broken'):
            low = high = limit_up_price
            buy_text = ('仅关注次日回封涨停价 %s 的确认机会（开板后放量回封），不回封不参与'
                        % _fmt(limit_up_price))
        else:
            low = round(close * 0.98, 2) if close else None
            high = round(close * 1.02, 2) if close else None
            buy_text = '放量突破确认后打板/半路参与；或回踩 %s~%s 企稳低吸，跌破分时均线不追' % (_fmt(low), _fmt(high))
    elif verdict == '低吸关注':
        if limit.get('broken') and limit_up_price:
            low = high = limit_up_price
            buy_text = '仅关注次日回封涨停价 %s 的确认机会，不回封不参与' % _fmt(limit_up_price)
        else:
            refs = sorted([m for m in (ma5, ma10, ma20) if m and m > 0])
            low = round(refs[0] * 0.99, 2) if refs else (round(close * 0.96, 2) if close else None)
            high = round(refs[1], 2) if len(refs) >= 2 else (round(refs[0], 2) if refs else (round(close * 1.01, 2) if close else None))
            if high and close and high > close * 1.03:
                high = round(close * 1.01, 2)
            if low and high and low > high:
                low = round(high * 0.97, 2)
            buy_text = '回踩 MA5/MA10（%s~%s）分批低吸，不追高；放量站上 MA5 可加仓' % (_fmt(low), _fmt(high))
    elif verdict == '观察':
        low = high = None
        buy_text = '暂不主动买入，等待放量突破或回踩企稳信号'
    else:
        low = high = None
        buy_text = '不建议参与；已有持仓逢反抽减仓'
    buy_zone = {'low': low, 'high': high, 'text': buy_text}

    # ---- 止损 / 失效 ----
    if verdict in ('打板关注', '低吸关注'):
        if limit.get('is_limit_up'):
            cand = [m for m in (ma5, close * 0.94) if m and m > 0]
            stop_price = round(max(cand), 2) if cand else None
            stop_text = ('收盘跌破 %s 或较买入价回落 4%% 硬止损；次日开板不回封即离场'
                         '（T+1 无法当日纠错，需控仓）' % _fmt(stop_price))
        elif limit.get('broken'):
            stop_price = round(close * 0.95, 2) if close else None
            stop_text = '跌破 %s 或次日未能回封涨停即止损' % _fmt(stop_price)
        else:
            base = [m for m in (ma10, ma20) if m and m > 0]
            stop_price = round(min(base), 2) if base else (round(close * 0.96, 2) if close else None)
            if stop_price and close and stop_price >= close:
                stop_price = round(close * 0.96, 2)
            stop_text = '收盘跌破 %s（MA10/MA20 支撑）或较买入价回落 4%% 止损' % _fmt(stop_price)
    elif verdict == '观察':
        stop_price = round(ma20, 2) if ma20 else None
        stop_text = ('若参与，跌破 %s 视为失效；当前以观望为主' % _fmt(stop_price)) if stop_price else '观望，暂无明确止损位'
    else:
        stop_price = None
        stop_text = '回避，不建议设置买点'
    stop_pct = round((stop_price / close - 1) * 100, 2) if stop_price and close else None
    stop_loss = {'price': stop_price, 'pct': stop_pct, 'text': stop_text}

    # ---- 压力 / 目标 ----
    r1 = None
    if high20_prev and close and high20_prev > close:
        r1 = high20_prev
    elif limit.get('is_limit_up') and next_limit:
        r1 = next_limit
    elif close:
        r1 = round(close * 1.08, 2)
    r2 = None
    if high60 and r1 and high60 > r1:
        r2 = high60
    elif r1:
        r2 = round(r1 * 1.08, 2)
    parts = []
    if limit.get('is_limit_up') and next_limit:
        parts.append('次日涨停价 %s' % _fmt(next_limit))
    if r1:
        parts.append('第一压力 %s（前高/前20日高点附近）' % _fmt(r1))
    if r2:
        parts.append('第二压力 %s（前60日高/整数关口附近）' % _fmt(r2))
    target = {
        'r1': round(r1, 2) if r1 else None,
        'r2': round(r2, 2) if r2 else None,
        'upside_pct': round((r1 / close - 1) * 100, 2) if r1 and close else None,
        'text': '；'.join(parts) or '暂无明确压力位',
    }

    # ---- 仓位 ----
    if not allow:
        position = '情绪模型不允许开仓：仅观察，不新开仓（原有持仓逢强减仓）'
    elif verdict == '打板关注':
        position = '≤2 成仓位试探，次日按竞价强弱决定去留，不重仓过夜'
    elif verdict == '低吸关注':
        position = '≤2 成，分批低吸；单票仓位不超过总资金 20%'
    elif verdict == '观察':
        position = '0~1 成观察仓或空仓等待右侧确认'
    else:
        position = '不参与；已有持仓逢反弹减仓'

    # ---- 次日三情景 ----
    stop_txt = _fmt(stop_price or (close * 0.95 if close else None))
    if limit.get('is_limit_up'):
        act_high = ('高开超预期：竞价放量且不破分时均线可持有待封板；冲板不封或跌破分时均线减仓；'
                    '空仓者高开 >7% 不追')
        act_flat = '平开/小幅高开看承接：放量上攻可小仓接力，冲高回落跌破昨收（%s）离场' % _fmt(close)
        act_low = '低开走弱：跌破 %s 或反抽无力即止损；T+1 无法当日纠错，不抄底' % stop_txt
    elif limit.get('broken'):
        act_high = '高开反包可轻仓跟随，不能回封涨停（%s）则冲高兑现' % _fmt(limit_up_price)
        act_flat = '平开震荡观察能否回封，量能不配合不参与'
        act_low = '低开或继续走弱直接回避，跌破 %s 止损' % stop_txt
    else:
        act_high = '高开放量走强可轻仓跟随，冲高回落跌破开盘价减仓；不追超过 5% 的溢价'
        act_flat = '平开观察能否放量站上 MA5（%s），站稳可低吸，否则继续观望' % _fmt(ma5 or close)
        act_low = '低开跌破 %s 或反抽无量则离场，空仓不抄底' % stop_txt
    next_day = [
        {'key': 'high', 'label': '高开（>+3%）', 'action': act_high},
        {'key': 'flat', 'label': '平开（-2%~+3%）', 'action': act_flat},
        {'key': 'low', 'label': '低开（<-2%）', 'action': act_low},
    ]

    # ---- 失效条件 ----
    inval = []
    if autosel_info and autosel_info.get('invalidate_if'):
        inval.append('自动选股失效条件：%s' % autosel_info['invalidate_if'])
    if stop_price:
        inval.append('收盘跌破 %s' % _fmt(stop_price))
    if limit.get('broken') and limit_up_price:
        inval.append('炸板未能回封涨停（%s）' % _fmt(limit_up_price))
    if not allow:
        inval.append('情绪模型转为允许开仓前不追高')
    inval.append('次日放量跌破 MA5（%s）或出现放量长阴' % _fmt(ma5 or close))

    return {
        'verdict': verdict,
        'score': score,
        'confidence': confidence,
        'confidence_cn': CONF_CN.get(confidence, confidence),
        'style': style,
        'dims': dims,
        'weights_used': round(den, 1),
        'buy_zone': buy_zone,
        'stop_loss': stop_loss,
        'target': target,
        'position': position,
        'next_day': next_day,
        'reasons': _dedupe(extra_reasons + reasons)[:10],
        'risks': _dedupe(extra_risks + risks)[:10],
        'invalidations': _dedupe(inval),
        'disclaimer': DISCLAIMER,
    }


def _fmt(v, nd=2):
    x = _num(v)
    if x is None:
        return '-'
    return ('%.' + str(nd) + 'f') % x


# ---------- 资金 / 消息数据源（全部可选，缺失自动降级） ----------

def _read_json_file(path):
    try:
        with open(path, encoding='utf-8') as fp:
            return json.load(fp)
    except Exception:
        return None


def _funds_lhb(code):
    res = {'available': False, 'count': 0, 'records': [], 'latest_date': '', 'note': ''}
    try:
        files = sorted(glob.glob(os.path.join(alert_data.LHB_DIR, 'lhb_*.json')), reverse=True)[:12]
    except Exception:
        files = []
    records = []
    latest_date = ''
    for path in files:
        d = _read_json_file(path)
        if not isinstance(d, dict):
            continue
        if not latest_date:
            latest_date = str(d.get('date') or '')
        for s in d.get('stocks') or []:
            if str(s.get('code') or '').zfill(6) != code:
                continue
            sb = sorted(s.get('seats_buy') or [], key=lambda x: _num(x.get('net_wan'), 0.0), reverse=True)[:5]
            ss = sorted(s.get('seats_sell') or [], key=lambda x: _num(x.get('net_wan'), 0.0))[:5]
            records.append({
                'date': d.get('date') or '',
                'name': s.get('name') or '',
                'reason': s.get('reason') or '',
                'close': _num(s.get('close')),
                'change_pct': _num(s.get('change_pct')),
                'net_buy_wan': _num(s.get('net_buy_wan')),
                'buy_wan': _num(s.get('buy_wan')),
                'sell_wan': _num(s.get('sell_wan')),
                'turnover_pct': _num(s.get('turnover_pct')),
                'inst_net_wan': _num(s.get('inst_net_wan')),
                'has_inst_buy': bool(s.get('has_inst_buy')),
                'famous_seats': s.get('famous_seats') or [],
                'top_buy': [{'name': x.get('name'), 'net_wan': _num(x.get('net_wan')),
                             'inst': bool(x.get('inst')), 'famous': x.get('famous') or []} for x in sb],
                'top_sell': [{'name': x.get('name'), 'net_wan': _num(x.get('net_wan')),
                              'inst': bool(x.get('inst')), 'famous': x.get('famous') or []} for x in ss],
            })
            break
    if records:
        res.update(available=True, count=len(records), records=records, latest_date=latest_date,
                   note='近 %d 次龙虎榜记录（最近 %s）' % (len(records), records[0].get('date')))
    elif latest_date:
        res.update(available=True, latest_date=latest_date,
                   note='本地已抓取龙虎榜（最近 %s），该股近 %d 个交易日未上榜' % (latest_date, len(files)))
    else:
        res['note'] = '本地暂无龙虎榜数据（需在预警中心抓取或执行每日更新）'
    return res


def _funds_alert_source(source, code, limit):
    res = {'available': False, 'items': [], 'count': 0, 'fetch_date': None, 'note': ''}
    try:
        data = alert_data.latest(source)
    except Exception as e:  # noqa: BLE001
        res['note'] = '读取 %s 数据失败：%s' % (source, e)
        return res
    if not data:
        res['note'] = '本地暂无 %s 数据（需先在预警中心抓取一次）' % source
        return res
    raw = data.get('items') or data.get('stocks') or []
    res['available'] = True
    res['fetch_date'] = data.get('fetch_date') or data.get('date') or ''
    items = []
    for it in raw:
        if str(it.get('code') or '').zfill(6) != code:
            continue
        if source == 'ratings':
            items.append({
                'publish_date': it.get('publish_date') or '',
                'org': it.get('org') or '',
                'rating': it.get('rating') or '',
                'rating_change': it.get('rating_change') or '',
                'title': it.get('title') or '',
                'industry': it.get('industry') or '',
            })
        elif source == 'announcements':
            evs = []
            news_by_id = getattr(alert_data, 'NEWS_BY_ID', {}) or {}
            for eid in it.get('events') or []:
                ev = news_by_id.get(eid) or {}
                evs.append({'id': eid, 'name': ev.get('name') or str(eid)})
            items.append({
                'date': it.get('date') or '',
                'title': it.get('title') or '',
                'url': it.get('url') or '',
                'events': evs,
            })
        else:  # survey
            items.append({
                'date': it.get('date') or it.get('notice_date') or '',
                'notice_date': it.get('notice_date') or '',
                'org_type': it.get('org_type') or '',
                'org_name': it.get('org_name') or '',
                'num_orgs': _num(it.get('num_orgs')),
                'receive_object': it.get('receive_object') or '',
                'receive_way': it.get('receive_way') or '',
            })
    items = items[:limit]
    res['items'] = items
    res['count'] = len(items)
    if not items:
        res['note'] = '近期无该股记录'
    return res


def _funds_alerts(code):
    res = {'available': False, 'items': [], 'count': 0, 'note': ''}
    try:
        if not os.path.exists(alert.RESULTS_PATH):
            res['note'] = '本地暂无预警中心结果'
            return res
        data = alert.results_list(limit=500)
    except Exception as e:  # noqa: BLE001
        res['note'] = '读取预警中心失败：%s' % e
        return res
    res['available'] = True
    items = []
    for r in data.get('results') or []:
        if str(r.get('code') or '').zfill(6) != code:
            continue
        items.append({
            'id': r.get('id'), 'config_name': r.get('config_name'), 'type': r.get('type'),
            'date': r.get('date'), 'title': r.get('title'), 'detail': r.get('detail'),
            'value': r.get('value'), 'read': bool(r.get('read')),
        })
    items = items[:10]
    res['items'] = items
    res['count'] = len(items)
    if not items:
        res['note'] = '预警中心暂无该股命中'
    return res


def _funds_margin(code, asof=None):
    res = {'available': False, 'eligible': None, 'netbuy5': None, 'netbuy10': None,
           'rzye': None, 'date': None, 'days': 0, 'source': '', 'note': ''}
    try:
        meta = margin._load_meta()
        if isinstance(meta, dict):
            rec = (meta.get('codes') or {}).get(code)
            if isinstance(rec, dict):
                res['eligible'] = rec.get('eligible')
    except Exception:
        pass
    df = None
    source = ''
    try:
        df = margin._load_snapshot(code)
        if df is not None and not df.empty:
            source = 'Tushare 两融每日快照'
            res['eligible'] = True
    except Exception:
        df = None
    if df is None or getattr(df, 'empty', True):
        try:
            df = margin._load_cache(code)
            if df is not None and not df.empty:
                source = '东财两融按需缓存'
        except Exception:
            df = None
    if df is None or getattr(df, 'empty', True):
        try:
            snap_meta = margin._snapshot_meta() or {}
            has_snap = bool(snap_meta.get('date') or snap_meta.get('latest_key'))
        except Exception:
            has_snap = False
        res['note'] = ('该股不在两融标的范围（本地 Tushare 每日快照无记录）' if has_snap
                       else '本地暂无该股两融数据（Tushare 每日快照未抓取，东财缓存也未抓取）')
        return res
    d = df.copy()
    if 'date' in d.columns:
        d['date'] = d['date'].astype(str).str[:10]
        if asof:
            d = d[d['date'] <= asof]
        d = d.sort_values('date')
    if d.empty:
        res['note'] = '两融数据中无截止日之前的数据'
        return res

    def _col(name):
        if name not in d.columns:
            return []
        return [x for x in pd.to_numeric(d[name], errors='coerce').tolist() if x == x]

    net = _col('rzjme')
    bal = _col('rzye')
    res.update(
        available=True,
        date=str(d['date'].iloc[-1]) if 'date' in d.columns else None,
        days=len(net),
        netbuy5=round(sum(net[-5:]), 2) if net else None,
        netbuy10=round(sum(net[-10:]), 2) if net else None,
        rzye=bal[-1] if bal else None,
        source=source,
    )
    return res


def _funds_refdata(code):
    """Tushare 参考数据（解禁 / 回购 / 增减持 / 质押）：按个股过滤，供资金消息卡与打分使用。"""
    res = {
        'unlock': {'available': False, 'count': 0, 'items': [], 'note': '本地暂无解禁数据（需执行参考数据抓取）'},
        'repurchase': {'available': False, 'count': 0, 'items': [], 'note': '本地暂无回购数据（需执行参考数据抓取）'},
        'holdertrade': {'available': False, 'count': 0, 'items': [], 'note': '本地暂无增减持数据（需执行参考数据抓取）'},
        'pledge': {'available': False, 'count': 0, 'item': None, 'note': '本地暂无质押数据（需执行参考数据抓取）'},
    }
    today = datetime.now().strftime('%Y-%m-%d')
    end = (datetime.now() + timedelta(days=90)).strftime('%Y-%m-%d')

    try:
        data = alert_data.latest('share_float')
    except Exception:
        data = None
    if data:
        items = []
        for it in data.get('items') or []:
            if str(it.get('code') or '').zfill(6) != code:
                continue
            fd = str(it.get('float_date') or '')[:10]
            if fd and (fd < today or fd > end):
                continue
            items.append({
                'float_date': fd,
                'float_share_wan': _num(it.get('float_share_wan'), 0.0),
                'float_ratio': _num(it.get('float_ratio'), 0.0),
                'holders': it.get('holders') or '',
                'share_types': it.get('share_types') or '',
            })
        items.sort(key=lambda x: x.get('float_date') or '')
        res['unlock'] = {'available': True, 'count': len(items), 'items': items[:10], 'note': ''}

    try:
        data = alert_data.latest('repurchase')
    except Exception:
        data = None
    if data:
        items = []
        for it in data.get('items') or []:
            if str(it.get('code') or '').zfill(6) != code:
                continue
            items.append({
                'ann_date': it.get('ann_date') or '',
                'end_date': it.get('end_date') or '',
                'proc': it.get('proc') or '',
                'exp_date': it.get('exp_date') or '',
                'vol': _num(it.get('vol'), 0.0),
                'amount_wan': _num(it.get('amount_wan'), 0.0),
                'high_limit': _num(it.get('high_limit')),
                'low_limit': _num(it.get('low_limit')),
            })
        items.sort(key=lambda x: x.get('ann_date') or '', reverse=True)
        res['repurchase'] = {'available': True, 'count': len(items), 'items': items[:10], 'note': ''}

    try:
        data = alert_data.latest('holdertrade')
    except Exception:
        data = None
    if data:
        items = []
        for it in data.get('items') or []:
            if str(it.get('code') or '').zfill(6) != code:
                continue
            items.append({
                'ann_date': it.get('ann_date') or '',
                'holder_name': it.get('holder_name') or '',
                'holder_type': it.get('holder_type') or '',
                'in_de': it.get('in_de') or '',
                'change_vol': _num(it.get('change_vol'), 0.0),
                'change_ratio': _num(it.get('change_ratio'), 0.0),
                'after_ratio': _num(it.get('after_ratio')),
                'avg_price': _num(it.get('avg_price')),
            })
        items.sort(key=lambda x: x.get('ann_date') or '', reverse=True)
        res['holdertrade'] = {'available': True, 'count': len(items), 'items': items[:10], 'note': ''}

    try:
        data = alert_data.latest('pledge_stat')
    except Exception:
        data = None
    if data:
        item = None
        for it in data.get('items') or []:
            if str(it.get('code') or '').zfill(6) != code:
                continue
            item = {
                'end_date': it.get('end_date') or '',
                'pledge_count': _num(it.get('pledge_count'), 0.0),
                'pledge_ratio': _num(it.get('pledge_ratio'), 0.0),
                'unrest_pledge': _num(it.get('unrest_pledge'), 0.0),
                'total_share': _num(it.get('total_share'), 0.0),
            }
            break
        res['pledge'] = {'available': True, 'count': 1 if item else 0, 'item': item, 'note': ''}
    return res


def _funds_spirit(code, name, analysis_date):
    res = {'available': False, 'date': analysis_date or None, 'count': 0,
           'counts': {}, 'events': [], 'note': ''}
    frame = None
    try:
        if analysis_date:
            cp = spirit._cache_path(analysis_date)
            if os.path.exists(cp):
                df = pd.read_parquet(cp)
                need = ['code', 'time', 'open', 'high', 'low', 'close', 'volume', 'amount']
                if len(df) and all(k in df.columns for k in need):
                    df['code'] = df['code'].astype(str).str.zfill(6)
                    sub = df[df['code'] == code]
                    if len(sub):
                        frame = sub[need].copy()
    except Exception:
        frame = None
    if frame is None or not len(frame):
        frame = None
        try:
            for c2, path in spirit._minute_files():
                if c2 != code:
                    continue
                try:
                    df = pd.read_csv(path, usecols=['日期', '时间', '开盘', '最高', '最低', '收盘', '成交量', '成交额'],
                                     dtype={'日期': str, '时间': str})
                except Exception:
                    df = None
                if df is None or not len(df):
                    break
                if '日期' in df.columns and analysis_date:
                    df = df[df['日期'] == analysis_date]
                if not len(df):
                    break
                df = df.rename(columns={'时间': 'time', '开盘': 'open', '最高': 'high',
                                        '最低': 'low', '收盘': 'close', '成交量': 'volume',
                                        '成交额': 'amount'})
                need = ['time', 'open', 'high', 'low', 'close', 'volume', 'amount']
                if not all(k in df.columns for k in need):
                    break
                df = df[need].copy()
                df['code'] = code
                frame = df[['code'] + need]
                break
        except Exception:
            frame = None
    if frame is None or not len(frame):
        res['note'] = '本地暂无该股 %s 的 1 分钟数据（短线精灵不可用）' % (analysis_date or '')
        return res
    try:
        events = spirit._detect(frame, {code: name}, set(spirit.TYPE_IDS), dict(spirit.DEFAULTS))
    except Exception as e:  # noqa: BLE001
        res['note'] = '异动检测失败：%s' % e
        return res
    counts = {}
    for e in events or []:
        tid = e.get('type')
        counts[tid] = counts.get(tid, 0) + 1
    res.update(available=True, count=len(events or []), counts=counts,
               events=(events or [])[-20:], note='')
    return res


def _funds_profile(code, analysis_date):
    res = {'available': False, 'date': analysis_date or None, 'note': ''}
    try:
        path = profile._path(code)
    except Exception:
        path = None
    if not path or not os.path.exists(path):
        res['note'] = '本地暂无该股 1 分钟数据（TPO 不可用）'
        return res
    try:
        p = profile.compute(code, analysis_date)
    except Exception as e:  # noqa: BLE001
        res['note'] = str(e)[:140]
        return res
    if not isinstance(p, dict):
        res['note'] = 'TPO 数据为空'
        return res
    res.update({
        'available': True,
        'poc': p.get('poc'), 'poc_range': p.get('poc_range'),
        'vah': p.get('vah'), 'val': p.get('val'),
        'ib_high': p.get('ib_high'), 'ib_low': p.get('ib_low'),
        'close': p.get('close'),
        'price_low': p.get('price_low'), 'price_high': p.get('price_high'),
        'minutes': p.get('minutes'),
        'ext_up': p.get('ext_up'), 'ext_down': p.get('ext_down'),
        'total_tpo': p.get('total_tpo'),
    })
    return res


def _funds_news(code, name, analysis_date):
    out = {
        'lhb': _funds_lhb(code),
        'ratings': _funds_alert_source('ratings', code, 8),
        'announcements': _funds_alert_source('announcements', code, 8),
        'survey': _funds_alert_source('survey', code, 5),
        'alerts': _funds_alerts(code),
        'margin': _funds_margin(code, analysis_date),
        'spirit': _funds_spirit(code, name, analysis_date),
        'profile': _funds_profile(code, analysis_date),
    }
    out.update(_funds_refdata(code))
    return out


# ---------- 板块归属 / 板块热度 ----------

_BK_CACHE = {'ts': 0.0, 'data': None}
_BK_TTL = 300.0


def _bkhot_rank():
    now = time.time()
    if _BK_CACHE['data'] is not None and now - _BK_CACHE['ts'] < _BK_TTL:
        return _BK_CACHE['data']
    data = None
    try:
        data = bkhot.rank(period='day', sort='main_net', limit=1212)
    except Exception:
        data = None
    _BK_CACHE.update(ts=now, data=data)
    return data


_SEC_CACHE = {'ts': 0.0, 'date': '', 'map': {}}
_SEC_TTL = 300.0


def _sectors_blocks(my_blocks, date):
    """只算该股所属板块的日线指标（避免 sectors.day 全市场 1900+ 板块慢）。"""
    if not my_blocks:
        return [], None
    now = time.time()
    if _SEC_CACHE['date'] == (date or '') and now - _SEC_CACHE['ts'] < _SEC_TTL:
        cache = _SEC_CACHE['map']
    else:
        cache = {}
    missing = [b for b in set(my_blocks) if b not in cache]
    if missing:
        try:
            cat = list(sectors.catalog())
        except Exception:
            cat = []
        want = set(missing)
        seen = set()
        for p, name, code, kind in cat:
            if name not in want or name in seen:
                continue
            seen.add(name)
            try:
                res = sectors.SB.build_one(p, name, code, kind, asof=date or None)
            except Exception:
                res = None
            cache[name] = (res[0], res[1]) if res else None
        for b in missing:
            cache.setdefault(b, None)
        _SEC_CACHE.update(ts=now, date=date or '', map=cache)
    out, lasts = [], []
    for b in my_blocks:
        v = cache.get(b)
        if v:
            out.append(v[0])
            if v[1]:
                lasts.append(_norm_date(v[1]) or str(v[1]))
    return out, (max(lasts) if lasts else None)


def _sector_info(code, autosel_info, panel_date):
    blocks, by_code, blk_err = _block_index()
    my_blocks = list(by_code.get(code) or [])
    res = {
        'blocks': my_blocks[:80],
        'blocks_total': len(my_blocks),
        'matched': [],
        'primary': None,
        'limit_up_count': None,
        'limit_up_peers': [],
        'top_gainers': [],
        'rank_in_block': None,
        'peers_total': None,
        'peers_date': None,
        'sectors_date': None,
        'sectors_total': 0,
        'sectors_error': None,
        'bkhot_date': None,
        'error': blk_err,
    }
    sec_items = []
    if my_blocks:
        try:
            sec_items, sec_last = _sectors_blocks(my_blocks, panel_date or None)
            if sec_items:
                res['sectors_date'] = sec_last
                res['sectors_total'] = len(sec_items)
            else:
                res['sectors_error'] = '板块日线截面为空（本地缺少板块数据或未设置 FUPAN_DATA_ROOT）'
        except Exception as e:  # noqa: BLE001
            res['sectors_error'] = '读取板块截面失败：%s' % e
    bset = set(my_blocks)
    matched = []
    for it in sec_items:
        if str(it.get('name') or '') in bset:
            matched.append({
                'name': it.get('name'), 'code': it.get('code'), 'kind': it.get('kind'),
                'pct': _num(it.get('pct')), 'chg5': _num(it.get('chg5')),
                'chg20': _num(it.get('chg20')), 'pos20': _num(it.get('pos20')),
                'pos60': _num(it.get('pos60')), 'amount': _num(it.get('amount')),
                'volRatio': _num(it.get('volRatio')), 'days': it.get('days'),
            })
    matched.sort(key=lambda x: _num(x.get('pct'), -999.0), reverse=True)
    res['matched'] = matched

    flow_map = {}
    try:
        bk = _bkhot_rank()
        if bk and bk.get('ok'):
            res['bkhot_date'] = bk.get('date')
            for i, it in enumerate(bk.get('items') or []):
                flow_map[str(it.get('name') or '')] = {
                    'main_net_yi': _num(it.get('main_net_yi')),
                    'main_pct': _num(it.get('main_pct')),
                    'flow_rank': i + 1,
                    'lead_name': it.get('lead_name'),
                    'lead_pct': _num(it.get('lead_pct')),
                }
    except Exception:
        flow_map = {}

    as_sec = (autosel_info or {}).get('sector')
    primary_name = None
    primary_src = None
    if as_sec:
        for m in matched:
            if m.get('name') == as_sec:
                primary_name = as_sec
                primary_src = m
                break
        if not primary_name:
            primary_name = as_sec
    if not primary_name and matched:
        pref = [m for m in matched if str(m.get('kind') or '') == 'sw']
        primary_src = (pref or matched)[0]
        primary_name = primary_src.get('name')
    if not primary_name and my_blocks:
        primary_name = my_blocks[0]

    pct_all = sorted([_num(it.get('pct'), -999.0) for it in sec_items], reverse=True)
    primary = None
    if primary_name:
        row = dict(primary_src or {'name': primary_name})
        flow = flow_map.get(primary_name) or {}
        pct_v = _num(row.get('pct'))
        rank = None
        if pct_v is not None and pct_all:
            rank = 1 + sum(1 for x in pct_all if x > pct_v)
        primary = {
            'name': primary_name,
            'code': row.get('code'),
            'kind': row.get('kind'),
            'pct': pct_v,
            'chg5': _num(row.get('chg5')),
            'chg20': _num(row.get('chg20')),
            'pos20': _num(row.get('pos20')),
            'pos60': _num(row.get('pos60')),
            'amount': _num(row.get('amount')),
            'volRatio': _num(row.get('volRatio')),
            'rank': rank,
            'total': len(pct_all) or None,
            'main_net_yi': flow.get('main_net_yi'),
            'main_pct': flow.get('main_pct'),
            'flow_rank': flow.get('flow_rank'),
            'lead_name': flow.get('lead_name'),
            'lead_pct': flow.get('lead_pct'),
            'autosel_score': _num((autosel_info or {}).get('sector_score')),
            'autosel_tags': (autosel_info or {}).get('sector_tags') or [],
        }
    res['primary'] = primary

    # 同业口径：优先用所属申万行业板块成员（避免“同花顺全A/指数”等大板块稀释）
    sw_blocks = [m.get('name') for m in matched if str(m.get('kind') or '') == 'sw']
    peer_blocks = [b for b in sw_blocks if blocks.get(b)]
    if not peer_blocks and primary_name and blocks.get(primary_name):
        peer_blocks = [primary_name]
    if not peer_blocks:
        peer_blocks = [b for b in my_blocks if 0 < len(blocks.get(b) or []) <= 400][:3]
    pcs = []
    seen_c = set()
    for b in peer_blocks:
        for c2 in (blocks.get(b) or []):
            c2 = str(c2).zfill(6)
            if c2 in seen_c:
                continue
            seen_c.add(c2)
            pcs.append(c2)
    if code not in seen_c:
        pcs.append(code)
    if len(pcs) > 800:
        pcs = pcs[:800]
        if code not in pcs:
            pcs.append(code)
    res['peer_blocks'] = peer_blocks
    if panel_date and pcs:
        cols = ['name', 'pct_chg', 'is_limit_up', 'chg5', 'chg20', 'amount', 'turnover_rate', 'five_score']
        try:
            rows_map = snapshot.pick_rows(panel_date, cols, pcs)
        except Exception:
            rows_map = {}
        if rows_map:
            res['peers_date'] = panel_date
            res['peers_total'] = len(rows_map)
            lim_peers, gainers = [], []
            my_pct = None
            for c2, r2 in rows_map.items():
                p2 = _num(r2.get('pct_chg'))
                if str(c2).zfill(6) == code:
                    my_pct = p2
                item = {'code': str(c2).zfill(6), 'name': r2.get('name') or str(c2),
                        'pct_chg': p2, 'is_limit_up': bool(r2.get('is_limit_up')),
                        'five_score': _num(r2.get('five_score'))}
                gainers.append(item)
                if r2.get('is_limit_up'):
                    lim_peers.append(item)
            lim_peers.sort(key=lambda x: _num(x.get('five_score'), 0.0), reverse=True)
            gainers.sort(key=lambda x: _num(x.get('pct_chg'), -999.0), reverse=True)
            res['limit_up_count'] = len(lim_peers)
            res['limit_up_peers'] = lim_peers[:8]
            res['top_gainers'] = gainers[:5]
            if my_pct is not None:
                res['rank_in_block'] = 1 + sum(1 for g in gainers
                                               if _num(g.get('pct_chg'), -999.0) > my_pct)
    return res


# ---------- 单股综合分析主流程 ----------

def _analyze(code, date=None):
    try:
        codes = scan.normalize_codes([code])
    except Exception:
        codes = []
    if not codes:
        raise ValueError('code 必须是 6 位股票代码')
    code = codes[0]
    dm = _daily_map()
    rec = dm.get(code)
    if not rec:
        raise FileNotFoundError('未找到该股票日线数据：%s' % code)
    name, csv_path = rec
    raw = _read_daily(csv_path)
    if raw.empty:
        raise FileNotFoundError('该股票日线为空或无法读取：%s' % code)
    req_date = ''
    if date not in (None, ''):
        req_date = _norm_date(date)
        if not req_date:
            raise ValueError('date 格式应为 YYYYMMDD 或 YYYY-MM-DD')
        df = raw[raw['timestamps'] <= req_date].reset_index(drop=True)
        if df.empty:
            raise ValueError('该股在 %s 及之前没有日线数据' % req_date)
    else:
        df = raw.copy()

    # 盘中实时末根（可选，来自 日线_实时）
    intraday = False
    rt_info = {'ok': False}
    if not req_date:
        try:
            rb = rt.bars(code, 5)
            bars_rt = (rb or {}).get('bars') or []
            if rb and rb.get('ok') and bars_rt:
                last = bars_rt[-1]
                ldate = str(last.get('date') or '')[:10]
                last_d = str(df['timestamps'].iloc[-1])
                c_rt = _num(last.get('c'))
                if ldate and ldate > last_d and c_rt and c_rt > 0:
                    v_rt = _num(last.get('v'), 0.0) or 0.0
                    add = pd.DataFrame([{
                        'timestamps': ldate, 'open': _num(last.get('o'), c_rt),
                        'high': _num(last.get('h'), c_rt), 'low': _num(last.get('l'), c_rt),
                        'close': c_rt, 'volume': v_rt,
                        'amount': (v_rt * c_rt) if v_rt else 0.0,
                    }])
                    df = pd.concat([df, add], ignore_index=True)
                    intraday = bool(rb.get('intraday'))
                    rt_info = {'ok': True, 'date': ldate, 'intraday': intraday}
                elif ldate == last_d and c_rt and c_rt > 0 and rb.get('intraday'):
                    idx = df.index[-1]
                    df.loc[idx, 'close'] = c_rt
                    h_rt, l_rt, v_rt = _num(last.get('h')), _num(last.get('l')), _num(last.get('v'))
                    if h_rt and h_rt > (_num(df.loc[idx, 'high'], 0) or 0):
                        df.loc[idx, 'high'] = h_rt
                    if l_rt and l_rt < (_num(df.loc[idx, 'low'], l_rt * 2) or l_rt):
                        df.loc[idx, 'low'] = l_rt
                    if v_rt and v_rt > 0:
                        df.loc[idx, 'volume'] = v_rt
                        if not _num(df.loc[idx, 'amount'], 0) and 'amount' in df.columns:
                            df.loc[idx, 'amount'] = v_rt * c_rt
                    intraday = True
                    rt_info = {'ok': True, 'date': ldate, 'intraday': True}
        except Exception:
            pass

    df = df.tail(520).reset_index(drop=True)
    n = len(df)
    analysis_date = str(df['timestamps'].iloc[-1])
    closes = [float(x) for x in pd.to_numeric(df['close'], errors='coerce').fillna(0).tolist()]
    opens = [float(x) for x in pd.to_numeric(df['open'], errors='coerce').fillna(0).tolist()]
    highs = [float(x) for x in pd.to_numeric(df['high'], errors='coerce').fillna(0).tolist()]
    lows = [float(x) for x in pd.to_numeric(df['low'], errors='coerce').fillna(0).tolist()]
    if 'volume' in df.columns:
        vols = [float(x) for x in pd.to_numeric(df['volume'], errors='coerce').fillna(0).tolist()]
    else:
        vols = [0.0] * n
    if 'amount' in df.columns:
        amts = [float(x) for x in pd.to_numeric(df['amount'], errors='coerce').fillna(0).tolist()]
    else:
        amts = [0.0] * n

    close = closes[-1]
    open_ = opens[-1]
    high = highs[-1]
    low = lows[-1]
    prev_close = closes[-2] if n >= 2 else close
    pct_chg = round((close / prev_close - 1) * 100, 2) if prev_close else 0.0
    volume = vols[-1]
    amount = amts[-1]
    amount_yi = round(amount / 1e8, 2) if amount else None
    is_st = 'ST' in (name or '').upper()

    # 技术指标（复用 techsel 上下文）
    tech_x = None
    try:
        tail = df[['open', 'high', 'low', 'close', 'volume']].tail(techsel.TAIL).copy()
        tech_x = techsel._ctx_of(tail)
    except Exception:
        tech_x = None
    tech_hits = []
    if tech_x is not None:
        for c in techsel.CONDITIONS:
            cid = c.get('id')
            try:
                ok = bool(techsel._eval_cond(cid, tech_x))
            except Exception:
                ok = False
            if ok:
                tech_hits.append({'id': cid, 'name': c.get('name'), 'group': c.get('group'),
                                  'desc': c.get('desc'), 'bias': _bias_of(cid)})

    # 涨跌停 / 连板 / 炸板
    lim = _limit_state(code, name, closes, highs)

    # 日线指标文件
    ind = None
    try:
        ind = _read_indicators(code, name, analysis_date)
    except Exception:
        ind = None

    # 全市场最新交易日（判断该股是否停牌/数据滞后）
    mkt_latest = None
    try:
        mkt_latest = scan.market_latest_date(120)
    except Exception:
        mkt_latest = None

    sources = {
        'daily': {
            'ok': True, 'date': analysis_date, 'market_latest': mkt_latest,
            'stale_vs_market': bool(mkt_latest and analysis_date < mkt_latest),
            'intraday': intraday,
        },
        'rt': rt_info or {'ok': False},
        'indicators': {
            'ok': bool(ind),
            'date': (ind or {}).get('trade_date_norm') or None,
            'stale': bool(ind and ind.get('trade_date_norm') and ind['trade_date_norm'] < analysis_date),
            'note': '' if ind else '缺少该股日线指标文件（_daily_indicators.csv）',
        },
    }

    # 面板截面单股行
    meta = {}
    try:
        meta = snapshot.meta() or {}
    except Exception:
        meta = {}
    p_dates = meta.get('dates') or []
    candidates = [d for d in p_dates if d <= analysis_date]
    panel_date = candidates[-1] if candidates else ''
    panel_row = None
    panel_row_date = ''
    for d in reversed(candidates[-5:]):
        try:
            r = snapshot.stock_row(d, code)
        except Exception:
            r = None
        if r:
            panel_row = r
            panel_row_date = d
            break
    panel_fields = {}
    if panel_row:
        for k in PANEL_KEEP:
            v = panel_row.get(k)
            if v is not None:
                panel_fields[k] = v
    sources['panel'] = {
        'ok': bool(panel_row),
        'date': panel_row_date or None,
        'market_date': panel_date or None,
        'stale': bool(panel_date and panel_date < analysis_date),
        'note': '' if panel_row else (meta.get('error') or '面板暂无该股数据'),
    }

    # 预设公式命中（主信号 / 五项共振）
    preset = {'ok': False, 'date': panel_date or None, 'market': {}, 'by_code': {}}
    if panel_date:
        try:
            preset = snapshot.preset_hits(panel_date)
        except Exception as e:  # noqa: BLE001
            preset = {'ok': False, 'error': str(e)}
    preset_list = []
    if preset.get('ok'):
        preset_list = list((preset.get('by_code') or {}).get(code) or [])

    # 每日自动选股（情绪状态 + 名单）
    autosel_raw = None
    try:
        autosel_raw = autosel.latest()
    except Exception as e:  # noqa: BLE001
        autosel_raw = {'ok': False, 'error': str(e)}
    autosel_ok = bool(autosel_raw and autosel_raw.get('ok'))
    if autosel_ok:
        st = autosel_raw.get('state') or {}
        market = {
            'trade_date': autosel_raw.get('trade_date'),
            'state': st,
            'route': autosel_raw.get('route'),
            'status': autosel_raw.get('status'),
            'status_text': autosel_raw.get('status_text'),
            'picks_count': len(autosel_raw.get('picks') or []),
            'watch_count': len(autosel_raw.get('watch') or []),
            'stale': bool(autosel_raw.get('trade_date')
                          and str(autosel_raw.get('trade_date')) < analysis_date),
        }
        sources['autosel'] = {'ok': True, 'trade_date': autosel_raw.get('trade_date'),
                              'status': autosel_raw.get('status')}
    else:
        market = {'trade_date': None, 'state': {}, 'route': None, 'stale': False}
        sources['autosel'] = {'ok': False,
                              'error': (autosel_raw or {}).get('error') or '暂无自动选股结果'}

    def _by_code(lst):
        for it in lst or []:
            if str(it.get('code') or '').zfill(6) == code:
                return it
        return None

    pk = _by_code((autosel_raw or {}).get('picks')) if autosel_ok else None
    wc = _by_code((autosel_raw or {}).get('watch')) if autosel_ok else None
    src_it = pk or wc
    autosel_info = None
    if src_it:
        pre = src_it.get('preset_hits')
        if not pre and preset_list and str(src_it.get('trade_date') or '') == panel_date:
            pre = preset_list
        td = src_it.get('trade_date') or (autosel_raw or {}).get('trade_date')
        autosel_info = {
            'in_pick': pk is not None,
            'in_watch': wc is not None,
            'trade_date': td,
            'stale': bool(td and str(td) < analysis_date),
            'grade': src_it.get('grade'),
            'score': _num(src_it.get('score')),
            'close': _num(src_it.get('close')),
            'pct_chg': _num(src_it.get('pct_chg')),
            'turnover_rate': _num(src_it.get('turnover_rate')),
            'amount_yi': _num(src_it.get('amount_yi')),
            'sector': src_it.get('sector'),
            'sector_score': _num(src_it.get('sector_score')),
            'sector_tags': src_it.get('sector_tags') or [],
            'formulas': src_it.get('formulas') or [],
            'hit_count': src_it.get('hit_count'),
            'dims': src_it.get('dims') or {},
            'bonus': src_it.get('bonus'),
            'reasons': src_it.get('reasons') or [],
            'invalidate_if': src_it.get('invalidate_if'),
            'entry_close': _num(src_it.get('entry_close')),
            'preset_hits': pre or [],
        }

    # 板块
    sector_info = _sector_info(code, autosel_info, panel_date)

    # 资金与消息
    funds_news = _funds_news(code, name, analysis_date)

    # 现算指标
    def _chg(k):
        if n > k and closes[-1 - k]:
            return round((closes[-1] / closes[-1 - k] - 1) * 100, 2)
        return None

    chg5, chg10, chg20, chg60 = _chg(5), _chg(10), _chg(20), _chg(60)

    def _ma_val(k):
        if n >= k:
            return round(sum(closes[-k:]) / k, 3)
        return None

    ma5, ma10, ma20, ma30, ma60 = _ma_val(5), _ma_val(10), _ma_val(20), _ma_val(30), _ma_val(60)
    if ma5 is None:
        ma5 = _num(panel_fields.get('MA5'))
    if ma10 is None:
        ma10 = _num(panel_fields.get('MA10'))
    if ma20 is None:
        ma20 = _num(panel_fields.get('MA20'))
    if ma60 is None:
        ma60 = _num(panel_fields.get('MA60'))
    dev10 = round((close / ma10 - 1) * 100, 2) if ma10 else None
    dev20 = round((close / ma20 - 1) * 100, 2) if ma20 else None

    def _range(k):
        if n >= k:
            seg_h = max(highs[-k:])
            seg_l = min(lows[-k:])
            pos = round((close - seg_l) / (seg_h - seg_l) * 100, 1) if seg_h > seg_l else None
            return round(seg_h, 2), round(seg_l, 2), pos
        return None, None, None

    hi20, lo20, pos20 = _range(20)
    hi60, lo60, pos60 = _range(60)
    high20_prev = round(max(highs[-21:-1]), 2) if n >= 21 else None
    amplitude = round((high - low) / prev_close * 100, 2) if prev_close else None

    vr_calc = None
    if n >= 6:
        base = vols[-6:-1]
        avg_v = (sum(base) / len(base)) if base else 0.0
        if avg_v > 0:
            vr_calc = round(vols[-1] / avg_v, 2)
    if vr_calc is not None:
        volume_ratio = vr_calc
    elif panel_fields.get('volume_ratio') is not None:
        volume_ratio = _num(panel_fields.get('volume_ratio'))
    else:
        volume_ratio = _num((ind or {}).get('volume_ratio'))

    macd_s, kdj_s = {}, {}
    if tech_x is not None:
        try:
            dif = float(tech_x['dif'][-1])
            dea = float(tech_x['dea'][-1])
            if not (math.isfinite(dif) and math.isfinite(dea)):
                raise ValueError('non-finite')
            macd_s = {'dif': round(dif, 4), 'dea': round(dea, 4), 'macd': round((dif - dea) * 2, 4)}
        except Exception:
            macd_s = {}
        try:
            kv, dv = float(tech_x['K'][-1]), float(tech_x['D'][-1])
            if not (math.isfinite(kv) and math.isfinite(dv)):
                raise ValueError('non-finite')
            kdj_s = {'k': round(kv, 2), 'd': round(dv, 2), 'j': round(3 * kv - 2 * dv, 2)}
        except Exception:
            kdj_s = {}
    if not macd_s and panel_fields.get('DIF') is not None:
        macd_s = {'dif': panel_fields.get('DIF'), 'dea': panel_fields.get('DEA'),
                  'macd': panel_fields.get('MACD')}
    if not kdj_s and panel_fields.get('K') is not None:
        kdj_s = {'k': panel_fields.get('K'), 'd': panel_fields.get('D'), 'j': panel_fields.get('J')}

    # 换手率：优先用流通股本现算
    float_share = _num((ind or {}).get('float_share'))
    turnover_rate = None
    if float_share and float_share > 0 and volume > 0:
        turnover_rate = round(volume / (float_share * 10000.0) * 100.0, 2)
    if turnover_rate is None:
        turnover_rate = _num((ind or {}).get('turnover_rate'))
    if turnover_rate is None:
        turnover_rate = _num(panel_fields.get('turnover_rate'))

    total_mv_yi = None
    if (ind or {}).get('total_mv') is not None:
        total_mv_yi = round(_num(ind.get('total_mv')) / 1e4, 2)
    elif panel_fields.get('total_mv') is not None:
        v = _num(panel_fields.get('total_mv'))
        total_mv_yi = (round(v / 1e8, 2) if v >= 1e8 else round(v / 1e4, 2)) if v else None
    circ_mv_yi = None
    if (ind or {}).get('circ_mv') is not None:
        circ_mv_yi = round(_num(ind.get('circ_mv')) / 1e4, 2)
    elif panel_fields.get('circ_mv') is not None:
        v = _num(panel_fields.get('circ_mv'))
        circ_mv_yi = (round(v / 1e8, 2) if v >= 1e8 else round(v / 1e4, 2)) if v else None

    pe_ttm = _num((ind or {}).get('pe_ttm'))
    if pe_ttm is None:
        pe_ttm = _num(panel_fields.get('pe_ttm'))
    pb = _num((ind or {}).get('pb'))
    if pb is None:
        pb = _num(panel_fields.get('pb'))

    primary = (sector_info or {}).get('primary') or {}
    spct = _num(primary.get('pct'))
    rel = round(pct_chg - spct, 2) if spct is not None else None

    sector_tags = []
    if autosel_info and autosel_info.get('sector_tags'):
        sector_tags = list(autosel_info.get('sector_tags'))
    if not sector_tags:
        sector_tags = list((sector_info.get('blocks') or [])[:6])

    strength = {
        'boards': lim.get('boards'),
        'is_limit_up': lim.get('is_limit_up'),
        'broken': lim.get('broken'),
        'chg5': chg5, 'chg10': chg10, 'chg20': chg20, 'chg60': chg60,
        'high20': hi20, 'low20': lo20, 'pos20': pos20,
        'high60': hi60, 'low60': lo60, 'pos60': pos60,
        'high20_prev': high20_prev,
        'dist_high20_pct': round((close / high20_prev - 1) * 100, 2) if high20_prev and close else None,
        'ma5': ma5, 'ma10': ma10, 'ma20': ma20, 'ma30': ma30, 'ma60': ma60,
        'dev_ma10': dev10, 'dev_ma20': dev20,
        'vol_ratio': volume_ratio,
        'amplitude': amplitude,
        'rel_sector': rel,
        'rank_in_block': sector_info.get('rank_in_block'),
        'peers_total': sector_info.get('peers_total'),
        'macd': macd_s,
        'kdj': kdj_s,
    }

    f_hits = []
    if panel_row:
        try:
            f_hits = _formula_hits(panel_row, autosel_formulas)
        except Exception:
            f_hits = []
    signals = {
        'panel': panel_fields,
        'panel_date': panel_row_date or None,
        'techsel': tech_hits,
        'formulas': {
            'hits': f_hits,
            'preset': preset_list,
            'preset_market': (preset.get('market') or {}) if preset.get('ok') else {},
            'preset_date': preset.get('date') if preset.get('ok') else None,
            'total': len(f_hits),
        },
        'autosel': autosel_info,
    }

    basic = {
        'code': code, 'name': name,
        'date': analysis_date,
        'requested_date': req_date or None,
        'close': round(close, 2),
        'open': round(open_, 2), 'high': round(high, 2), 'low': round(low, 2),
        'pre_close': round(prev_close, 2),
        'change': round(close - prev_close, 2),
        'pct_chg': pct_chg,
        'volume': round(volume, 0),
        'amount': round(amount, 0),
        'amount_yi': amount_yi,
        'turnover_rate': turnover_rate,
        'volume_ratio': volume_ratio,
        'total_mv_yi': total_mv_yi,
        'circ_mv_yi': circ_mv_yi,
        'pe_ttm': pe_ttm, 'pb': pb,
        'is_st': is_st,
        'intraday': intraday,
        'chg5': chg5, 'chg20': chg20, 'pos20': pos20,
        'sector_tags': sector_tags,
        'sector_primary': primary.get('name'),
    }

    def _ma_at(i, k):
        if i + 1 < k:
            return None
        return round(sum(closes[i + 1 - k:i + 1]) / k, 2)

    kline = []
    for i in range(max(0, n - 60), n):
        kline.append({
            'date': str(df['timestamps'].iloc[i]),
            'o': round(opens[i], 2), 'h': round(highs[i], 2),
            'l': round(lows[i], 2), 'c': round(closes[i], 2),
            'v': round(vols[i], 0),
            'ma5': _ma_at(i, 5), 'ma10': _ma_at(i, 10), 'ma20': _ma_at(i, 20),
        })

    # 汇总各数据源可用性
    sources['sectors'] = {'ok': bool(sector_info.get('sectors_date')),
                          'date': sector_info.get('sectors_date'),
                          'error': sector_info.get('sectors_error'),
                          'blocks': sector_info.get('blocks_total')}
    sources['bkhot'] = {'ok': bool(sector_info.get('bkhot_date')),
                        'date': _norm_date(sector_info.get('bkhot_date')) or sector_info.get('bkhot_date')}
    for k in ('lhb', 'ratings', 'announcements', 'survey', 'alerts', 'margin', 'spirit', 'profile',
              'unlock', 'repurchase', 'holdertrade', 'pledge'):
        d = funds_news.get(k) or {}
        sources[k] = {'ok': bool(d.get('available')), 'note': d.get('note') or ''}
    sources['panel_formulas'] = {'ok': autosel_formulas is not None,
                                 'formulas_total': len(getattr(autosel_formulas, 'FORMULAS', []) or [])}

    data = {
        'basic': basic,
        'kline': kline,
        'limit': lim,
        'market': market,
        'strength': strength,
        'signals': signals,
        'autosel': autosel_info,
        'sector': sector_info,
        'funds_news': funds_news,
        'sources': sources,
    }
    data['advice'] = _build_advice(data)
    data['ai_context'] = _compact_for_ai(data)
    out = {'ok': True}
    out.update(data)
    return _finite(out)


def analyze(code, date=None):
    """主入口：单股综合分析（60 秒内存缓存）。"""
    key_code = str(code or '').strip()
    try:
        cs = scan.normalize_codes([code])
        if cs:
            key_code = cs[0]
    except Exception:
        pass
    key = (key_code, str(date or '').strip())
    now = time.time()
    with _lock:
        hit = _ANALYSIS_CACHE.get(key)
        if hit and now - hit[0] < ANALYSIS_TTL:
            return hit[1]
    result = _analyze(code, date)
    with _lock:
        _ANALYSIS_CACHE[key] = (time.time(), result)
        while len(_ANALYSIS_CACHE) > ANALYSIS_CACHE_MAX:
            _ANALYSIS_CACHE.pop(next(iter(_ANALYSIS_CACHE)))
    return result


# ---------- AI 点评上下文 / Prompt ----------

def _compact_for_ai(data):
    basic = data.get('basic') or {}
    limit = data.get('limit') or {}
    strength = data.get('strength') or {}
    market = data.get('market') or {}
    signals = data.get('signals') or {}
    advice = data.get('advice') or {}
    sector = data.get('sector') or {}
    funds = data.get('funds_news') or {}
    panel = signals.get('panel') or {}
    auto = data.get('autosel')
    st = market.get('state') or {}

    def _r(v, nd=2):
        x = _num(v)
        return None if x is None else round(x, nd)

    ctx = {
        '股票': '%s(%s)' % (basic.get('name'), basic.get('code')),
        '交易日': basic.get('date'),
        '盘中实时': basic.get('intraday'),
        '现价': basic.get('close'),
        '涨跌幅%': basic.get('pct_chg'),
        '今开': basic.get('open'), '最高': basic.get('high'), '最低': basic.get('low'),
        '昨收': basic.get('pre_close'),
        '成交额亿': basic.get('amount_yi'),
        '换手率%': basic.get('turnover_rate'),
        '量比': basic.get('volume_ratio'),
        '总市值亿': basic.get('total_mv_yi'), '流通市值亿': basic.get('circ_mv_yi'),
        'PE_TTM': basic.get('pe_ttm'), 'PB': basic.get('pb'),
        'ST': basic.get('is_st'),
        '涨停': limit.get('is_limit_up'), '跌停': limit.get('is_limit_down'),
        '连板数': limit.get('boards'), '炸板': limit.get('broken'),
        '涨停幅度%': limit.get('limit_pct'),
        '涨停价': limit.get('limit_up_price'), '次日涨停价': limit.get('next_limit_price'),
        '距涨停%': limit.get('dist_limit_up_pct'),
        '近5日涨幅%': strength.get('chg5'), '近10日涨幅%': strength.get('chg10'),
        '近20日涨幅%': strength.get('chg20'), '近60日涨幅%': strength.get('chg60'),
        'pos20': strength.get('pos20'), 'pos60': strength.get('pos60'),
        'MA5': strength.get('ma5'), 'MA10': strength.get('ma10'),
        'MA20': strength.get('ma20'), 'MA60': strength.get('ma60'),
        'dev_ma10%': strength.get('dev_ma10'), 'dev_ma20%': strength.get('dev_ma20'),
        '振幅%': strength.get('amplitude'),
        '前20日高': strength.get('high20_prev'), '60日高': strength.get('high60'),
        'MACD': strength.get('macd') or {},
        'KDJ': strength.get('kdj') or {},
        '市场情绪': {
            '交易日': market.get('trade_date'),
            '状态': st.get('state_cn'),
            '温度': st.get('score'),
            '3日方向': st.get('direction_3d'),
            '置信度': st.get('confidence'),
            '允许开仓': st.get('allow_tradeable'),
            '连板高度': (st.get('ladder') or {}).get('max_height'),
            '说明': st.get('state_desc'),
            '路线': market.get('route'),
        },
        '技术信号': {
            '偏多': [t.get('name') for t in (signals.get('techsel') or []) if t.get('bias') == 'bull'],
            '偏空': [t.get('name') for t in (signals.get('techsel') or []) if t.get('bias') == 'bear'],
            '其他': [t.get('name') for t in (signals.get('techsel') or []) if t.get('bias') == 'neutral'],
        },
        '面板指标': {k: panel.get(k) for k in (
            'MACD', 'DIF', 'DEA', 'K', 'D', 'J', 'volume_ratio', 'vol_ratio_5', 'amt_ratio_20',
            'turnover_rate', 'pos20', 'pos60', 'dev_ma20', 'bb_bull', 'bb_gap', 'gs_zone', 'gs_gap',
            'radar_bull', 'radar_gap', 'trend_pos_ok', 'org_active', 'five_score')
            if panel.get(k) is not None},
        '策略公式命中': [h.get('name') for h in ((signals.get('formulas') or {}).get('hits') or [])],
        '预设公式命中': (signals.get('formulas') or {}).get('preset') or [],
        '全市场预设公式命中数': (signals.get('formulas') or {}).get('preset_market') or {},
        '板块内涨停家数': sector.get('limit_up_count'),
        '板块内排名': ('%s/%s' % (sector.get('rank_in_block'), sector.get('peers_total'))
                       if sector.get('rank_in_block') and sector.get('peers_total') else None),
    }

    primary = sector.get('primary') or {}
    if primary:
        ctx['主板块'] = {
            '名称': primary.get('name'), '类型': primary.get('kind'),
            '当日涨幅%': primary.get('pct'), '近5日%': primary.get('chg5'),
            '近20日%': primary.get('chg20'), 'pos20': primary.get('pos20'),
            '排名': ('%s/%s' % (primary.get('rank'), primary.get('total'))
                     if primary.get('rank') and primary.get('total') else None),
            '主力净流入亿': primary.get('main_net_yi'), '资金流排名': primary.get('flow_rank'),
            '领涨股': primary.get('lead_name'),
        }
    if sector.get('blocks'):
        ctx['所属板块'] = sector.get('blocks')[:12]

    if auto:
        ctx['自动选股'] = {
            '在推荐池': auto.get('in_pick'), '在观察池': auto.get('in_watch'),
            '交易日': auto.get('trade_date'),
            '评级': auto.get('grade'), '评分': auto.get('score'),
            '命中公式': auto.get('formulas'), '预设公式': auto.get('preset_hits'),
            '五维': auto.get('dims'),
            '理由': (auto.get('reasons') or [])[:3],
            '失效条件': auto.get('invalidate_if'),
        }

    lhb = funds.get('lhb') or {}
    recs = lhb.get('records') or []
    if recs:
        r0 = recs[0]
        lhb_s = {
            '最近日期': r0.get('date'), '上榜次数': len(recs),
            '净买万': r0.get('net_buy_wan'), '机构净买万': r0.get('inst_net_wan'),
            '知名游资': [str(f.get('name')) + ('(买)' if f.get('side') == 'buy' else '(卖)')
                       for f in (r0.get('famous_seats') or [])][:4],
            '上榜原因': str(r0.get('reason') or '')[:40],
        }
    elif lhb.get('available'):
        lhb_s = {'状态': '该股近期未上榜（龙虎榜数据已抓取至 %s）' % (lhb.get('latest_date') or '')}
    else:
        lhb_s = {'状态': '未抓取'}
    margin_d = funds.get('margin') or {}
    if margin_d.get('available'):
        margin_s = {'日期': margin_d.get('date'),
                    '5日净买亿': _r((_num(margin_d.get('netbuy5'), 0) or 0) / 1e8, 3),
                    '融资余额亿': _r((_num(margin_d.get('rzye'), 0) or 0) / 1e8, 2)}
    elif '不在两融标的' in str(margin_d.get('note') or ''):
        margin_s = {'状态': '该股不在两融标的范围'}
    else:
        margin_s = {'状态': '未抓取'}
    spirit_d = funds.get('spirit') or {}
    prof = funds.get('profile') or {}
    ann_src = funds.get('announcements') or {}
    rtg_src = funds.get('ratings') or {}
    sv_src = funds.get('survey') or {}
    al_src = funds.get('alerts') or {}
    anns = (ann_src.get('items') or [])[:3]
    ratings = (rtg_src.get('items') or [])[:3]
    unlock_src = funds.get('unlock') or {}
    repo_src = funds.get('repurchase') or {}
    ht_src = funds.get('holdertrade') or {}
    pledge_src = funds.get('pledge') or {}
    unlock_items = (unlock_src.get('items') or [])[:3]
    repo_items = (repo_src.get('items') or [])[:3]
    ht_items = (ht_src.get('items') or [])[:3]
    pledge_item = pledge_src.get('item') or {}

    def _none_state(src, label):
        return {'状态': label} if (src or {}).get('available') else {'状态': '未抓取'}

    survey_n = len(sv_src.get('items') or [])
    alerts_n = len(al_src.get('items') or [])
    ctx['资金消息'] = {
        '龙虎榜': lhb_s,
        '两融': margin_s,
        '公告': ([{'日期': a.get('date'), '标题': str(a.get('title') or '')[:40],
                  '事件': [e.get('name') for e in (a.get('events') or [])]} for a in anns]
                 if anns else _none_state(ann_src, '已抓取，该股近期无公告')),
        '研报': ([{'日期': r.get('publish_date'), '机构': r.get('org'), '评级': r.get('rating')}
                 for r in ratings] if ratings else _none_state(rtg_src, '已抓取，该股近期无研报')),
        '调研次数': survey_n if survey_n else _none_state(sv_src, '已抓取，该股近期无调研'),
        '预警命中': alerts_n if alerts_n else _none_state(al_src, '已抓取，该股近期无命中'),
        '解禁': ([{'日期': x.get('float_date'), '股数万': x.get('float_share_wan'), '占总股本%': x.get('float_ratio')}
                 for x in unlock_items] if unlock_items else _none_state(unlock_src, '已抓取，该股未来90天无解禁')),
        '回购': ([{'公告日': x.get('ann_date'), '进度': x.get('proc'), '金额万': x.get('amount_wan')}
                 for x in repo_items] if repo_items else _none_state(repo_src, '已抓取，该股近期无回购')),
        '增减持': ([{'公告日': x.get('ann_date'), '方向': ('增持' if x.get('in_de') == 'IN' else '减持'),
                    '股东': str(x.get('holder_name') or '')[:16], '比例%': x.get('change_ratio')}
                   for x in ht_items] if ht_items else _none_state(ht_src, '已抓取，该股近期无增减持')),
        '质押': ({'截止日': pledge_item.get('end_date'), '质押比例%': pledge_item.get('pledge_ratio')}
                 if pledge_item else _none_state(pledge_src, '已抓取，该股无质押记录')),
        '盘中异动': ({'日期': spirit_d.get('date'), '次数': spirit_d.get('count'),
                      '类型统计': spirit_d.get('counts')} if spirit_d.get('available') else
                     {'状态': '无该股当日1分钟数据（短线精灵不可用）'}),
        'TPO': ({'POC': prof.get('poc'), 'VAH': prof.get('vah'), 'VAL': prof.get('val'),
                 'IB高': prof.get('ib_high'), 'IB低': prof.get('ib_low')}
                if prof.get('available') else {'状态': '无该股当日1分钟数据（TPO不可用）'}),
    }
    ctx['规则结论'] = {
        '评级': advice.get('verdict'), '总分': advice.get('score'),
        '置信度': advice.get('confidence_cn'), '风格': advice.get('style'),
        '五维': {d.get('name'): d.get('score') for d in (advice.get('dims') or [])},
        '参考买点': (advice.get('buy_zone') or {}).get('text'),
        '止损': (advice.get('stop_loss') or {}).get('text'),
        '压力': (advice.get('target') or {}).get('text'),
        '仓位': advice.get('position'),
        '理由': advice.get('reasons'),
        '风险': advice.get('risks'),
    }
    return ctx


SYSTEM_PROMPT = (
    '你是一名严谨的 A 股超短线复盘助手，服务对象是有经验的短线/打板交易者。'
    '只依据用户提供的本地结构化数据分析，不得编造数据中不存在的事实。'
    '资金与消息字段的取值约定：标注“未抓取”才表示该数据源本地缺失，应表述为“该项数据未抓取/不可用”；'
    '标注“已抓取，…无记录/未上榜/无命中”表示数据源正常、只是该股没有对应事件，必须表述为“该股近期未上榜/无相关记录”，不得说成数据缺失；'
    '标注“该股不在两融标的范围”表示该股不是两融标的，同样不是数据缺失。'
    '分析视角以超短线/打板为主（市场情绪周期、涨停/连板/炸板、板块地位与热度、量价承接、资金与消息）。'
    '同时提示 A 股 T+1、涨跌停、炸板与流动性风险。结论分点清晰、简洁可执行，避免空话。'
    '必须全程使用简体中文作答；不要输出任何思考过程/推理过程（如 <think>…</think> 标签、英文推理、草稿笔记）。'
    '最后一行固定附上：以上分析不构成投资建议，据此操作风险自担。'
)

MODE_INSTRUCTIONS = {
    'summary': ('请给出综合点评：①当前市场情绪周期与环境对该股的影响；②该股短线逻辑与身位'
                '（涨停/连板/炸板/板块地位）；③量价与技术面多空要点；④资金与消息面的加分/减分项'
                '（严格区分“数据未抓取”与“已抓取但该股未上榜/无记录”）；'
                '⑤与规则结论是否一致，若不一致说明原因。300~500 字。'),
    'plan': ('请给出次日操作计划：①关键价格位（参考买点、止损/失效价、压力位、涨停价与次日涨停价）；'
             '②高开/平开/低开三种情景分别如何应对；③仓位与风控建议（含 T+1 无法当日纠错）；'
             '④出现什么信号必须放弃。用编号列出，简洁可执行。'),
    'risk': ('请列出该股当前最值得警惕的风险清单，按严重程度排序（如情绪退潮、高位拥挤、炸板、破位、'
             '减持/解禁、业绩、流动性、数据滞后/停牌等），每条说明依据来自给定数据的哪一项，4~7 条。'),
    'ask': '请回答用户的追问，只依据给定数据；如果数据不足以回答请直说，并提示需要补充什么数据。',
}


def ai_prompt(result, mode='summary', question=None):
    mode = str(mode or 'summary').strip().lower()
    if mode not in MODE_INSTRUCTIONS:
        mode = 'summary'
    question = str(question or '').strip()
    if mode == 'ask' and not question:
        raise ValueError('ask 模式需要提供 question')
    ctx = result.get('ai_context')
    if not ctx:
        ctx = _compact_for_ai(result)
    ctx_text = json.dumps(ctx, ensure_ascii=False, separators=(',', ':'), default=str)
    if len(ctx_text) > 4000:
        ctx_text = ctx_text[:4000] + '…(已截断)'
    user = '以下是本地系统对该股票的结构化数据摘要（JSON）：\n%s\n\n任务：%s' % (
        ctx_text, MODE_INSTRUCTIONS[mode])
    if question:
        user += '\n\n用户追问：%s' % question[:500]
    user += ('\n\n【输出要求】全部使用简体中文作答（仅股票代码、数字、英文专有名词可例外），禁止输出英文段落；'
             '禁止输出 <think> 等思考过程/推理过程/草稿。')
    return [
        {'role': 'system', 'content': SYSTEM_PROMPT},
        {'role': 'user', 'content': user},
    ]


def ai_analyze(code, provider=None, model=None, mode='summary', question=None, date=None):
    result = analyze(code, date)
    mode = str(mode or 'summary').strip().lower()
    if mode not in MODE_INSTRUCTIONS:
        mode = 'summary'
    messages = ai_prompt(result, mode=mode, question=question)
    res = ai_llm.chat(messages, provider=provider, model=model,
                      temperature=0.3, max_tokens=2048, timeout=90, require_chinese=True)
    rules = {
        'verdict': (result.get('advice') or {}).get('verdict'),
        'score': (result.get('advice') or {}).get('score'),
        'style': (result.get('advice') or {}).get('style'),
        'date': (result.get('basic') or {}).get('date'),
    }
    if not res or not res.get('ok'):
        return {
            'ok': False,
            'error': (res or {}).get('error') or 'AI 调用失败',
            'need_config': bool((res or {}).get('need_config')),
            'provider': (res or {}).get('provider'),
            'mode': mode,
            'rules': rules,
            'hint': 'AI 调用失败不影响上方规则结论；如需启用 AI 点评，请到「运维 → AI 配置」页面配置 API Key。',
        }
    return {
        'ok': True,
        'provider': res.get('provider'),
        'provider_label': res.get('provider_label'),
        'model': res.get('model'),
        'text': res.get('text'),
        'elapsed': res.get('elapsed'),
        'usage': res.get('usage') or {},
        'mode': mode,
        'rules': rules,
        'disclaimer': DISCLAIMER,
    }

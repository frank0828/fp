# -*- coding: utf-8 -*-
"""技术选股：技术面条件库、一键选股规则与阶段排名。

全部条件使用本地不复权日线实现，具体计算口径在各条件描述中说明。
形态：后台线程 + 模块级 state + 进度轮询；
结果落盘 数据目录/techsel_results/，重启后可从 latest.json 恢复。
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import numpy as np
import pandas as pd

from .scan import Busy, _enumerate_daily, _new_state, _finish, _start, normalize_codes, progress

DATA_BASE = os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')))
DATA_ROOT = os.path.join(DATA_BASE, 'stock_data')
RESULT_ROOT = os.path.join(DATA_BASE, 'techsel_results')

STATE = _new_state()

# 每只股票只读尾部 420 根：MA250 需 251 根，EMA26 在 420 根下已收敛（(25/27)^420≈e^-31）
TAIL = 420


# ---------- 指标（与前端 chartpage.js 同口径：EMA 首值播种、KDJ 50 起步、MACD 柱×2） ----------

def _ema(arr, n):
    return pd.Series(arr).ewm(span=n, adjust=False).mean().values


def _ma(arr, n):
    s = pd.Series(arr)
    return s.rolling(n).mean().values


def _macd(c):
    dif = _ema(c, 12) - _ema(c, 26)
    dea = _ema(dif, 9)
    return dif, dea


def _kdj(h, l, c, n1=9, n2=3, n3=3):
    n = len(c)
    K = np.full(n, np.nan)
    D = np.full(n, np.nan)
    k = d = 50.0
    for i in range(n1 - 1, n):
        hi = h[i - n1 + 1:i + 1].max()
        lo = l[i - n1 + 1:i + 1].min()
        rsv = 50.0 if hi == lo else (c[i] - lo) / (hi - lo) * 100.0
        k = ((n2 - 1) * k + rsv) / n2
        d = ((n3 - 1) * d + k) / n3
        K[i], D[i] = k, d
    return K, D


def _skdj(h, l, c):
    """慢速随机（推断口径）：RSV=EMA((C-LLV9)/(HHV9-LLV9)*100,3)，K=EMA(RSV,3)，D=MA(K,3)。"""
    n = len(c)
    raw = np.full(n, np.nan)
    for i in range(8, n):
        hi = h[i - 8:i + 1].max()
        lo = l[i - 8:i + 1].min()
        raw[i] = 50.0 if hi == lo else (c[i] - lo) / (hi - lo) * 100.0
    rsv = pd.Series(raw).ewm(span=3, adjust=False, ignore_na=True).mean().values
    k = pd.Series(rsv).ewm(span=3, adjust=False, ignore_na=True).mean().values
    d = _ma(k, 3)
    return k, d


def _obv(c, v):
    n = len(c)
    out = np.zeros(n)
    for i in range(1, n):
        if c[i] > c[i - 1]:
            out[i] = out[i - 1] + v[i]
        elif c[i] < c[i - 1]:
            out[i] = out[i - 1] - v[i]
        else:
            out[i] = out[i - 1]
    return out


def _cross_up(a, b):
    return a[-2] <= b[-2] and a[-1] > b[-1]


def _cross_dn(a, b):
    return a[-2] >= b[-2] and a[-1] < b[-1]


def _cross_count(c, mas, up=True):
    n = 0
    for m in mas:
        if np.isnan(m[-1]) or np.isnan(m[-2]):
            continue
        n += 1 if (_cross_up(c, m) if up else _cross_dn(c, m)) else 0
    return n


def _gold_indices(a, b, lookback):
    """近 lookback 根内 a 上穿 b 的下标列表。"""
    out = []
    for i in range(max(1, len(a) - lookback), len(a)):
        if a[i - 1] <= b[i - 1] and a[i] > b[i]:
            out.append(i)
    return out


def _swing_lows(c, window=60):
    """近 window 根内收盘价局部低点（左右各 1 根严格更高），返回下标列表。"""
    n = len(c)
    out = []
    for i in range(max(1, n - window), n - 1):
        if c[i] < c[i - 1] and c[i] < c[i + 1]:
            out.append(i)
    return out


def _divergence(c, k):
    """底背离（推断口径）：近 60 日最后两个局部低点（间隔≥5 根、后点在近 10 根内），
    收盘价创新低而指标值抬高。"""
    lows = _swing_lows(c)
    if len(lows) < 2:
        return False
    i1, i2 = lows[-2], lows[-1]
    if i2 - i1 < 5 or i2 < len(c) - 10:
        return False
    if np.isnan(k[i1]) or np.isnan(k[i2]):
        return False
    return c[i2] < c[i1] and k[i2] > k[i1]


# ---------- 条件库 ----------
# desc 为各条件的计算口径说明。

CONDITIONS = [
    # id=32 {p}突破
    {'id': 'box_break', 'group': '突破', 'name': '箱体突破', 'min': 21,
     'desc': '收盘价 > 近20日最高价（不含当日），即突破近20日箱体上沿。推断口径。'},
    {'id': 'vol_break', 'group': '突破', 'name': '放量突破', 'min': 21,
     'desc': '箱体突破 且 当日成交量 > 2倍前5日均量。推断口径。'},
    # id=34 {p}排列
    {'id': 'ma_bull', 'group': '排列', 'name': '均线多头', 'min': 60,
     'desc': 'MA5>MA10>MA20>MA30>MA60（与一键选股「多头排列」同一定义，原文）。'},
    {'id': 'ma_bear', 'group': '排列', 'name': '均线空头', 'min': 60,
     'desc': 'MA5<MA10<MA20<MA30<MA60。推断口径（多头定义的镜像）。'},
    # id=42 {p}金叉
    {'id': 'macd_gold', 'group': '金叉', 'name': 'MACD金叉', 'min': 40,
     'desc': 'DIF 上穿 DEA（EMA12/26，DEA=EMA(DIF,9)，当日发生）。'},
    {'id': 'kdj_gold', 'group': '金叉', 'name': 'KDJ金叉', 'min': 15,
     'desc': 'K 上穿 D（KDJ 9,3,3，当日发生）。'},
    {'id': 'obv_gold', 'group': '金叉', 'name': 'OBV金叉', 'min': 35,
     'desc': 'OBV 上穿其30日均线。OBV 均线周期为推断口径。'},
    {'id': 'macd_gold2', 'group': '金叉', 'name': 'MACD二次金叉', 'min': 40,
     'desc': '当日 MACD 金叉，且近30日内此前还有一次金叉、本次 DIF 高于上次（金叉抬高）。推断口径。'},
    {'id': 'kdj_gold2', 'group': '金叉', 'name': 'KDJ二次金叉', 'min': 15,
     'desc': '当日 KDJ 金叉，且近30日内此前还有一次金叉、本次 K 值高于上次。推断口径。'},
    {'id': 'macd_gold_low', 'group': '金叉', 'name': 'MACD低位金叉', 'min': 130,
     'desc': '当日 MACD 金叉，且 DIF 处于近120日 DIF 区间的下20%分位。推断口径。'},
    {'id': 'kdj_gold_low', 'group': '金叉', 'name': 'KDJ低位金叉', 'min': 15,
     'desc': '当日 KDJ 金叉，且 K 值 < 20。推断口径。'},
    {'id': 'macd_gold_zero', 'group': '金叉', 'name': 'MACD零轴金叉', 'min': 40,
     'desc': '当日 MACD 金叉，且 DIF > 0（零轴上方金叉，俗称水上金叉）。推断口径。'},
    # id=36 {p}死叉
    {'id': 'macd_dead', 'group': '死叉', 'name': 'MACD死叉', 'min': 40,
     'desc': 'DIF 下穿 DEA（当日发生）。'},
    {'id': 'kdj_dead', 'group': '死叉', 'name': 'KDJ死叉', 'min': 15,
     'desc': 'K 下穿 D（当日发生）。'},
    {'id': 'obv_dead', 'group': '死叉', 'name': 'OBV死叉', 'min': 35,
     'desc': 'OBV 下穿其30日均线。OBV 均线周期为推断口径。'},
    {'id': 'macd_dead_zero', 'group': '死叉', 'name': 'MACD零轴死叉', 'min': 40,
     'desc': '当日 MACD 死叉，且 DIF < 0（零轴下方死叉）。推断口径。'},
    {'id': 'macd_dead_low', 'group': '死叉', 'name': 'MACD低位死叉', 'min': 130,
     'desc': '当日 MACD 死叉，且 DIF 处于近120日 DIF 区间的下20%分位。推断口径。'},
    {'id': 'kdj_dead_low', 'group': '死叉', 'name': 'KDJ低位死叉', 'min': 15,
     'desc': '当日 KDJ 死叉，且 K 值 < 20。推断口径。'},
    # id=50 股价上穿{p}
    {'id': 'cross_ma5', 'group': '上穿均线', 'name': '股价上穿5日线', 'min': 7,
     'desc': '昨收 ≤ 昨MA5 且 今收 > 今MA5（当日穿越）。'},
    {'id': 'cross_ma20', 'group': '上穿均线', 'name': '股价上穿20日线', 'min': 22,
     'desc': '昨收 ≤ 昨MA20 且 今收 > 今MA20（当日穿越）。'},
    {'id': 'cross_ma60', 'group': '上穿均线', 'name': '股价上穿60日线', 'min': 62,
     'desc': '昨收 ≤ 昨MA60 且 今收 > 今MA60（当日穿越）。'},
    {'id': 'cross_ma120', 'group': '上穿均线', 'name': '股价上穿120日线', 'min': 122,
     'desc': '昨收 ≤ 昨MA120 且 今收 > 今MA120（当日穿越）。'},
    {'id': 'cross_ma250', 'group': '上穿均线', 'name': '股价上穿250日线', 'min': 252,
     'desc': '昨收 ≤ 昨MA250 且 今收 > 今MA250（当日穿越）。'},
    # id=59 {p}底背离
    {'id': 'kdj_div', 'group': '底背离', 'name': 'KDJ底背离', 'min': 60,
     'desc': '近60日最后两个收盘价局部低点（间隔≥5根、后点在近10根内）：价创新低而 K 值抬高。推断口径。'},
    {'id': 'skdj_div', 'group': '底背离', 'name': 'SKDJ底背离', 'min': 60,
     'desc': '同 KDJ 底背离，指标换为 SKDJ（慢速随机：RSV=EMA(9日RSV,3)，K=EMA(RSV,3)，D=MA(K,3)）。推断口径。'},
    # id=61-70 K线形态（原配置只有名称，算法全部自写，推断口径）
    {'id': 'pat_yiyang3', 'group': 'K线形态', 'name': '一阳三线', 'min': 22,
     'desc': '当日阳线，开盘价低于 MA5/MA10/MA20 三线、收盘价高于三线（一阳穿三线）。推断口径。'},
    {'id': 'pat_2needle', 'group': 'K线形态', 'name': '双针探底', 'min': 3,
     'desc': '相邻两日均为长下影（下影≥2倍实体且≥昨收2%），且两日最低价相差≤1%。推断口径。'},
    {'id': 'pat_uptrend', 'group': 'K线形态', 'name': '上升通道', 'min': 45,
     'desc': '近20日均高 > 前20日均高、近20日均低 > 前20日均低，且 MA20 较5日前上行（高低点同步抬高）。推断口径。'},
    {'id': 'pat_ma_glue', 'group': 'K线形态', 'name': '均线粘合', 'min': 32,
     'desc': 'MA5/MA10/MA20/MA30 四线最大值与最小值之差 ≤ 2%。推断口径。'},
    {'id': 'pat_longyang', 'group': 'K线形态', 'name': '夺命长阳', 'min': 62,
     'desc': '高位放量长阳警示：近60日涨幅≥30% 后，当日涨幅≥7% 且成交量 > 2倍前5日均量。推断口径。'},
    {'id': 'pat_barefoot', 'group': 'K线形态', 'name': '光脚阳线', 'min': 2,
     'desc': '阳线且开盘价≈最低价（下影 ≤ 开盘价0.1%，即无下影线）。推断口径。'},
    {'id': 'pat_fakeyin', 'group': 'K线形态', 'name': '假阴线', 'min': 2,
     'desc': '当日收盘 < 开盘（阴线形态）但收盘 > 昨收（实际上涨），即高开低走仍收涨。'},
    {'id': 'pat_upshadow', 'group': 'K线形态', 'name': '长上阴影线', 'min': 2,
     'desc': '上影线 ≥ 2倍实体 且 上影线占当日振幅 ≥ 60%。推断口径。'},
    {'id': 'pat_needle', 'group': 'K线形态', 'name': '金针探底', 'min': 2,
     'desc': '下影线 ≥ 2倍实体 且 下影线 ≥ 昨收3%。推断口径。'},
    {'id': 'pat_engulf', 'group': 'K线形态', 'name': '阳包阴', 'min': 2,
     'desc': '昨日阴线、今日阳线，且今收 ≥ 昨开、今开 ≤ 昨收（阳线实体包住昨日阴线实体）。'},
    # --- 以下为第二批形态：单根 → 两根 → 三根 → 位置形态，全部基于不复权日线 ---
    {'id': 'pat_bald', 'group': 'K线形态', 'name': '光头阳线', 'min': 2,
     'desc': '阳线且收盘价≈最高价（上影 ≤ 收盘价0.1%，即无上影线）。推断口径。'},
    {'id': 'pat_marubozu', 'group': 'K线形态', 'name': '光头光脚阳线', 'min': 2,
     'desc': '大阳线：收盘≈最高、开盘≈最低（上下影均 ≤ 0.1%），实体涨幅 ≥ 3%。推断口径。'},
    {'id': 'pat_doji', 'group': 'K线形态', 'name': '十字星', 'min': 3,
     'desc': '实体 ≤ 当日振幅10%，且振幅 ≥ 昨收2%（多空均衡的十字星）。推断口径。'},
    {'id': 'pat_bigyin', 'group': 'K线形态', 'name': '大阴线', 'min': 3,
     'desc': '阴线且跌幅 ≥ 5%，实体占当日振幅 ≥ 70%（实体饱满的大阴线）。推断口径。'},
    {'id': 'pat_yizi', 'group': 'K线形态', 'name': '一字涨停', 'min': 2,
     'desc': '开盘=最高=最低=收盘（一字线），且涨幅 ≥ 9.5%。推断口径。'},
    {'id': 'pat_yinbao', 'group': 'K线形态', 'name': '阴包阳', 'min': 2,
     'desc': '昨日阳线、今日阴线，且今开 ≥ 昨收、今收 ≤ 昨开（阴线实体包住昨日阳线实体）。'},
    {'id': 'pat_pregnan', 'group': 'K线形态', 'name': '孕线', 'min': 3,
     'desc': '今日最高/最低均落在昨日 K 线范围内，昨实体 ≥ 3% 且今日实体 ≤ 昨日实体一半（大孕小）。推断口径。'},
    {'id': 'pat_gapup', 'group': 'K线形态', 'name': '跳空高开', 'min': 3,
     'desc': '今日开盘价 > 昨日最高价，且跳空幅度（今开/昨高-1）≥ 1%（开盘即缺口）。推断口径。'},
    {'id': 'pat_red3', 'group': 'K线形态', 'name': '红三兵', 'min': 5,
     'desc': '连续三根阳线，收盘逐日抬高，且每日开盘落在前日实体内（红三兵）。推断口径。'},
    {'id': 'pat_crow3', 'group': 'K线形态', 'name': '三只乌鸦', 'min': 5,
     'desc': '连续三根阴线，收盘逐日走低，且末日收盘跌破首日开盘（红三兵的镜像）。推断口径。'},
    {'id': 'pat_morning', 'group': 'K线形态', 'name': '早晨之星', 'min': 6,
     'desc': '近3日：第1日阴线跌≥1.2%，第2日小实体（≤2%），第3日阳线涨≥1.2%且收盘收复第1日收盘。推断口径。'},
    {'id': 'pat_evening', 'group': 'K线形态', 'name': '黄昏之星', 'min': 6,
     'desc': '近3日：第1日阳线涨≥1.2%，第2日小实体（≤2%），第3日阴线跌≥1.2%且收盘失守第1日收盘。推断口径。'},
    {'id': 'pat_hammer', 'group': 'K线形态', 'name': '锤子线', 'min': 61,
     'desc': '下影 ≥ 2倍实体、上影 ≤ 实体，且收盘处于近60日振幅的下30%分位（低位长下影）。推断口径。'},
    {'id': 'pat_star', 'group': 'K线形态', 'name': '射击之星', 'min': 61,
     'desc': '上影 ≥ 2倍实体、下影 ≤ 实体，且收盘处于近60日振幅的上30%分位（高位长上影）。推断口径。'},
    {'id': 'pat_doji_low', 'group': 'K线形态', 'name': '低位十字星', 'min': 61,
     'desc': '十字星 且 收盘处于近60日振幅的下30%分位（下跌末端的变盘信号）。推断口径。'},
    # A5 一键选股（ycs_select/stock.html alt 原文，精确数学定义）
    {'id': 'ycs_duotou', 'group': '一键选股', 'name': '多头排列', 'min': 60,
     'desc': '原文：均线呈现多头排列，且 ma5>ma10>ma20>ma30>ma60 的个股。'},
    {'id': 'ycs_short_up', 'group': '一键选股', 'name': '短线突破', 'min': 22,
     'desc': '原文：股价从下向上穿越5日、10日和20日均线中的两个以上（包括两个）的个股汇总。'},
    {'id': 'ycs_mid_up', 'group': '一键选股', 'name': '中线突破', 'min': 92,
     'desc': '原文：股价从下向上穿越30日、60日和90日均线中的两个以上（包括两个）的个股汇总。'},
    {'id': 'ycs_short_dn', 'group': '一键选股', 'name': '短线跌破', 'min': 22,
     'desc': '原文：股价从上向下穿越5日、10日和20日均线中的两个以上（包括两个）的个股汇总。'},
    {'id': 'ycs_mid_dn', 'group': '一键选股', 'name': '中线跌破', 'min': 92,
     'desc': '原文：股价从上向下穿越30日、60日和90日均线中的两个以上（包括两个）的个股汇总。'},
    {'id': 'ycs_consolid', 'group': '一键选股', 'name': '长期盘整', 'min': 150,
     'desc': '原文：150个交易日振幅30%以下的个股。振幅口径=(150日最高-150日最低)/150日最低。'},
]

COND_BY_ID = {c['id']: c for c in CONDITIONS}

UNAVAILABLE = [
    {'name': 'DDE大单流入超1/2/5/10亿', 'reason': '需大单资金流数据（B级），本地日线无法计算'},
    {'name': '板块热点 / DDE前列 / 小板活跃', 'reason': '需大单净流入与DDE数据（B级）'},
    {'name': '庄散博弈', 'reason': '大决策云端指标「上」模型（C级），算法不在本地'},
]

RANK_METRICS = [
    {'id': 'chg', 'name': '涨幅前列'},
    {'id': 'chg_asc', 'name': '跌幅前列'},
    {'id': 'turnover', 'name': '换手前列'},
]
RANK_PERIODS = [3, 5, 10, 30]


def meta():
    groups = []
    seen = {}
    for c in CONDITIONS:
        g = seen.get(c['group'])
        if g is None:
            g = {'group': c['group'], 'conditions': []}
            seen[c['group']] = g
            groups.append(g)
        g['conditions'].append({k: c[k] for k in ('id', 'name', 'desc')})
    return {
        'ok': True,
        'groups': groups,
        'unavailable': UNAVAILABLE,
        'rank_metrics': RANK_METRICS,
        'rank_periods': RANK_PERIODS,
        'note': '全部条件基于本地不复权日线的最新一根K线判定，具体口径见各条件说明。',
    }


# ---------- 单股计算 ----------

def _ctx_of(df):
    c = df['close'].values.astype(float)
    o = df['open'].values.astype(float)
    h = df['high'].values.astype(float)
    l = df['low'].values.astype(float)
    v = df['volume'].values.astype(float)
    dif, dea = _macd(c)
    K, D = _kdj(h, l, c)
    sk, _sd = _skdj(h, l, c)
    obv = _obv(c, v)
    return {
        'c': c, 'o': o, 'h': h, 'l': l, 'v': v, 'n': len(c),
        'ma': {p: _ma(c, p) for p in (5, 10, 20, 30, 60, 90, 120, 250)},
        'dif': dif, 'dea': dea, 'K': K, 'D': D, 'sk': sk,
        'obv': obv, 'obv_ma': _ma(obv, 30),
    }


def _eval_cond(cid, x):
    c, o, h, l, v, n = x['c'], x['o'], x['h'], x['l'], x['v'], x['n']
    ma = x['ma']
    if n < COND_BY_ID[cid]['min']:
        return False
    if cid == 'box_break':
        return c[-1] > h[-21:-1].max()
    if cid == 'vol_break':
        return c[-1] > h[-21:-1].max() and v[-1] > 2 * v[-6:-1].mean()
    if cid in ('ma_bull', 'ycs_duotou'):
        ms = [ma[p][-1] for p in (5, 10, 20, 30, 60)]
        return not any(np.isnan(ms)) and all(ms[i] > ms[i + 1] for i in range(4))
    if cid == 'ma_bear':
        ms = [ma[p][-1] for p in (5, 10, 20, 30, 60)]
        return not any(np.isnan(ms)) and all(ms[i] < ms[i + 1] for i in range(4))
    if cid == 'macd_gold':
        return _cross_up(x['dif'], x['dea'])
    if cid == 'macd_dead':
        return _cross_dn(x['dif'], x['dea'])
    if cid == 'kdj_gold':
        return _cross_up(x['K'], x['D'])
    if cid == 'kdj_dead':
        return _cross_dn(x['K'], x['D'])
    if cid == 'obv_gold':
        return _cross_up(x['obv'], x['obv_ma'])
    if cid == 'obv_dead':
        return _cross_dn(x['obv'], x['obv_ma'])
    if cid == 'macd_gold2':
        if not _cross_up(x['dif'], x['dea']):
            return False
        idx = _gold_indices(x['dif'], x['dea'], 31)
        return len(idx) >= 2 and x['dif'][idx[-1]] > x['dif'][idx[-2]]
    if cid == 'kdj_gold2':
        if not _cross_up(x['K'], x['D']):
            return False
        idx = _gold_indices(x['K'], x['D'], 31)
        return len(idx) >= 2 and x['K'][idx[-1]] > x['K'][idx[-2]]
    if cid in ('macd_gold_low', 'macd_dead_low'):
        dif = x['dif']
        lo = np.nanpercentile(dif[-120:], 20)
        ok = dif[-1] <= lo
        return ok and (_cross_up(dif, x['dea']) if cid == 'macd_gold_low' else _cross_dn(dif, x['dea']))
    if cid == 'kdj_gold_low':
        return _cross_up(x['K'], x['D']) and x['K'][-1] < 20
    if cid == 'kdj_dead_low':
        return _cross_dn(x['K'], x['D']) and x['K'][-1] < 20
    if cid == 'macd_gold_zero':
        return _cross_up(x['dif'], x['dea']) and x['dif'][-1] > 0
    if cid == 'macd_dead_zero':
        return _cross_dn(x['dif'], x['dea']) and x['dif'][-1] < 0
    if cid.startswith('cross_ma'):
        p = int(cid[8:])
        return _cross_up(c, ma[p])
    if cid == 'kdj_div':
        return _divergence(c, x['K'])
    if cid == 'skdj_div':
        return _divergence(c, x['sk'])
    if cid == 'pat_yiyang3':
        ms = [ma[p][-1] for p in (5, 10, 20)]
        return c[-1] > o[-1] and o[-1] < min(ms) and c[-1] > max(ms)
    if cid == 'pat_2needle':
        for i in (-1, -2):
            body = abs(c[i] - o[i])
            lower = min(o[i], c[i]) - l[i]
            if lower < 2 * body or lower < 0.02 * c[i - 1]:
                return False
        return abs(l[-1] - l[-2]) <= 0.01 * min(l[-1], l[-2])
    if cid == 'pat_uptrend':
        return (h[-20:].mean() > h[-40:-20].mean() and l[-20:].mean() > l[-40:-20].mean()
                and ma[20][-1] > ma[20][-6])
    if cid == 'pat_ma_glue':
        ms = [ma[p][-1] for p in (5, 10, 20, 30)]
        if any(np.isnan(ms)):
            return False
        return max(ms) / min(ms) - 1 <= 0.02
    if cid == 'pat_longyang':
        return (c[-1] / c[-61] - 1 >= 0.30 and c[-1] / c[-2] - 1 >= 0.07
                and c[-1] > o[-1] and v[-1] > 2 * v[-6:-1].mean())
    if cid == 'pat_barefoot':
        return c[-1] > o[-1] and (o[-1] - l[-1]) <= 0.001 * o[-1]
    if cid == 'pat_fakeyin':
        return c[-1] < o[-1] and c[-1] > c[-2]
    if cid == 'pat_upshadow':
        if h[-1] <= l[-1]:
            return False
        upper = h[-1] - max(o[-1], c[-1])
        return upper >= 2 * abs(c[-1] - o[-1]) and upper / (h[-1] - l[-1]) >= 0.6
    if cid == 'pat_needle':
        lower = min(o[-1], c[-1]) - l[-1]
        return lower >= 2 * abs(c[-1] - o[-1]) and lower >= 0.03 * c[-2]
    if cid == 'pat_engulf':
        return c[-2] < o[-2] and c[-1] > o[-1] and c[-1] >= o[-2] and o[-1] <= c[-2]
    # --- 第二批形态 ---
    if cid == 'pat_bald':
        return c[-1] > o[-1] and h[-1] - c[-1] <= 0.001 * c[-1]
    if cid == 'pat_marubozu':
        return (c[-1] > o[-1] and h[-1] - c[-1] <= 0.001 * c[-1]
                and o[-1] - l[-1] <= 0.001 * o[-1] and c[-1] / o[-1] - 1 >= 0.03)
    if cid == 'pat_doji':
        rng = h[-1] - l[-1]
        return rng >= 0.02 * c[-2] and abs(c[-1] - o[-1]) <= 0.1 * rng
    if cid == 'pat_bigyin':
        rng = h[-1] - l[-1]
        return (c[-1] < o[-1] and c[-1] / c[-2] - 1 <= -0.05
                and rng > 0 and (o[-1] - c[-1]) / rng >= 0.7)
    if cid == 'pat_yizi':
        return h[-1] - l[-1] <= 1e-6 * c[-1] and c[-1] / c[-2] - 1 >= 0.095
    if cid == 'pat_yinbao':
        return c[-2] > o[-2] and c[-1] < o[-1] and o[-1] >= c[-2] and c[-1] <= o[-2]
    if cid == 'pat_pregnan':
        return (h[-1] <= h[-2] and l[-1] >= l[-2]
                and abs(c[-2] - o[-2]) >= 0.03 * c[-3]
                and abs(c[-1] - o[-1]) <= 0.5 * abs(c[-2] - o[-2]))
    if cid == 'pat_gapup':
        return o[-1] > h[-2] and o[-1] / h[-2] - 1 >= 0.01
    if cid == 'pat_red3':
        return all(c[i] > o[i] and c[i] > c[i - 1] and o[i - 1] <= o[i] <= c[i - 1]
                   for i in (-3, -2, -1))
    if cid == 'pat_crow3':
        return all(c[i] < o[i] and c[i] < c[i - 1] for i in (-3, -2, -1)) and c[-1] < o[-3]
    if cid == 'pat_morning':
        return (c[-3] < o[-3] and c[-3] / c[-4] - 1 <= -0.012
                and abs(c[-2] - o[-2]) <= 0.02 * c[-3]
                and c[-1] > o[-1] and c[-1] / c[-2] - 1 >= 0.012
                and c[-1] >= c[-3])
    if cid == 'pat_evening':
        return (c[-3] > o[-3] and c[-3] / c[-4] - 1 >= 0.012
                and abs(c[-2] - o[-2]) <= 0.02 * c[-3]
                and c[-1] < o[-1] and c[-1] / c[-2] - 1 <= -0.012
                and c[-1] <= c[-3])
    if cid in ('pat_hammer', 'pat_star'):
        body = abs(c[-1] - o[-1])
        upper = h[-1] - max(o[-1], c[-1])
        lower = min(o[-1], c[-1]) - l[-1]
        hi, lo = h[-60:].max(), l[-60:].min()
        if hi <= lo:
            return False
        pos = (c[-1] - lo) / (hi - lo)
        if cid == 'pat_hammer':
            return lower >= 2 * body and upper <= body and pos <= 0.3
        return upper >= 2 * body and lower <= body and pos >= 0.7
    if cid == 'pat_doji_low':
        rng = h[-1] - l[-1]
        hi, lo = h[-60:].max(), l[-60:].min()
        if hi <= lo or rng < 0.02 * c[-2]:
            return False
        return abs(c[-1] - o[-1]) <= 0.1 * rng and (c[-1] - lo) / (hi - lo) <= 0.3
    if cid == 'ycs_short_up':
        return _cross_count(c, [ma[p] for p in (5, 10, 20)], up=True) >= 2
    if cid == 'ycs_mid_up':
        return _cross_count(c, [ma[p] for p in (30, 60, 90)], up=True) >= 2
    if cid == 'ycs_short_dn':
        return _cross_count(c, [ma[p] for p in (5, 10, 20)], up=False) >= 2
    if cid == 'ycs_mid_dn':
        return _cross_count(c, [ma[p] for p in (30, 60, 90)], up=False) >= 2
    if cid == 'ycs_consolid':
        hi, lo = h[-150:].max(), l[-150:].min()
        return lo > 0 and (hi - lo) / lo < 0.30
    raise ValueError('未知条件: %s' % cid)


def _read_tail(csv_path):
    df = pd.read_csv(csv_path, usecols=['timestamps', 'open', 'high', 'low', 'close', 'volume'])
    df = df.dropna(subset=['open', 'high', 'low', 'close'])
    df = df[df['close'] > 0]
    df['volume'] = df['volume'].fillna(0)
    return df.tail(TAIL).reset_index(drop=True)


def _scan_one_cond(item, cond_ids, match_all):
    code, name, csv_path = item
    try:
        df = _read_tail(csv_path)
        if len(df) < 2:
            return None
        x = _ctx_of(df)
        hits = [cid for cid in cond_ids if _eval_cond(cid, x)]
        ok = (len(hits) == len(cond_ids)) if match_all else bool(hits)
        if not ok:
            return None
        c = x['c']
        return {
            'code': code, 'name': name,
            'close': round(float(c[-1]), 2),
            'pct': round(float(c[-1] / c[-2] - 1) * 100, 2),
            'hit_ids': hits,
            'hits': [COND_BY_ID[cid]['name'] for cid in hits],
            'date': str(df['timestamps'].iloc[-1])[:10],
        }
    except Exception:
        return None


def _float_share_latest(code, name):
    """最新流通股本（万股），来自 daily_indicators.csv 最后一行；缺失返回 None。"""
    path = os.path.join(DATA_ROOT, '%s_%s' % (code, name), '日线', '%s_daily_indicators.csv' % code)
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_csv(path, usecols=['trade_date', 'float_share'])
        df = df.dropna()
        df = df[df['float_share'] > 0]
        if df.empty:
            return None
        return float(df['float_share'].iloc[-1])
    except Exception:
        return None


def _scan_one_rank(item, metric, period):
    code, name, csv_path = item
    try:
        df = _read_tail(csv_path)
        if len(df) < period + 1:
            return None
        c = df['close'].values.astype(float)
        chg = (c[-1] / c[-1 - period] - 1) * 100
        row = {
            'code': code, 'name': name,
            'close': round(float(c[-1]), 2),
            'pct': round(float(c[-1] / c[-2] - 1) * 100, 2),
            'chg': round(float(chg), 2),
            'date': str(df['timestamps'].iloc[-1])[:10],
        }
        if metric == 'turnover':
            fs = _float_share_latest(code, name)
            if not fs:
                return None
            vol = df['volume'].values.astype(float)[-period:]
            row['turnover'] = round(float(vol.sum() / (fs * 1e4) * 100), 2)
        return row
    except Exception:
        return None


# ---------- 任务 ----------

def start(payload):
    if STATE['running']:
        raise Busy('技术选股正在进行中，请等待完成')
    mode = str(payload.get('mode') or 'cond')
    code_list = normalize_codes(payload.get('codes'))
    if mode == 'cond':
        cond_ids = [str(c) for c in (payload.get('conditions') or [])]
        if not cond_ids:
            raise ValueError('请至少选择一个条件')
        unknown = [c for c in cond_ids if c not in COND_BY_ID]
        if unknown:
            raise ValueError('未知条件: %s' % ', '.join(unknown))
        match_all = str(payload.get('match') or 'all') == 'all'
        rank = None
    elif mode == 'rank':
        cond_ids, match_all = [], False
        rank = payload.get('rank') or {}
        metric = str(rank.get('metric') or 'chg')
        if metric not in ('chg', 'chg_asc', 'turnover'):
            raise ValueError('排名指标必须是 chg / chg_asc / turnover')
        try:
            period = int(rank.get('period') or 5)
            top = int(rank.get('top') or 50)
        except (TypeError, ValueError):
            raise ValueError('周期与数量必须是整数')
        if period not in RANK_PERIODS:
            raise ValueError('统计周期必须是 3/5/10/30 日')
        if not 1 <= top <= 500:
            raise ValueError('排名数量必须在 1~500 之间')
        rank = {'metric': metric, 'period': period, 'top': top}
    else:
        raise ValueError('mode 必须是 cond 或 rank')

    def work():
        _start(STATE)
        try:
            stocks = _enumerate_daily()
            if code_list:
                keep = set(code_list)
                by_code = {s[0]: s for s in stocks}
                picked = [by_code[c] for c in code_list if c in by_code]
                missing = [c for c in code_list if c not in by_code]
            else:
                picked, missing = stocks, []
            STATE['total'] = len(picked)
            rows, done = [], 0
            with ThreadPoolExecutor(max_workers=min(8, max(1, len(picked)))) as ex:
                if mode == 'cond':
                    futs = [ex.submit(_scan_one_cond, it, cond_ids, match_all) for it in picked]
                else:
                    futs = [ex.submit(_scan_one_rank, it, rank['metric'], rank['period']) for it in picked]
                for fut in as_completed(futs):
                    done += 1
                    STATE['done'] = done
                    try:
                        row = fut.result()
                        if row:
                            rows.append(row)
                    except Exception:
                        pass
            if mode == 'cond':
                rows.sort(key=lambda r: (-len(r['hit_ids']), -r['pct']))
            elif rank['metric'] == 'chg_asc':
                rows.sort(key=lambda r: r['chg'])
                rows = rows[:rank['top']]
            else:
                key = 'turnover' if rank['metric'] == 'turnover' else 'chg'
                rows.sort(key=lambda r: r.get(key, 0), reverse=True)
                rows = rows[:rank['top']]
            now = datetime.now()
            STATE['results'] = {
                'mode': mode,
                'conditions': [{k: COND_BY_ID[c][k] for k in ('id', 'name', 'desc')} for c in cond_ids],
                'match': 'all' if match_all else 'any',
                'rank': rank,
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
    if mode == 'cond':
        msg = '技术选股已启动（%s，%d 个条件，%s）' % (scope, len(cond_ids), '全部命中' if match_all else '任一命中')
    else:
        msg = '阶段排名已启动（%s，%s，%d日，前%d）' % (
            scope, rank['metric'], rank['period'], rank['top'])
    return {'ok': True, 'msg': msg}


def _save(data):
    try:
        os.makedirs(RESULT_ROOT, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        payload = json.dumps(data, ensure_ascii=False)
        with open(os.path.join(RESULT_ROOT, 'techsel_%s.json' % stamp), 'w', encoding='utf-8') as fp:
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
# -*- coding: utf-8 -*-
"""构建策略选股用的「历史面板」：每只股票每天一行的全字段截面，按月落 parquet。

与 jrsds_build_snapshot.py 的关系
  - 那份是「只取最新一天」，输出 snapshot.js 给前端直接 <script> 引用；
  - 这份是「最近 N 年每一天都留」，按月分区写 parquet，供服务端 /api/snapshot?date= 切片。
  - 118 个字段的口径与 snapshot 完全一致：先在全历史上向量化求值，再截取尾部，
    避免 EMA99 / 60 日新高这类窗口在截断后失真。

用法
  python jrsds_build_panel.py                     # 默认 3 年 → jrsds_xuangu/panel
  python jrsds_build_panel.py --years 1
  python jrsds_build_panel.py --root D:\\tech\\data --out panel --limit 200   # 抽样自测

产物
  panel/ym=YYYY-MM/part-NNN.parquet   每月一个分区（多 part）
  panel/_meta.json                    {dates, fields, stocks, built_at, ...}
  panel/_build.log                    构建日志（进度 + 告警）
"""
import argparse
import glob
import json
import os
import re
import sys
import time
import traceback

import numpy as np
import pandas as pd

# ---------- 源数据列 ----------
DAILY_COLS = ['timestamps', 'open', 'high', 'low', 'close', 'pre_close', 'change',
              'pct_chg', 'volume', 'amount', 'is_limit_up', 'is_limit_down',
              'is_ex_dividend', 'vol_ratio_5', 'amt_ratio_20']
IND_COLS = ['trade_date', 'turnover_rate', 'turnover_rate_f', 'volume_ratio',
            'pe', 'pe_ttm', 'pb', 'ps', 'ps_ttm', 'dv_ratio', 'dv_ttm',
            'total_share', 'float_share', 'free_share', 'total_mv', 'circ_mv']
FEAT_COLS = ['DIF', 'DEA', 'MACD', 'DIF_W', 'DEA_W', 'MACD_W',
             'MA5', 'MA10', 'MA20', 'MA30', 'MA60', 'MA100', 'MA120', 'MA200',
             'K', 'D', 'J', 'BOLL_UB', 'BOLL_MB', 'BOLL_LB',
             'RSI6', 'RSI12', 'RSI14', 'RSI24', 'ATR14', 'ATR14_Pct', 'CCI14',
             'OBV', 'OBV_MA30', 'OBV_Slope10', 'ROC10', 'BB_Width',
             'MA30_Slope', 'ADX14', 'PLUS_DI14', 'MINUS_DI14']

SIGNAL_COLS = [
    'sig_macd_gold', 'sig_macd_dead', 'sig_macd_gold_above0', 'sig_macd_gold_below0',
    'sig_macd_above0', 'sig_macd_below0', 'sig_macd_bar_up',
    'sig_kdj_gold', 'sig_kdj_dead', 'sig_kdj_oversold', 'sig_kdj_overbought',
    'sig_ma_bull', 'sig_ma_bear',
    'sig_cross_ma5', 'sig_cross_ma10', 'sig_cross_ma20', 'sig_cross_ma60',
    'sig_break_ma5', 'sig_break_ma10', 'sig_break_ma20', 'sig_break_ma60',
    'sig_high20', 'sig_high60', 'sig_low20', 'sig_low60',
    'sig_vol_surge', 'sig_vol_shrink', 'sig_rsi_oversold', 'sig_rsi_overbought',
    'sig_boll_up', 'sig_boll_down',
]
DERIVED_COLS = ['amplitude', 'chg5', 'chg10', 'chg20', 'chg60', 'dev_ma20', 'dev_ma60',
                'pos20', 'pos60', 'up_days', 'down_days',
                # 回踩三策略（观察/转强/严格版）用的派生列
                'dev_ma10', 'mx_prev', 'mx_peak10', 'close_gt_open']
FIVE_COLS = ['bb_bull', 'bb_gap', 'gs_zone', 'gs_gap', 'radar_bull', 'radar_gap',
             'trend_pos_ok', 'trend_pos', 'org_active', 'org_mx', 'five_score']

# 输出列顺序 = fields.js 的排列习惯（行情/状态/量能/估值/市值/指标/派生/信号/功能面）
BASE_COLS = ['open', 'high', 'low', 'close', 'pre_close', 'change', 'pct_chg',
             'is_limit_up', 'is_limit_down', 'is_ex_dividend',
             'volume', 'amount', 'volume_ratio', 'vol_ratio_5', 'amt_ratio_20',
             'pe', 'pe_ttm', 'pb', 'ps', 'ps_ttm', 'dv_ratio', 'dv_ttm',
             'total_share', 'float_share', 'free_share', 'total_mv', 'circ_mv',
             'turnover_rate', 'turnover_rate_f'] + FEAT_COLS
ALL_COLS = BASE_COLS + DERIVED_COLS + SIGNAL_COLS + FIVE_COLS

# 面板里额外的定位列
#   date  该股在这一行所属截面上「真实的最后交易日」（停牌期沿用旧值，前端「非停牌」靠它）
#   dt    截面日期（= 全市场交易日历上的那一天，用于分区与按日切片）
ID_COLS = ['code', 'name', 'date', 'dt']

DAYS_PER_YEAR = 244


def _to_dt(s):
    """把各种日期写法统一成 YYYY-MM-DD 字符串（失败为 NaT）。

    源文件里三种写法混着来：'2026-10-26'（daily.timestamps）、
    20261026 或 20261026.0（indicators.trade_date / adj_factor）、
    datetime（features 索引）。数值型必须先转整数，否则 pd.to_datetime
    会把它当成 1970 年起的纳秒时间戳。
    """
    if pd.api.types.is_datetime64_any_dtype(s):
        return pd.to_datetime(s).dt.strftime('%Y-%m-%d')
    if pd.api.types.is_numeric_dtype(s):
        t = s.astype('int64', errors='ignore').astype(str)
    else:
        t = s.astype(str).str.replace(r'[^0-9]', '', regex=True)
    t = t.str.slice(0, 8)
    t = t.where(t.str.len() == 8, None)
    return pd.to_datetime(t, format='%Y%m%d', errors='coerce').dt.strftime('%Y-%m-%d')


def _ema(s, n):
    """同花顺 EMA(X,N)：首值取 X[0]，其后 2/(N+1) 递推 —— 与 pandas ewm(adjust=False) 等价。"""
    return s.ewm(span=n, adjust=False).mean()


def _consecutive(mask):
    """连续 True 的累计天数（遇 False 归零）。第 i 个值 = 从 i 往前连续成立的个数。"""
    m = mask.fillna(False).to_numpy(dtype=bool)
    out = np.zeros(len(m), dtype=np.int32)
    run = 0
    for i in range(len(m)):
        run = run + 1 if m[i] else 0
        out[i] = run
    return pd.Series(out, index=mask.index)


def _gt(a, b):
    return (a > b) & a.notna() & b.notna()


def _lt(a, b):
    return (a < b) & a.notna() & b.notna()


def compute_signals(df):
    """向量化版 compute_signals：列名与语义逐条对齐 snapshot 里的逐日实现。

    close_s / vol_s 是 features 侧（滞后则向前填充）的价格与成交量，
    与原实现「取 features 尾部最后一行」等价。
    """
    out = {}
    close = df['close_s'] if 'close_s' in df.columns else df['close']
    dif, dea = df.get('DIF'), df.get('DEA')

    if dif is not None and dea is not None:
        dif0, dea0 = dif, dea
        dif1, dea1 = dif.shift(1), dea.shift(1)
        gold = _gt(dif0, dea0) & (dif1 <= dea1) & dif1.notna() & dea1.notna()
        dead = _lt(dif0, dea0) & (dif1 >= dea1) & dif1.notna() & dea1.notna()
        out['sig_macd_gold'] = gold
        out['sig_macd_dead'] = dead
        out['sig_macd_gold_above0'] = gold & _gt(dif0, pd.Series(0.0, index=df.index))
        out['sig_macd_gold_below0'] = gold & _lt(dif0, pd.Series(0.0, index=df.index))
        out['sig_macd_above0'] = _gt(dif0, pd.Series(0.0, index=df.index)) & \
            _gt(dea0, pd.Series(0.0, index=df.index))
        out['sig_macd_below0'] = _lt(dif0, pd.Series(0.0, index=df.index)) & \
            _lt(dea0, pd.Series(0.0, index=df.index))
        mac = df.get('MACD')
        if mac is not None:
            out['sig_macd_bar_up'] = _gt(mac, mac.shift(1))

    k, d = df.get('K'), df.get('D')
    if k is not None and d is not None:
        k1, d1 = k.shift(1), d.shift(1)
        out['sig_kdj_gold'] = _gt(k, d) & (k1 <= d1) & k1.notna() & d1.notna()
        out['sig_kdj_dead'] = _lt(k, d) & (k1 >= d1) & k1.notna() & d1.notna()
        out['sig_kdj_oversold'] = _lt(k, pd.Series(20.0, index=df.index))
        out['sig_kdj_overbought'] = _gt(k, pd.Series(80.0, index=df.index))

    ma5, ma10, ma20, ma60 = df.get('MA5'), df.get('MA10'), df.get('MA20'), df.get('MA60')
    if ma5 is not None and ma10 is not None and ma20 is not None:
        out['sig_ma_bull'] = _gt(ma5, ma10) & _gt(ma10, ma20)
        out['sig_ma_bear'] = _lt(ma5, ma10) & _lt(ma10, ma20)
    for key, ma in (('ma5', ma5), ('ma10', ma10), ('ma20', ma20), ('ma60', ma60)):
        if ma is None:
            continue
        m1 = ma.shift(1)
        c1 = close.shift(1)
        out['sig_cross_' + key] = _gt(close, ma) & (c1 <= m1) & c1.notna() & m1.notna()
        out['sig_break_' + key] = _lt(close, ma) & (c1 >= m1) & c1.notna() & m1.notna()

    for n in (20, 60):
        hi = close.rolling(n, min_periods=n).max()
        lo = close.rolling(n, min_periods=n).min()
        out['sig_high%d' % n] = (close >= hi) & hi.notna()
        out['sig_low%d' % n] = (close <= lo) & lo.notna()

    vol = df['vol_s'] if 'vol_s' in df.columns else df.get('volume')
    if vol is not None:
        # 原实现用「前 5 日里非 0 的量取平均」：先把 0 量置空再 rolling
        v_prev = vol.shift(1)
        avg5 = v_prev.where(v_prev > 0).rolling(5, min_periods=1).mean()
        out['sig_vol_surge'] = (vol > avg5 * 1.5) & vol.notna() & avg5.notna()
        out['sig_vol_shrink'] = (vol < avg5 * 0.6) & vol.notna() & avg5.notna()

    rsi6 = df.get('RSI6')
    if rsi6 is not None:
        out['sig_rsi_oversold'] = _lt(rsi6, pd.Series(20.0, index=df.index))
        out['sig_rsi_overbought'] = _gt(rsi6, pd.Series(80.0, index=df.index))

    ub, lb = df.get('BOLL_UB'), df.get('BOLL_LB')
    if ub is not None and lb is not None:
        ub1, lb1, c1 = ub.shift(1), lb.shift(1), close.shift(1)
        out['sig_boll_up'] = _gt(close, ub) & (c1 <= ub1) & c1.notna() & ub1.notna()
        out['sig_boll_down'] = _lt(close, lb) & (c1 >= lb1) & c1.notna() & lb1.notna()

    return out


def compute_derived(df):
    """区间涨幅 / 均线偏离 / 区间位置 / 连涨连跌 / 振幅。"""
    out = {}
    close = df['close_s'] if 'close_s' in df.columns else df['close']
    for n in (5, 10, 20, 60):
        prev = close.shift(n)
        out['chg%d' % n] = ((close / prev - 1) * 100).round(2)
    ma20, ma60 = df.get('MA20'), df.get('MA60')
    if ma20 is not None:
        out['dev_ma20'] = ((close / ma20 - 1) * 100).round(2)
    if ma60 is not None:
        out['dev_ma60'] = ((close / ma60 - 1) * 100).round(2)
    ma10 = df.get('MA10')
    if ma10 is not None:
        out['dev_ma10'] = ((close / ma10 - 1) * 100).round(2)
    for n in (20, 60):
        hi = close.rolling(n, min_periods=n).max()
        lo = close.rolling(n, min_periods=n).min()
        span = (hi - lo).replace(0, np.nan)
        out['pos%d' % n] = ((close - lo) / span * 100).round(2)
    up = close > close.shift(1)
    down = close < close.shift(1)
    out['up_days'] = _consecutive(up)
    out['down_days'] = _consecutive(down)
    # 振幅用日线的真实高低价（features 侧没有 high/low，缺列时跳过，后面单独补）
    if {'high', 'low', 'pre_close'} <= set(df.columns):
        hi, lo, pc = df['high'], df['low'], df['pre_close']
        out['amplitude'] = ((hi - lo) / pc * 100).round(2)
    return out


def compute_five(df):
    """向量化版五项功能面（前复权价在 df 里已换成 adj 后的列 ax_ 开头）。

    与 snapshot 里 cumpute_five 的逐日实现等价：布尔与比率对「统一等比缩放」不变，
    所以前复权基准取最新因子即可，历史日的结果与「按当日因子复权」完全一致。
    """
    out = {}
    o, h, l, c = df['ax_open'], df['ax_high'], df['ax_low'], df['ax_close']
    n = len(df)
    # 与 snapshot 的逐日实现对齐：历史不足时原实现**不输出**该项，
    # 这里用「到当日为止的行数」做同样的门槛，避免新股提前出现牛熊线等。
    rows = pd.Series(np.arange(1, n + 1), index=df.index)

    jcx = (h + l + o + 2 * c) / 5.0
    mj39 = _ema(jcx, 39)
    mj99 = _ema(jcx, 99)
    ok_bb = rows >= 99
    out['bb_bull'] = ((mj39 >= mj99) & ok_bb).where(ok_bb)
    out['bb_gap'] = ((mj39 / mj99 - 1) * 100).round(3).where(ok_bb)

    ma = {w: c.rolling(w, min_periods=w).mean() for w in (3, 7, 13, 27)}
    base = (ma[3] + ma[7] + ma[13] + ma[27]) / 4.0
    a0 = (h + l + 2 * o + 6 * c) / 10.0
    ok_gs = (rows >= 27) & base.notna() & (base != 0)
    out['gs_zone'] = ((a0 >= base) & ok_gs).where(ok_gs)
    out['gs_gap'] = ((a0 / base - 1) * 100).round(3).where(ok_gs)

    ma7 = c.rolling(7, min_periods=7).mean()
    ma11 = c.rolling(11, min_periods=11).mean()
    dev7 = (c - ma7) / ma7 * 480.0
    dev11 = (c - ma11) / ma11 * 480.0
    d7 = _ema(dev7, 2) * 5.0
    d11 = _ema(dev11, 7) * 5.0
    ok_radar = rows >= 11
    out['radar_bull'] = ((d7 > d11) & ok_radar).where(ok_radar)
    out['radar_gap'] = (d7 - d11).round(3).where(ok_radar)

    mn = l.rolling(10, min_periods=1).min()
    mx = h.rolling(25, min_periods=1).max()
    bdx = (c - mn) / (mx - mn + 1e-4) * 4.0
    pjx = _ema(_ema(bdx, 4), 3)
    ok_tr = rows >= 25
    out['trend_pos_ok'] = ((pjx < 3.2) & ok_tr).where(ok_tr)
    out['trend_pos'] = pjx.round(3).where(ok_tr)

    mc = pd.concat([c, o], axis=1).max(axis=1)
    mo = pd.concat([c, o], axis=1).min(axis=1)
    sy = (h - mc) / mc * 100.0
    xy = (mo - l) / l * 100.0
    c_prev = c.shift(1)
    zf = (c - c_prev) / c_prev * 100.0
    gk = (o - c_prev) / c_prev * 100.0
    yt = (c - o) / o * 100.0
    mxv = pd.concat([sy + xy, zf, yt + xy, yt + sy, xy, sy, gk], axis=1).max(axis=1) * 1.2
    ok_org = (rows >= 2) & c_prev.notna() & (c_prev != 0) & (o != 0) & (l != 0)
    out['org_mx'] = mxv.round(3).where(ok_org)
    out['org_active'] = ((mxv >= 3) & ok_org).where(ok_org)

    keys = ['bb_bull', 'gs_zone', 'radar_bull', 'trend_pos_ok', 'org_active']
    # 原实现：只把「算得出来」的项相加（数据不足时共振数上限会小于 5）
    counted = pd.concat([(out[k] == True).astype('int8') for k in keys], axis=1)  # noqa: E712
    out['five_score'] = counted.sum(axis=1).where(
        pd.concat([out[k] for k in keys], axis=1).notna().any(axis=1))
    return out


def read_one_stock(folder, days, calendar=None):
    """读一只股票的全历史，算出所有字段，返回最近 days 行的 DataFrame。"""
    code_name = os.path.basename(folder)
    m = re.match(r'(\d{6})_?(.*)$', code_name)
    if not m:
        return None
    code, name = m.group(1), m.group(2)
    day_dir = os.path.join(folder, '日线')
    if not os.path.isdir(day_dir):
        return None

    csv_p = os.path.join(day_dir, '%s_daily.csv' % code)
    ind_p = os.path.join(day_dir, '%s_daily_indicators.csv' % code)
    feat_p = os.path.join(day_dir, '%s_daily_features.parquet' % code)
    adj_p = os.path.join(day_dir, '%s_adj_factor.csv' % code)

    parts = []
    if os.path.exists(csv_p):
        d = pd.read_csv(csv_p, usecols=lambda c: c in DAILY_COLS)
        if d.empty or 'timestamps' not in d.columns:
            return None
        d['dt'] = _to_dt(d['timestamps'])
        d = d.drop(columns=['timestamps']).dropna(subset=['dt']).set_index('dt')
        parts.append(d)
    else:
        return None

    if os.path.exists(ind_p):
        i = pd.read_csv(ind_p, usecols=lambda c: c in IND_COLS)
        if not i.empty and 'trade_date' in i.columns:
            i['dt'] = _to_dt(i['trade_date'])
            i = i.drop(columns=['trade_date']).dropna(subset=['dt']).set_index('dt')
            i = i[~i.index.duplicated(keep='last')]
            parts.append(i)

    feat = None
    if os.path.exists(feat_p):
        f = pd.read_parquet(feat_p)
        # 索引可能是 date / 整数 yyyymmdd / DatetimeIndex，统一成 YYYY-MM-DD
        if isinstance(f.index, pd.DatetimeIndex):
            f.index = f.index.strftime('%Y-%m-%d')
        else:
            f = f.reset_index()
            first = f.columns[0]
            if first not in ('date', 'dt'):
                f = f.rename(columns={first: 'date'})
            f['dt'] = _to_dt(f['date'])
            f = f.drop(columns=['date']).dropna(subset=['dt']).set_index('dt')
        f = f[~f.index.duplicated(keep='last')].sort_index()
        keep = [c for c in FEAT_COLS if c in f.columns]
        extra = [c for c in ('close', 'volume') if c in f.columns]
        feat = f[keep + extra]
        # 指标列挂到日线上做显示字段；close/volume 另留在 feat 里做窗口计算
        if keep:
            parts.append(feat[keep])

    df = parts[0]
    for p in parts[1:]:
        if 'close' in p.columns:
            p = p.drop(columns=['close'])
        df = df.join(p, how='outer', rsuffix='_x')

    df = df.sort_index()
    # 价格字段一律以日线为准（指标文件偶有滞后）
    if 'close' not in df.columns:
        return None
    df = df.dropna(subset=['close'])
    if df.empty:
        return None

    # 指标文件滞后时原实现取「尾部最后一行」，等价于向前填充。
    # 估值/市值/换手（indicators.csv）同样滞后：2026-10-26 只有约 1000 只更新到当日，
    # 不做 ffill 的话「市盈率<20」会从 910 只掉到 189 只，与旧快照不一致。
    for c in FEAT_COLS + [x for x in IND_COLS if x != 'trade_date']:
        if c in df.columns:
            df[c] = df[c].ffill()

    # ---- 信号与派生：在 features 自己的交易日序列上求值，再填到日线日期 ----
    # 为什么不用日线序列：features 滞后的股票（例如停在 10-23）在 10-26 会被
    # ffill 成与前一日相同，shift(1) 比较就永远不成立；先在 features 序列上算，
    # 再 ffill，才与 snapshot「取 features 最后一行」的口径一致。
    if feat is not None and len(feat) >= 3 and 'close' in feat.columns:
        base = feat
    else:
        base = df
    sig = {}
    sig.update(compute_derived(base))
    sig.pop('amplitude', None)
    sig.update(compute_signals(base))
    if base is not df:
        sig = {k: v.reindex(df.index).ffill() for k, v in sig.items()}
    for k, v in sig.items():
        df[k] = v

    # ---- 前复权价（供五项使用；价格列本身仍保留真实不复权价）----
    adj = {}
    if os.path.exists(adj_p):
        try:
            a = pd.read_csv(adj_p)
            if 'trade_date' in a.columns and 'adj_factor' in a.columns:
                keys = _to_dt(a['trade_date'])
                for k, v in zip(keys.tolist(), a['adj_factor'].tolist()):
                    if k and pd.notna(v):
                        adj[k] = float(v)
        except Exception:
            adj = {}
    if adj:
        fct = pd.Series(df.index.map(adj), index=df.index).ffill().bfill()
        base_f = float(fct.iloc[-1]) if len(fct) else 0.0
        k_adj = (fct / base_f) if base_f else pd.Series(1.0, index=df.index)
        for src, dst in (('open', 'ax_open'), ('high', 'ax_high'),
                         ('low', 'ax_low'), ('close', 'ax_close')):
            df[dst] = df[src] * k_adj
    else:
        for src, dst in (('open', 'ax_open'), ('high', 'ax_high'),
                         ('low', 'ax_low'), ('close', 'ax_close')):
            df[dst] = df[src]

    # ---- 五项功能面（全历史算，再截尾）+ 振幅（用日线口径）----
    for k2, v in compute_five(df).items():
        df[k2] = v
    # ---- 回踩三策略的派生：依赖 org_mx，必须放在 compute_five 之后 ----
    #   回踩观察/严格版：近 10 日曾到大牛线（MX>=6）
    #   回踩转强：昨日缩量（昨日 MX<3）+ 今日转强（3<=MX<6）+ 收阳（C>O）
    _mx = df['org_mx']
    df['mx_prev'] = _mx.shift(1).round(2)
    df['mx_peak10'] = _mx.rolling(10, min_periods=1).max().round(2)
    df['close_gt_open'] = (df['close'] > df['open']).astype('int64')
    df['amplitude'] = ((df['high'] - df['low']) / df['pre_close'] * 100).round(2)

    for c in ALL_COLS:
        if c not in df.columns:
            df[c] = np.nan

    if calendar is not None:
        # 按全市场交易日历重采样：停牌期用上一交易日的值向前填充（与旧 snapshot
        # 「取最后一行」等价），date 列保留真实最后交易日，dt 列是截面日期。
        real_date = pd.Series(df.index, index=df.index)
        body = df[ALL_COLS].reindex(calendar).ffill()
        dts = real_date.reindex(calendar).ffill()
        body.insert(0, 'code', code)
        body.insert(1, 'name', name)
        body.insert(2, 'date', dts.to_numpy())
        body.insert(3, 'dt', body.index.to_numpy())
        body = body[dts.notna()]      # 上市前不出行
        return body[ID_COLS + ALL_COLS]

    df.insert(0, 'code', code)
    df.insert(1, 'name', name)
    df.insert(2, 'date', df.index)
    df.insert(3, 'dt', df.index)
    return df[ID_COLS + ALL_COLS].tail(days)


def dedupe_folders(folders):
    """同一 6 位代码可能有多个目录（改名/戴帽前后各一份，如 002512_ST达华 与 002512_达华智能），
    只保留日线最新的那一份，否则同一只股票会在截面里出现两行。"""
    by_code = {}
    for d in folders:
        code = os.path.basename(d).split('_')[0]
        by_code.setdefault(code, []).append(d)
    out = []
    for code, ds in by_code.items():
        if len(ds) == 1:
            out.append(ds[0])
            continue
        best, best_last = None, ''
        for d in ds:
            p = os.path.join(d, '日线', '%s_daily.csv' % code)
            try:
                last = str(pd.read_csv(p, usecols=['timestamps'])['timestamps'].iloc[-1])[:10]
            except Exception:
                continue
            if last > best_last:
                best, best_last = d, last
        out.append(best or ds[0])
        print('  [dedupe] %s: %s -> %s (last %s)'
              % (code, [os.path.basename(x) for x in ds], os.path.basename(best or ds[0]), best_last),
              file=sys.stderr)
    return sorted(out)


def build_calendar(stock_root, days):
    """全市场交易日历（最近 days 个交易日）。

    为什么不用「每只股票各自最近 days 个交易日」：长期停牌股的 732 根会拉到多年前，
    截面里就会出现 2017 年那种只有几只股票的伪日期；而按统一日历对齐、停牌期
    向前填充，才能做到「每个交易日都有全部股票一行」，与旧 snapshot 的
    「每只股票一行、date 标记最后交易日」语义一致。

    如果全市场最长的一只都没有 days 根（例如 MariaDB stock_daily 只同步了近 4 年，
    而参数要 10 年），退化为「用最长的那只」，只告警不中断，避免面板/快照整批停更。
    """
    probe = None
    longest = None
    scanned = 0
    for d in sorted(os.listdir(stock_root)):
        p = os.path.join(stock_root, d, '日线', d.split('_')[0] + '_daily.csv')
        if not os.path.exists(p):
            continue
        try:
            ts = pd.read_csv(p, usecols=['timestamps'])['timestamps']
        except Exception:
            continue
        scanned += 1
        if len(ts) >= days:
            probe = ts
            break
        if longest is None or len(ts) > len(longest):
            longest = ts
    if probe is None:
        probe = longest
    if probe is None:
        raise SystemExit('找不到任何日线 CSV 作为交易日历基准（已扫描 %d 个目录）' % scanned)
    cal = sorted(_to_dt(probe).dropna().unique().tolist())[-days:]
    if len(cal) < days:
        print('[warn] 全市场最长日线只有 %d 根（请求 %d 根），按可用长度构建面板；'
              '请核实 MariaDB stock_daily 的历史范围或调小 --years'
              % (len(cal), days), flush=True)
    return cal


def compact_month(out_dir, ym, part_size=800):
    """把该月所有 part 合并，按 (code, dt) 去重、保留最后写入的那行，再重写分区。

    重算某天时，旧行不会消失，新行追加在后面；必须压缩一次才不会一天两行。
    旧分区整月移到 `_stale_*`（保留不删），返回 {日期: 行数}；没有重复时返回 None。
    """
    d = os.path.join(out_dir, 'ym=%s' % ym)
    ps = sorted(glob.glob(os.path.join(d, 'part-*.parquet')))
    if len(ps) < 2:
        return None
    df = pd.concat([pd.read_parquet(p) for p in ps], ignore_index=True)
    n0 = len(df)
    df = df.drop_duplicates(subset=['code', 'dt'], keep='last')
    if len(df) == n0:
        return None
    stamp = time.strftime('%Y%m%d_%H%M%S')
    hist = os.path.join(out_dir, '_stale_%s' % stamp)
    k = 1
    while os.path.exists(hist):
        hist = os.path.join(out_dir, '_stale_%s_%d' % (stamp, k))
        k += 1
    os.makedirs(hist, exist_ok=True)
    os.rename(d, os.path.join(hist, 'ym=%s' % ym))
    os.makedirs(d, exist_ok=True)
    codes = sorted(df['code'].astype(str).unique())
    for i in range(0, len(codes), part_size):
        keep = set(codes[i:i + part_size])
        chunk = df[df['code'].astype(str).isin(keep)]
        chunk.to_parquet(os.path.join(d, 'part-%03d.parquet' % (i // part_size)),
                         compression='zstd', index=False)
    return {str(a): int(b) for a, b in df.groupby('dt').size().items()}


def main():
    ap = argparse.ArgumentParser(description='构建策略选股历史面板（按月分区 parquet）')
    ap.add_argument('--root', default=os.environ.get('FUPAN_DATA_ROOT', os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data'))))
    ap.add_argument('--out', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'panel'))
    ap.add_argument('--years', type=float, default=3.0)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--part-size', type=int, default=800, help='每个分区文件容纳多少只股票')
    ap.add_argument('--append', action='store_true',
                    help='补 panel 里缺的交易日；并重算最后一天（今天的源数据常在收盘后继续补全）')
    ap.add_argument('--date', default='',
                    help='强制重算指定日期（逗号分隔），无论它是否已存在')
    args = ap.parse_args()

    # EMA99 / 120 日新高等窗口，往前留 600 根预热，结果与全历史算一致
    WARMUP = 600
    days = int(round(args.years * DAYS_PER_YEAR))
    stock_root = os.path.join(args.root, 'stock_data')
    folders = sorted(os.path.join(stock_root, d) for d in os.listdir(stock_root)
                     if os.path.isdir(os.path.join(stock_root, d)))
    folders = dedupe_folders(folders)
    if args.limit:
        folders = folders[:args.limit]

    todo = None
    redo = []          # 需要覆盖重算的日期（今天 / --date 指定的）
    old_meta = None
    old_counts = {}
    if args.append or args.date:
        meta_p = os.path.join(args.out, '_meta.json')
        if not os.path.exists(meta_p):
            raise SystemExit('--append / --date 需要已有的 _meta.json，请先跑一次全量构建')
        with open(meta_p, encoding='utf-8') as f:
            old_meta = json.load(f)
        have = set(old_meta.get('all_dates') or old_meta.get('dates') or [])
        old_counts = dict(old_meta.get('counts') or {})
        # panel 只保留最近 N 年，所以「下界」以下的不算缺口——append 不负责扩大历史范围
        floor = old_meta.get('first_date') or (min(have) if have else '')
        # 日历取足够长（12 年），这样很久以前漏掉的一天也能被发现
        wide = build_calendar(stock_root, int(round(DAYS_PER_YEAR * 12)) + WARMUP)
        if args.date:
            want = {d.strip() for d in args.date.replace('，', ',').split(',') if d.strip()}
            redo = [d for d in wide if d in want]
            missing = sorted(want - set(redo))
            if missing:
                print('[warn] 日历里找不到这些日期，已忽略：%s' % ', '.join(missing), flush=True)
        elif have:
            # 默认重算最后一天：收盘后源数据往往还在补，不重算这天就永远是旧的
            redo = [max(have)]
        todo = [d for d in wide if d not in have and (not floor or d >= floor)]
        todo = sorted(set(todo) | set(redo))
        if not todo:
            print('panel 已是最新，没有缺口：%d 个交易日（%s ~ %s）'
                  % (len(have), min(have) if have else '-', max(have) if have else '-'))
            return
        first_i = wide.index(todo[0])
        calendar = wide[max(0, first_i - WARMUP):]   # 预热段不输出，只为算准窗口
        days = len(calendar)
        gap = [d for d in todo if d not in have]
        print('--%s：补 %d 天 %s，重算 %d 天 %s，窗口 %d 根'
              % ('date' if args.date else 'append', len(gap),
                 (gap[0] + '~' + gap[-1]) if gap else '-',
                 len(redo), ', '.join(redo) if len(redo) <= 5 else (redo[0] + '~' + redo[-1]),
                 days), flush=True)
    else:
        calendar = build_calendar(stock_root, days)
    todo_set = set(todo) if todo else None

    os.makedirs(args.out, exist_ok=True)
    log_path = os.path.join(args.out, '_build.log')
    log = open(log_path, 'w', encoding='utf-8')

    def say(msg):
        print(msg, flush=True)
        log.write(msg + '\n')
        log.flush()

    say('build panel: %d stocks x %d days -> %s%s'
        % (len(folders), days, args.out, '（增量：只写缺失日期）' if args.append else ''))
    t0 = time.time()
    done = 0
    fail = 0
    buf = []
    part_idx = {}
    meta_dates = {}

    if args.append or args.date:
        # 分区文件接着已有最大编号写，绝不能从 000 开始覆盖历史
        # （--date 模式同样适用：否则只写一天却覆盖整月）
        for ym_dir in glob.glob(os.path.join(args.out, 'ym=*')):
            ym = os.path.basename(ym_dir)[len('ym='):]
            mx = -1
            for fn in os.listdir(ym_dir):
                mm = re.match(r'part-(\d+)\.parquet$', fn)
                if mm:
                    mx = max(mx, int(mm.group(1)))
            if mx >= 0:
                part_idx[ym] = mx + 1

    def flush(buf):
        """把当前这批股票按月拆开，各自写成该月分区的下一个 part 文件。"""
        if not buf:
            return []
        one = pd.concat(buf, ignore_index=True)
        one['ym'] = pd.to_datetime(one['dt']).dt.strftime('%Y-%m')
        written = []
        for ym, part in one.groupby('ym'):
            idx = part_idx.get(ym, 0)
            part_idx[ym] = idx + 1
            d = os.path.join(args.out, 'ym=%s' % ym)
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, 'part-%03d.parquet' % idx)
            part.drop(columns=['ym']).to_parquet(p, compression='zstd', index=False)
            written.append(p)
        for dt, n in one.groupby('dt').size().items():
            # 每 800 只 flush 一次，同一日期会出现在多个 part 里，必须累加
            meta_dates[str(dt)] = meta_dates.get(str(dt), 0) + int(n)
        return written

    for n, folder in enumerate(folders, 1):
        try:
            one = read_one_stock(folder, days, calendar)
            if one is not None and todo_set is not None:
                # 预热段只是为了让 EMA 收敛，不进面板
                one = one[one['dt'].isin(todo_set)]
                if one is not None and one.empty:
                    one = None
        except Exception as e:
            fail += 1
            log.write('[fail] %s: %s\n' % (os.path.basename(folder), e))
            log.write(traceback.format_exc())
            one = None
        if one is not None and not one.empty:
            buf.append(one)
            done += 1
        if len(buf) >= args.part_size:
            flush(buf)
            buf = []
        if n % 200 == 0 or n == len(folders):
            el = time.time() - t0
            eta = el / n * (len(folders) - n)
            say('  %d/%d  ok=%d fail=%d  %.0fs  eta %.0fs' % (n, len(folders), done, fail, el, eta))

    flush(buf)

    # 重算过的日期在分区里会同时存在旧行和新行，压缩去重（保留最后写入的）
    if redo:
        for ym in sorted({d[:7] for d in redo}):
            fixed = compact_month(args.out, ym, args.part_size)
            if fixed:
                say('  压缩 %s：去重后 %d 天，行数以压缩结果为准' % (ym, len(fixed)))
                meta_dates.update(fixed)
            else:
                say('  压缩 %s：没有重复行，跳过' % ym)

    if args.append or args.date:
        # 旧日期的行数原样保留，新补的日期累加上去
        for k, v in old_counts.items():
            meta_dates.setdefault(k, v)

    dates = sorted(meta_dates)
    # 统一日历 + 停牌 ffill 之后，每个交易日都应有接近全市场的行数；
    # 门槛按实际股票数缩放（抽样构建时也能正确给出日期范围）。
    thresh = max(1, min(3000, int(len(folders) * 0.8)))
    full_dates = [d for d in dates if meta_dates[d] >= thresh]
    meta = {
        'built_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'years': old_meta.get('years') if args.append and old_meta else args.years,
        'stocks': old_meta.get('stocks') if args.append and old_meta else done,
        'failed': fail,
        'calendar_days': len(calendar),
        'first_date': full_dates[0] if full_dates else None,
        'last_date': full_dates[-1] if full_dates else None,
        'dates': full_dates,
        'all_dates': dates,
        'counts': meta_dates,
        'fields': ALL_COLS,
        'last_append': time.strftime('%Y-%m-%d %H:%M:%S') if args.append else '',
        'last_append_dates': todo if args.append else [],
    }
    meta_path = os.path.join(args.out, '_meta.json')
    # 原子写：pyapi 读 _meta.json 定位日期轴，半写会让 /api/snapshot 返回空截面
    with open(meta_path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    os.replace(meta_path + '.tmp', meta_path)

    say('done: %d stocks, %d dates (%s ~ %s), %d failed, %.0fs'
        % (done, len(dates), meta['first_date'], meta['last_date'], fail, time.time() - t0))
    log.close()


if __name__ == '__main__':
    main()

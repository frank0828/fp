"""Build a cross-section snapshot from D:\\tech\\data for the stock screener.

Usage:
  python jrsds_build_snapshot.py --root D:\\tech\\data --out <file.json> [--limit N]
"""
import argparse
import json
import os
import re
import sys
import time

import pandas as pd

DAILY_COLS = ['timestamps', 'open', 'high', 'low', 'close', 'pre_close', 'change',
              'pct_chg', 'volume', 'amount', 'is_limit_up', 'is_limit_down',
              'is_ex_dividend', 'vol_ratio_5', 'amt_ratio_20']

IND_COLS = ['trade_date', 'close', 'turnover_rate', 'turnover_rate_f', 'volume_ratio',
            'pe', 'pe_ttm', 'pb', 'ps', 'ps_ttm', 'dv_ratio', 'dv_ttm',
            'total_share', 'float_share', 'free_share', 'total_mv', 'circ_mv']

FEAT_COLS = ['DIF', 'DEA', 'MACD', 'DIF_W', 'DEA_W', 'MACD_W',
             'MA5', 'MA10', 'MA20', 'MA30', 'MA60', 'MA100', 'MA120', 'MA200',
             'K', 'D', 'J', 'BOLL_UB', 'BOLL_MB', 'BOLL_LB',
             'RSI6', 'RSI12', 'RSI14', 'RSI24', 'ATR14', 'ATR14_Pct', 'CCI14',
             'OBV', 'OBV_MA30', 'OBV_Slope10', 'ROC10', 'BB_Width',
             'MA30_Slope', 'ADX14', 'PLUS_DI14', 'MINUS_DI14']

# 信号类条件需要回看历史序列（金叉/新高/连涨等）
LOOKBACK = 65


def compute_signals(df):
    """从特征表尾部计算语义化信号。返回 {列名: 0/1 或整数}。"""
    out = {}
    n = len(df)
    if n < 3:
        return out

    def g(col, back=0):
        if col not in df.columns:
            return None
        try:
            v = df[col].iloc[n - 1 - back]
            return None if pd.isna(v) else float(v)
        except Exception:
            return None

    close0, close1 = g('close', 0), g('close', 1)

    # ---- MACD 金叉/死叉/零轴 ----
    dif0, dif1 = g('DIF', 0), g('DIF', 1)
    dea0, dea1 = g('DEA', 0), g('DEA', 1)
    if None not in (dif0, dif1, dea0, dea1):
        gold = dif0 > dea0 and dif1 <= dea1
        dead = dif0 < dea0 and dif1 >= dea1
        out['sig_macd_gold'] = int(gold)
        out['sig_macd_dead'] = int(dead)
        out['sig_macd_gold_above0'] = int(gold and dif0 > 0)     # 水上金叉
        out['sig_macd_gold_below0'] = int(gold and dif0 < 0)     # 水下金叉
        out['sig_macd_above0'] = int(dif0 > 0 and dea0 > 0)      # 多方区域
        out['sig_macd_below0'] = int(dif0 < 0 and dea0 < 0)
        mac0, mac1 = g('MACD', 0), g('MACD', 1)
        if None not in (mac0, mac1):
            out['sig_macd_bar_up'] = int(mac0 > mac1)            # 柱状线走强

    # ---- KDJ 金叉/死叉/超买超卖 ----
    k0, k1 = g('K', 0), g('K', 1)
    d0, d1 = g('D', 0), g('D', 1)
    if None not in (k0, k1, d0, d1):
        out['sig_kdj_gold'] = int(k0 > d0 and k1 <= d1)
        out['sig_kdj_dead'] = int(k0 < d0 and k1 >= d1)
    if k0 is not None:
        out['sig_kdj_oversold'] = int(k0 < 20)
        out['sig_kdj_overbought'] = int(k0 > 80)

    # ---- 均线排列 / 上穿均线 ----
    ma5, ma10, ma20, ma60 = g('MA5', 0), g('MA10', 0), g('MA20', 0), g('MA60', 0)
    if None not in (ma5, ma10, ma20):
        out['sig_ma_bull'] = int(ma5 > ma10 > ma20)
        out['sig_ma_bear'] = int(ma5 < ma10 < ma20)
    for name, col in (('ma5', 'MA5'), ('ma10', 'MA10'), ('ma20', 'MA20'), ('ma60', 'MA60')):
        m0, m1 = g(col, 0), g(col, 1)
        if None not in (close0, close1, m0, m1):
            out['sig_cross_' + name] = int(close0 > m0 and close1 <= m1)   # 上穿
            out['sig_break_' + name] = int(close0 < m0 and close1 >= m1)   # 下穿

    # ---- 区间新高/新低 ----
    closes = [g('close', i) for i in range(min(60, n))]
    closes = [c for c in closes if c is not None]
    if close0 is not None and len(closes) >= 20:
        out['sig_high20'] = int(close0 >= max(closes[:20]))
        out['sig_low20'] = int(close0 <= min(closes[:20]))
    if close0 is not None and len(closes) >= 60:
        out['sig_high60'] = int(close0 >= max(closes[:60]))
        out['sig_low60'] = int(close0 <= min(closes[:60]))

    # ---- 连涨/连跌天数 ----
    up = down = 0
    for i in range(len(closes) - 1):
        if closes[i] > closes[i + 1]:
            up += 1
        else:
            break
    for i in range(len(closes) - 1):
        if closes[i] < closes[i + 1]:
            down += 1
        else:
            break
    out['up_days'] = up
    out['down_days'] = down

    # ---- 量能 ----
    vol0 = g('volume', 0)
    vols = [g('volume', i) for i in range(1, 6)]
    vols = [v for v in vols if v]
    if vol0 and vols:
        avg5 = sum(vols) / len(vols)
        out['sig_vol_surge'] = int(vol0 > avg5 * 1.5)
        out['sig_vol_shrink'] = int(vol0 < avg5 * 0.6)

    # ---- RSI ----
    rsi6 = g('RSI6', 0)
    if rsi6 is not None:
        out['sig_rsi_oversold'] = int(rsi6 < 20)
        out['sig_rsi_overbought'] = int(rsi6 > 80)

    # ---- 布林突破 ----
    ub0, lb0 = g('BOLL_UB', 0), g('BOLL_LB', 0)
    ub1, lb1 = g('BOLL_UB', 1), g('BOLL_LB', 1)
    if None not in (close0, close1, ub0, lb0, ub1, lb1):
        out['sig_boll_up'] = int(close0 > ub0 and close1 <= ub1)
        out['sig_boll_down'] = int(close0 < lb0 and close1 >= lb1)

    # ---- 派生数值：区间涨幅 / 均线偏离 / 区间位置 ----
    # 注意：这里的循环变量不能叫 n —— g() 内部用 n 定位最后一行，
    # 同名覆盖会让后面的 g('MA20') 取到「倒数第 61 行」（dev_ma20 算成 5 天前的偏离）。
    for k in (5, 10, 20, 60):
        if len(closes) > k and closes[k]:
            out[f'chg{k}'] = round((closes[0] / closes[k] - 1) * 100, 2)
    ma20v, ma60v = g('MA20', 0), g('MA60', 0)
    if close0 and ma20v:
        out['dev_ma20'] = round((close0 / ma20v - 1) * 100, 2)
    if close0 and ma60v:
        out['dev_ma60'] = round((close0 / ma60v - 1) * 100, 2)
    ma10v = g('MA10', 0)
    if close0 and ma10v:
        out['dev_ma10'] = round((close0 / ma10v - 1) * 100, 2)
    if close0 is not None and len(closes) >= 20:
        hi20, lo20 = max(closes[:20]), min(closes[:20])
        if hi20 > lo20:
            out['pos20'] = round((close0 - lo20) / (hi20 - lo20) * 100, 2)
    if len(closes) >= 60:
        hi60, lo60 = max(closes[:60]), min(closes[:60])
        if hi60 > lo60 and close0 is not None:
            out['pos60'] = round((close0 - lo60) / (hi60 - lo60) * 100, 2)

    return out


# ---------- 功能面五项指标（同花顺原公式的本地实现，口径与 stock_score.py 一致） ----------
def _ema_series(values, n):
    """同花顺 EMA(X,N)：首值取 X[0]，其后按 2/(N+1) 递推。"""
    if not values:
        return []
    k = 2.0 / (n + 1.0)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(float(v) * k + out[-1] * (1.0 - k))
    return out


def _rolling(values, n, want_max):
    """滚动极值序列（含当日，窗口不足时取已有部分）。"""
    out = []
    for i in range(len(values)):
        seg = values[max(0, i - n + 1): i + 1]
        out.append(max(seg) if want_max else min(seg))
    return out


def _apply_adj(df, adj, cols):
    """按 adj={YYYYMMDD: factor} 对 df 的价格列做前复权，返回 {列名: [float]}。

    口径与 jrsds_daily.py 一致：每根 × 当日因子 ÷ 最新因子。
    因子缺失的那天沿用前值（见 strategy/notes.md 第七条）；完全匹配不上时返回 None（退回不复权）。
    """
    if not adj or 'timestamps' not in df.columns:
        return None
    try:
        keys = df['timestamps'].astype(str).str[:10].str.replace('-', '', regex=False)
        f = keys.map(adj)
        if f.isna().all():
            return None
        f = f.ffill().bfill()
        base = float(f.iloc[-1])
        if not base:
            return None
        k = (f / base).tolist()
        out = {}
        for col in cols:
            if col in df.columns:
                out[col] = [float(v) * k[i] for i, v in enumerate(df[col].tolist())]
        return out
    except Exception:
        return None


def compute_five(df, adj=None):
    """五项功能面指标的最新值。

    牛熊线     EMA((H+L+O+2C)/5, 39) >= EMA(..., 99)
    GS策略     (H+L+2O+6C)/10 >= (MA3+MA7+MA13+MA27)/4
    主力雷达   EMA((C-MA7)/MA7*480, 2)*5 > EMA((C-MA11)/MA11*480, 7)*5
    趋势雷达   EMA(EMA((C-LLV(L,10))/(HHV(H,25)-LLV(L,10))*4, 4), 3) < 3.2
    机构活跃度 max(上影+下影, 涨幅, 阳高+下影, 阳高+上影, 下影, 上影, 高开)*1.2 >= 3

    价格序列按 adj 做**前复权**再算，与 jrsds_daily.py、同花顺选股口径一致；
    传 None 或匹配不上时按不复权算。五项都只用 OHLC 与收盘均线，不读资金流/Level2。
    """
    out = {}
    if df is None or len(df) == 0:
        return out
    need = {'open', 'high', 'low', 'close'}
    if not need.issubset(set(df.columns)):
        return out

    d = df.dropna(subset=list(need))
    n = len(d)
    if n < 5:
        return out

    px = _apply_adj(d, adj, ['open', 'high', 'low', 'close'])
    if px:
        o, h, l, c = px['open'], px['high'], px['low'], px['close']
    else:
        o = [float(x) for x in d['open'].tolist()]
        h = [float(x) for x in d['high'].tolist()]
        l = [float(x) for x in d['low'].tolist()]
        c = [float(x) for x in d['close'].tolist()]

    # ---- 牛熊线 ----
    if n >= 99:
        jcx = [(h[i] + l[i] + o[i] + 2.0 * c[i]) / 5.0 for i in range(n)]
        mj39 = _ema_series(jcx, 39)[-1]
        mj99 = _ema_series(jcx, 99)[-1]
        if mj99:
            out['bb_bull'] = int(mj39 >= mj99)
            out['bb_gap'] = round((mj39 / mj99 - 1.0) * 100.0, 3)

    # ---- GS策略 ----
    if n >= 27:
        ma = {}
        ok = True
        for w in (3, 7, 13, 27):
            seg = c[n - w:]
            ma[w] = sum(seg) / float(w)
            ok = ok and ma[w] != 0
        if ok:
            bb0 = (ma[3] + ma[7] + ma[13] + ma[27]) / 4.0
            a0 = (h[-1] + l[-1] + 2.0 * o[-1] + 6.0 * c[-1]) / 10.0
            out['gs_zone'] = int(a0 >= bb0)
            if bb0:
                out['gs_gap'] = round((a0 / bb0 - 1.0) * 100.0, 3)

    # ---- 主力雷达 ----
    if n >= 11:
        dev7 = [(c[i] - sum(c[i - 6:i + 1]) / 7.0) / (sum(c[i - 6:i + 1]) / 7.0) * 480.0
                for i in range(6, n) if sum(c[i - 6:i + 1])]
        dev11 = [(c[i] - sum(c[i - 10:i + 1]) / 11.0) / (sum(c[i - 10:i + 1]) / 11.0) * 480.0
                 for i in range(10, n) if sum(c[i - 10:i + 1])]
        if len(dev7) >= 2 and len(dev11) >= 2:
            zl = _ema_series(dev7, 2)[-1] * 5.0
            sh = _ema_series(dev11, 7)[-1] * 5.0
            out['radar_bull'] = int(zl > sh)
            out['radar_gap'] = round(zl - sh, 3)

    # ---- 主力趋势雷达 ----
    if n >= 25:
        mn = _rolling(l, 10, False)
        mx = _rolling(h, 25, True)
        bdx = [(c[i] - mn[i]) / (mx[i] - mn[i] + 1e-4) * 4.0 for i in range(n)]
        pjx = _ema_series(_ema_series(bdx, 4), 3)[-1]
        out['trend_pos_ok'] = int(pjx < 3.2)
        out['trend_pos'] = round(pjx, 3)

    # ---- 机构活跃度（只用最后两根） ----
    if n >= 2 and c[-2] and o[-1]:
        upper = max(c[-1], o[-1])
        lower = min(c[-1], o[-1])
        sy = (h[-1] - upper) / upper * 100.0
        xy = (lower - l[-1]) / l[-1] * 100.0 if l[-1] else 0.0
        zf = (c[-1] - c[-2]) / c[-2] * 100.0
        gk = (o[-1] - c[-2]) / c[-2] * 100.0
        yt = (c[-1] - o[-1]) / o[-1] * 100.0
        mxv = max([sy + xy, zf, yt + xy, yt + sy, xy, sy, gk]) * 1.2
        out['org_mx'] = round(mxv, 3)
        out['org_active'] = int(mxv >= 3)

    # ---- 五指标共振数 ----
    keys = ('bb_bull', 'gs_zone', 'radar_bull', 'trend_pos_ok', 'org_active')
    got = [out[k] for k in keys if k in out]
    if got:
        out['five_score'] = int(sum(got))
    return out


def extract_series(df, n=LOOKBACK):
    """取最近 n 天 OHLCV（时间正序），不足 n 天在前面补 None。"""
    tail = df.tail(n)
    out = {}
    for src, dst in (('open', 'o'), ('high', 'h'), ('low', 'l'), ('close', 'c'), ('volume', 'v')):
        if src not in tail.columns:
            continue
        vals = []
        for v in tail[src].tolist():
            try:
                vals.append(None if pd.isna(v) else round(float(v), 3))
            except Exception:
                vals.append(None)
        if len(vals) < n:
            vals = [None] * (n - len(vals)) + vals
        out[dst] = vals
    return out


def last_row(df, cols):
    if df is None or df.empty:
        return {}
    out = {}
    row = df.iloc[-1]
    for c in cols:
        if c in df.columns:
            v = row[c]
            if pd.isna(v):
                continue
            if isinstance(v, bool):
                out[c] = bool(v)
            else:
                try:
                    out[c] = float(v)
                except (TypeError, ValueError):
                    out[c] = str(v)
    return out


def read_one(folder):
    """Return (date, values) for one stock folder."""
    code_name = os.path.basename(folder)
    m = re.match(r'(\d{6})_?(.*)$', code_name)
    if not m:
        return None, None, None
    code, name = m.group(1), m.group(2)

    day_dir = os.path.join(folder, '日线')
    if not os.path.isdir(day_dir):
        return None, None, None

    daily_path = os.path.join(day_dir, f'{code}_daily.csv')
    ind_path = os.path.join(day_dir, f'{code}_daily_indicators.csv')
    feat_path = os.path.join(day_dir, f'{code}_daily_features.parquet')

    date = None
    values = {}
    series = {}
    daily_df = None

    try:
        if os.path.exists(daily_path):
            d = pd.read_csv(daily_path, usecols=lambda c: c in DAILY_COLS)
            if not d.empty:
                if 'timestamps' in d.columns:
                    d = d.sort_values('timestamps').reset_index(drop=True)
                daily_df = d
                date = str(d.iloc[-1]['timestamps'])[:10]
                values.update(last_row(d, DAILY_COLS))
    except Exception as e:
        print(f'  [warn] daily {code}: {e}', file=sys.stderr)

    # 复权因子：只给 compute_five 做前复权用，values 里的价格仍是真实价
    adj = {}
    try:
        ap = os.path.join(day_dir, f'{code}_adj_factor.csv')
        if os.path.exists(ap):
            a = pd.read_csv(ap)
            if 'trade_date' in a.columns and 'adj_factor' in a.columns:
                for k, v in zip(a['trade_date'].tolist(), a['adj_factor'].tolist()):
                    if pd.notna(v):
                        adj[str(k).split('.')[0]] = float(v)
    except Exception as e:
        print(f'  [warn] adj {code}: {e}', file=sys.stderr)

    try:
        if os.path.exists(ind_path):
            i = pd.read_csv(ind_path, usecols=lambda c: c in IND_COLS)
            if not i.empty:
                if date is None and 'trade_date' in i.columns:
                    date = str(int(i.iloc[-1]['trade_date']))
                    date = f'{date[:4]}-{date[4:6]}-{date[6:8]}'
                values.update(last_row(i, IND_COLS))
    except Exception as e:
        print(f'  [warn] ind {code}: {e}', file=sys.stderr)

    # 个别股票的指标文件会滞后（例如 688071 的 indicators 停在 2026-10-16），
    # 它的 close 会盖掉日线的最新价，导致「现价」与「涨幅」自相矛盾。
    # 价格字段一律以日线为准，在指标之后重新覆盖一次。
    if daily_df is not None:
        values.update(last_row(daily_df, ['open', 'high', 'low', 'close', 'pre_close',
                                          'change', 'pct_chg', 'volume', 'amount']))

    try:
        if os.path.exists(feat_path):
            f = pd.read_parquet(feat_path)
            f = f.reset_index()
            idx_col = f.columns[0]
            if 'date' not in f.columns:
                f = f.rename(columns={idx_col: 'date'})
            tail = f.tail(LOOKBACK)
            values.update(last_row(tail, FEAT_COLS + ['date']))
            if date is None:
                date = str(tail.iloc[-1]['date'])[:10]
            # 需要日线量能列配合计算信号
            if 'volume' not in tail.columns and 'volume' in values:
                tail = tail.copy()
                tail['volume'] = values['volume']
            values.update(compute_signals(tail))
            series = extract_series(tail)
    except Exception as e:
        print(f'  [warn] feat {code}: {e}', file=sys.stderr)

    # derived
    try:
        hi, lo, pc = values.get('high'), values.get('low'), values.get('pre_close')
        if hi is not None and lo is not None and pc:
            values['amplitude'] = round((hi - lo) / pc * 100, 2)
    except Exception:
        pass

    # 功能面五项：用整段日线（牛熊线的 EMA99 需要 ≥99 根），价格按 adj 前复权
    try:
        if daily_df is not None:
            values.update(compute_five(daily_df, adj))
    except Exception as e:
        print(f'  [warn] five {code}: {e}', file=sys.stderr)

    # 回踩三策略的派生：昨日 MX / 近 10 日 MX 最高 / 收阳（C>O）
    # 口径与 compute_five 里的 org_mx 完全一致（同一组七个振幅取最大 ×1.2）
    try:
        if daily_df is not None and len(daily_df) >= 2:
            o_ = daily_df['open'].astype(float).values
            h_ = daily_df['high'].astype(float).values
            l_ = daily_df['low'].astype(float).values
            c_ = daily_df['close'].astype(float).values
            mxs = []
            for i in range(len(c_)):
                mc, mo = max(c_[i], o_[i]), min(c_[i], o_[i])
                sy = (h_[i] - mc) / mc * 100 if mc else 0.0
                xy = (mo - l_[i]) / l_[i] * 100 if l_[i] else 0.0
                ft = (c_[i] - c_[i - 1]) / c_[i - 1] * 100 if i and c_[i - 1] else 0.0
                gk = (o_[i] - c_[i - 1]) / c_[i - 1] * 100 if i and c_[i - 1] else 0.0
                yt = (c_[i] - o_[i]) / o_[i] * 100 if o_[i] else 0.0
                mxs.append(max(sy + xy, ft, yt + xy, yt + sy, xy, sy, gk) * 1.2)
            values['mx_prev'] = round(mxs[-2], 2)
            values['mx_peak10'] = round(max(mxs[-10:]), 2)
            values['close_gt_open'] = int(c_[-1] > o_[-1])
    except Exception as e:
        print(f'  [warn] mx-derived {code}: {e}', file=sys.stderr)

    values.pop('timestamps', None)
    values.pop('trade_date', None)
    values.pop('date', None)
    return code, name, (date, values, series)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--series', default='', help='同时输出时序数据（供公式引擎）的路径')
    args = ap.parse_args()

    stock_root = os.path.join(args.root, 'stock_data')
    folders = sorted(
        os.path.join(stock_root, d) for d in os.listdir(stock_root)
        if os.path.isdir(os.path.join(stock_root, d))
    )
    # 同一 6 位代码可能有多个目录（戴帽/摘帽前后各一份），只留日线最新的，
    # 否则同一只股票会在快照里出现两行（与 jrsds_build_panel.dedupe_folders 同逻辑）
    by_code = {}
    for f in folders:
        by_code.setdefault(os.path.basename(f).split('_')[0], []).append(f)
    picked = []
    for code, ds in by_code.items():
        if len(ds) == 1:
            picked.append(ds[0])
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
        if best:
            picked.append(best)
            print('  [dedupe] %s -> %s (last %s)' % (code, os.path.basename(best), best_last),
                  file=sys.stderr)
    folders = sorted(picked)
    if args.limit:
        folders = folders[:args.limit]

    rows = []
    series_rows = []
    dates = {}
    t0 = time.time()
    for n, folder in enumerate(folders, 1):
        code, name, res = read_one(folder)
        if code and res:
            date, values, series = res
            dates[date] = dates.get(date, 0) + 1
            rows.append({'code': code, 'name': name, 'date': date, 'v': values})
            series_rows.append(series)
        if n % 300 == 0:
            el = time.time() - t0
            print(f'  {n}/{len(folders)}  {el:.0f}s  eta {el/n*(len(folders)-n):.0f}s', file=sys.stderr)

    # pick the most common latest date as the snapshot date
    snap_date = max(dates.items(), key=lambda kv: kv[1])[0] if dates else None

    # ---- 快照新鲜度闸门 ----
    # snap_date 取「最多股票共有的最新日期」，若有股票已经更新到更晚的交易日，
    # 说明截面不齐：选股会把不同日期的数据混在一起，必须显式告警。
    valid_dates = {d: n for d, n in dates.items() if d}
    latest = max(valid_dates) if valid_dates else None
    if latest and snap_date and latest > snap_date:
        lag = sum(n for d, n in valid_dates.items() if d < latest)
        print(f'[WARN] snapshot {snap_date} < latest daily {latest}: '
              f'{lag}/{len(rows)} stocks already updated to a later date', file=sys.stderr)

    payload = {
        'date': snap_date,
        'dateHistogram': dict(sorted(dates.items(), key=lambda kv: -kv[1])[:10]),
        'count': len(rows),
        'rows': rows,
    }
    # 空快照不能覆盖上一份：否则选股页会"命中 0 只"且数据彻底丢失，等下次构建才有
    if not rows:
        print('[ERROR] 快照为空（stock_data 下没有可用日线），保留上一份 snapshot.js', file=sys.stderr)
        raise SystemExit(1)
    # ---- 数值瘦身 ----
    # pandas 算出来的浮点常带 15~16 位小数（如 12.34567890123456），前端只显示 2 位，
    # 这些尾数既占体积又拖慢浏览器解析。统一收敛到 4 位；NaN/Inf 一律转成 None，
    # 因为它们不是合法 JSON，浏览器的 JSON.parse 会直接抛错。
    def slim(v):
        if isinstance(v, float):
            if v != v or v in (float('inf'), float('-inf')):
                return None
            return round(v, 4)
        return v

    for r in rows:
        r['v'] = {k: slim(x) for k, x in r['v'].items()}

    as_js = args.out.lower().endswith('.js')
    # 同时输出两份（都是原子写：先写 .tmp 再 os.replace）
    #   snapshot.json —— 前端 fetch + JSON.parse。同样是 14MB，V8 编译
    #                    `window.SNAPSHOT={...}` 这种巨型对象字面量要 2.3s，
    #                    而 JSON.parse 只要 0.8s，且不会阻塞整页解析。
    #   snapshot.js   —— window.SNAPSHOT=...，服务端 loadSnapshot 与 lists.html 继续用。
    if as_js:
        json_out = os.path.splitext(args.out)[0] + '.json'
        json_tmp = json_out + '.tmp'
        with open(json_tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(json_tmp, json_out)
    temp = args.out + '.tmp'
    with open(temp, 'w', encoding='utf-8') as f:
        if as_js:
            f.write('window.SNAPSHOT=')
        json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))
        if as_js:
            f.write(';')
    os.replace(temp, args.out)

    print(f'stocks={len(rows)}  snapshot_date={snap_date}  latest_daily={latest}  elapsed={time.time()-t0:.0f}s')
    print('date histogram (top10):', payload['dateHistogram'])
    print('size:', os.path.getsize(args.out))
    if as_js:
        print('json:', os.path.splitext(args.out)[0] + '.json', os.path.getsize(os.path.splitext(args.out)[0] + '.json'))

    # ---- 另存一份时序数据，供服务端公式引擎使用 ----
    if args.series:
        N = LOOKBACK
        flat = {k: [] for k in ('o', 'h', 'l', 'c', 'v')}
        for s in series_rows:
            for k in flat:
                flat[k].extend(s.get(k, [None] * N))
        ser = {
            'n': N,
            'codes': [r['code'] for r in rows],
            'o': flat['o'], 'h': flat['h'], 'l': flat['l'],
            'c': flat['c'], 'v': flat['v'],
        }
        ser_temp = args.series + '.tmp'
        with open(ser_temp, 'w', encoding='utf-8') as f:
            json.dump(ser, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(ser_temp, args.series)
        print('series:', args.series, os.path.getsize(args.series))


if __name__ == '__main__':
    main()

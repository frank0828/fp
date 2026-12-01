# -*- coding: utf-8 -*-
"""复盘平台 · 策略服务（pyapi）入口。

只出 JSON，不渲染模板。
启动：在本文件上一级目录执行  python -m pyapi  [--port 5100]
"""
import argparse
import os
import sys

from flask import Flask, jsonify, request

from . import bootstrap, EXTERNAL_DATA_ROOT, db
from .services import rt, sectors, snapshot, techsel, northsel, starsky, pattern, alert, margin, interval, spirit, profile, bkhot, yinyangpu
from .services.scan import Busy

APP_VERSION = '1.0'
DATA_ROOT = os.path.join(EXTERNAL_DATA_ROOT, 'stock_data')

app = Flask(__name__)
app.config['JSON_AS_ASCII'] = False
try:
    app.json.ensure_ascii = False       # Flask >= 2.2
except Exception:
    pass


# ---------- 统一错误处理 ----------

def call(fn, *args, **kwargs):
    """把服务层异常映射成 HTTP 语义；不吞异常原因。"""
    try:
        return jsonify(fn(*args, **kwargs))
    except Busy as e:
        return jsonify({'ok': False, 'error': str(e)}), 409
    except FileNotFoundError as e:
        return jsonify({'ok': False, 'error': str(e)}), 404
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    except Exception as e:
        return jsonify({'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}), 500


def arg(name, default=None):
    v = request.args.get(name)
    return default if v is None else v


def body():
    return request.get_json(silent=True) or {}


# ---------- 健康检查 ----------

@app.get('/health')
def health():
    result = {
        'ok': True,
        'version': APP_VERSION,
        'python': sys.version.split()[0],
        'data_source': db.data_source(),
        'data_root': os.path.isdir(DATA_ROOT),
    }
    if db.mysql_enabled():
        try:
            result['mysql'] = db.health()
        except Exception as exc:
            result['ok'] = False
            result['mysql_error'] = '%s: %s' % (type(exc).__name__, exc)
    return jsonify(result)


# ---------- 策略选股 · 历史面板切片 ----------
# 一次构建三年面板（jrsds_xuangu/panel），这里按日期切截面；前端拿到的结构与
# 旧 snapshot.js 同构，可以直接替换全局 SNAPSHOT。

@app.get('/api/snapshot/meta')
def api_snapshot_meta():
    m = snapshot.meta()
    if not m.get('ok'):
        return jsonify(m), 503
    return jsonify({
        'ok': True,
        'days': m.get('days'),
        'first_date': m.get('first_date'),
        'last_date': m.get('last_date'),
        'stocks': m.get('stocks'),
        'fields': m.get('fields'),
        'built_at': m.get('built_at'),
        'dates': m.get('dates') or [],
    })


@app.get('/api/snapshot')
def api_snapshot():
    r = snapshot.day(arg('date'))
    if not r.get('ok'):
        return jsonify(r), 404
    resp = app.response_class(r['payload'], mimetype='application/json')
    # 单日截面约 8.5MB，gzip 后约 1.5MB；浏览器自动解压
    resp.headers['Content-Encoding'] = 'gzip'
    resp.headers['Cache-Control'] = 'no-store'
    resp.headers['X-Snapshot-Cached'] = '1' if r.get('cached') else '0'
    return resp


@app.get('/api/sector-snapshot')
def api_sector_snapshot():
    """某一天的板块指标全量截面（板块自身指数日线回算，与选股页同口径）。"""
    return jsonify({'ok': True, **sectors.day(arg('date'))})


# ---------- 板块热度（东财资金流按板块成分聚合） ----------

@app.get('/bkhot/meta')
def bkhot_meta():
    return call(bkhot.meta)


@app.get('/bkhot/rank')
def bkhot_rank():
    return call(bkhot.rank, arg('period', 'day'), arg('sort', 'main_net'),
                arg('limit', 100), arg('include_broad', '0'), arg('include_meta', '0'))


@app.get('/bkhot/detail')
def bkhot_detail():
    return call(bkhot.detail, arg('block', ''), arg('period', 'day'),
                arg('sort', 'main_net'), arg('limit', 300))


# ---------- 技术选股：A4 条件库 + A5 一键选股 + 阶段排名 ----------

@app.get('/techsel/meta')
def techsel_meta():
    return jsonify(techsel.meta())


@app.post('/techsel/start')
def techsel_start():
    return call(techsel.start, body())


@app.get('/techsel/progress')
def techsel_progress():
    return jsonify(techsel.progress(techsel.STATE))


@app.get('/techsel/results')
def techsel_results():
    return call(techsel.results)


# ---------- 北向选股：A6 陆股通 18 条的季度口径 ----------

@app.get('/northsel/meta')
def northsel_meta():
    return jsonify(northsel.meta())


@app.post('/northsel/start')
def northsel_start():
    return call(northsel.start, body())


@app.get('/northsel/progress')
def northsel_progress():
    return jsonify(northsel.progress(northsel.STATE))


@app.get('/northsel/results')
def northsel_results():
    return call(northsel.results)


# ---------- 星空图 A11（板块内二维散点/气泡） ----------

@app.get('/starsky/meta')
def starsky_meta():
    return call(starsky.meta)


@app.post('/starsky/start')
def starsky_start():
    return call(starsky.start, body())


@app.get('/starsky/progress')
def starsky_progress():
    return jsonify(starsky.progress(starsky.STATE))


@app.get('/starsky/results')
def starsky_results():
    return call(starsky.results)


# ---------- 阴阳谱核心（大盘阴阳谱近似移植：百日新高/新低家数 + 金银手指） ----------

@app.get('/yinyangpu/meta')
def yinyangpu_meta():
    return call(yinyangpu.meta)


@app.post('/yinyangpu/start')
def yinyangpu_start():
    return call(yinyangpu.start, body())


@app.get('/yinyangpu/progress')
def yinyangpu_progress():
    return jsonify(yinyangpu.progress(yinyangpu.STATE))


@app.get('/yinyangpu/results')
def yinyangpu_results():
    return call(yinyangpu.results)


# ---------- 形态选股 A12（框选K线模板 → 全市场相似度匹配） ----------

@app.get('/pattern/meta')
def pattern_meta():
    return call(pattern.meta)


@app.get('/pattern/template')
def pattern_template():
    return call(pattern.template, arg('code', ''), arg('window', 30))


@app.post('/pattern/start')
def pattern_start():
    return call(pattern.start, body())


@app.get('/pattern/progress')
def pattern_progress():
    return jsonify(pattern.progress(pattern.STATE))


@app.get('/pattern/results')
def pattern_results():
    return call(pattern.results)


# ---------- 预警中心（B2 雷达盯盘 + B5 龙虎榜 + B4 基本面·消息面） ----------

@app.get('/alert/meta')
def alert_meta():
    return call(alert.meta)


@app.get('/alert/configs')
def alert_configs():
    return call(alert.configs_list)


@app.post('/alert/configs')
def alert_config_create():
    return call(alert.config_create, body())


@app.put('/alert/config/<cid>')
def alert_config_update(cid):
    return call(alert.config_update, cid, body())


@app.delete('/alert/config/<cid>')
def alert_config_delete(cid):
    return call(alert.config_delete, cid)


@app.post('/alert/config/<cid>/toggle')
def alert_config_toggle(cid):
    return call(alert.config_toggle, cid, body().get('enabled', True))


@app.post('/alert/run')
def alert_run():
    return call(alert.run, body())


@app.get('/alert/progress')
def alert_progress():
    return jsonify(alert.run_progress())


@app.get('/alert/results')
def alert_results():
    return call(alert.results_list, arg('unread_only') == '1', arg('type'), arg('config_id'), arg('limit', 500))


@app.get('/alert/unread')
def alert_unread():
    return call(alert.unread_count)


@app.post('/alert/read')
def alert_read():
    return call(alert.mark_read, body().get('ids'))


@app.post('/alert/remove')
def alert_remove():
    return call(alert.remove_results, body().get('ids'))


@app.post('/alert/fetch')
def alert_fetch():
    return call(alert.fetch_data, body())


@app.get('/alert/fetch/progress')
def alert_fetch_progress():
    return jsonify(alert.fetch_progress())


# ---------- 区间统计扩展（B3：两融净买入 + 全市场区间排名） ----------

@app.get('/margin/interval')
def margin_interval():
    return call(margin.interval, arg('code'), arg('from'), arg('to'))


@app.get('/margin/meta')
def margin_meta():
    return call(margin.meta)


@app.post('/interval/start')
def interval_start():
    return call(interval.start, body())


@app.get('/interval/progress')
def interval_progress():
    return jsonify(interval.run_progress())


@app.get('/interval/rank')
def interval_rank():
    return call(interval.rank, arg('metric', 'amount'), arg('top', 50), arg('code'))


# ---------- 短线精灵（B1：盘中异动滚动流 · 历史回放） ----------

@app.get('/spirit/meta')
def spirit_meta():
    return call(spirit.meta)


@app.post('/spirit/start')
def spirit_start():
    return call(spirit.start, body())


@app.get('/spirit/progress')
def spirit_progress():
    return jsonify(spirit.run_progress())


@app.get('/spirit/results')
def spirit_results():
    return call(spirit.results)


# ---------- 四度空间（B6：Market Profile / TPO · 分钟近似推断） ----------

@app.get('/profile/dates')
def profile_dates():
    return call(profile.dates, arg('code'))


@app.get('/profile')
def profile_compute():
    try:
        return jsonify(profile.compute(arg('code'), arg('date')))
    except FileNotFoundError as e:
        return jsonify({'ok': False, 'error': str(e), 'latest': getattr(e, 'latest', None)}), 404
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400


# ---------- 实时日线合成 ----------

@app.get('/rt/daily')
def rt_daily():
    items = rt.listing()
    return jsonify({'ok': True, 'count': len(items), 'items': items})


@app.get('/rt/bars')
def rt_bars():
    return call(rt.bars, arg('code', ''), arg('limit', 250))


def main():
    parser = argparse.ArgumentParser(description='复盘平台 · 策略服务')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=5100)
    args = parser.parse_args()

    bootstrap()
    print('[pyapi] listening http://%s:%d' % (args.host, args.port))
    app.run(host=args.host, port=args.port, debug=False, threaded=True, use_reloader=False)


if __name__ == '__main__':
    main()

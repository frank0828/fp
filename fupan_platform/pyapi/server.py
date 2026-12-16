# -*- coding: utf-8 -*-
"""复盘平台 · 策略服务（pyapi）入口。

只出 JSON，不渲染模板。
启动：在本文件上一级目录执行  python -m pyapi  [--port 5100]
"""
import argparse
import os
import sys
import threading
import time

from flask import Flask, Response, jsonify, request

from . import bootstrap, EXTERNAL_DATA_ROOT, db
from .services import rt, sectors, snapshot, techsel, northsel, starsky, pattern, alert, margin, interval, spirit, profile, bkhot, yinyangpu, autosel, autosel_mail, freshness, stock_analysis, ai_llm
from .services.scan import Busy

APP_VERSION = '1.0'
DATA_ROOT = os.path.join(EXTERNAL_DATA_ROOT, 'stock_data')
# 前端页面由 fupan/server.js 提供（默认 1239）；本服务只出 JSON，根路径只给导航页
WEB_URL = os.environ.get('FUPAN_WEB', 'http://127.0.0.1:1239').rstrip('/')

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


# ---------- 根路径：本服务只出 JSON，这里给一个到前端的导航页 ----------
# 直接打开 http://127.0.0.1:5100 的人看到 404 会以为服务坏了，因此这里返回说明页：
# 探测 1239 是否在线，在线就自动跳转，离线就提示怎么启动。
INDEX_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>复盘平台 · 策略 API</title>
<style>
  body{margin:0;padding:40px 24px;background:#0f1420;color:#d6dee9;
       font:14px/1.7 "Microsoft YaHei",system-ui,sans-serif}
  main{max-width:760px;margin:0 auto}
  h1{font-size:20px;margin:0 0 6px;color:#e8f0fb}
  h2{font-size:14px;margin:28px 0 8px;color:#8fa6c2;font-weight:600}
  p{margin:8px 0}
  code{background:#1b2436;padding:2px 6px;border-radius:4px;color:#9ecbff}
  a{color:#5cb3ff}
  .box{margin:18px 0;padding:14px 16px;border-radius:8px;background:#161f30;border:1px solid #24334a}
  .ok{border-color:#2c5f45;background:#12271d;color:#7ee0a8}
  .bad{border-color:#6b3232;background:#2a1616;color:#ffb4b4}
  ul{margin:6px 0 0;padding-left:20px}
  li{margin:3px 0;color:#a9bacd}
  button{margin-top:10px;padding:8px 18px;border:0;border-radius:6px;background:#2f7cf6;
         color:#fff;font-size:14px;cursor:pointer}
</style></head>
<body><main>
<h1>复盘平台 · 策略 API</h1>
<p>这是 <code>127.0.0.1:5100</code>，只输出 JSON，<strong>没有页面</strong>；之前的 404 属正常。</p>
<p>界面请访问：<a href="__WEB__">__WEB__</a></p>
<div class="box" id="probe">正在检测前端服务 __WEB__ …</div>
<h2>健康检查</h2>
<ul><li><code>GET /health</code> 版本、数据源、MySQL 状态</li></ul>
<h2>选股 / 行情</h2>
<ul>
  <li><code>GET /api/snapshot/meta</code> · <code>GET /api/snapshot?date=</code> 历史截面</li>
  <li><code>GET /techsel/*</code> · <code>/northsel/*</code> · <code>/starsky/*</code> 选股任务</li>
  <li><code>GET /pattern/*</code> · <code>/yinyangpu/*</code> · <code>/bkhot/*</code></li>
  <li><code>GET /rt/daily</code> · <code>GET /rt/bars?code=</code> 实时日线</li>
  <li><code>GET /stock/analyze?code=&amp;date=</code> 单股综合分析 · <code>GET /stock/ai/providers</code> · <code>POST /stock/ai</code> AI 点评</li>
  <li><code>GET/POST /stock/ai/config</code> AI 供应商配置（回写 .env）· <code>POST /stock/ai/test</code> 连通性测试</li>
  <li><code>GET/POST /autosel/mail/config</code> 自动选股邮件通知配置（回写 .env）· <code>POST /autosel/mail/test</code> 测试发送 · <code>POST /autosel/mail/send</code> 立即发送最新结果</li>
</ul>
<h2>预警 / 统计</h2>
<ul>
  <li><code>/alert/*</code> 预警中心 · <code>/spirit/*</code> 短线精灵</li>
  <li><code>/profile?code=&amp;date=</code> 四度空间 · <code>/interval/*</code> 区间排名</li>
</ul>
</main>
<script>
  var probe = document.getElementById('probe');
  fetch('__WEB__/api/meta', { method: 'GET' }).then(function (r) {
    probe.className = 'box ok';
    probe.innerHTML = '前端在线：<a href="__WEB__">__WEB__</a>　1.5 秒后自动跳转…';
    setTimeout(function () { location.href = '__WEB__'; }, 1500);
  }).catch(function () {
    probe.className = 'box bad';
    probe.innerHTML = '前端未启动。请在 fupan_platform 目录双击 <code>启动复盘平台.bat</code>，'
      + '或单独执行 <code>node fupan/server.js 1239</code>。<br>'
      + '<button onclick="location.reload()">重新检测</button>';
  });
</script>
</body></html>
"""


@app.get('/')
def index():
    """根路径导航页：告诉访问者界面在 1239，而不是返回 404。"""
    html = INDEX_HTML.replace('__WEB__', WEB_URL)
    return Response(html, mimetype='text/html')


@app.get('/favicon.ico')
def favicon():
    """浏览器默认会请求图标，直接 204 避免日志里刷 404。"""
    return Response(status=204)


@app.errorhandler(404)
def not_found(err):
    """接口路径写错时返回 JSON（默认 HTML 404 对调用方不友好）。"""
    return jsonify({'ok': False, 'error': '没有该接口：%s' % request.path, 'index': '/'}), 404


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


@app.post('/shutdown')
def shutdown():
    """让策略服务自己退出（供门户的「服务控制」页面 / POST /api/pyapi 调用）。

    只接受本机调用，避免局域网内其他人把服务停掉。门户那边是「先请求优雅退出，
    不行再按端口强杀」，所以这里直接 os._exit（不依赖 werkzeug 的 shutdown 钩子）。
    """
    if request.remote_addr not in ('127.0.0.1', '::1'):
        return jsonify({'ok': False, 'error': 'only localhost'}), 403

    def _bye():
        time.sleep(0.2)   # 先让本次响应写回给调用方
        os._exit(0)

    threading.Thread(target=_bye, daemon=True).start()
    return jsonify({'ok': True, 'bye': True})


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


# ---------- 每日自动选股：读 autosel_results（选股在每日更新最后一环跑） ----------

@app.get('/autosel/meta')
def autosel_meta():
    return call(autosel.meta)


@app.get('/autosel/latest')
def autosel_latest():
    return call(autosel.latest)


@app.get('/autosel/history')
def autosel_history():
    return call(autosel.history, arg('limit', 40))


@app.get('/autosel/day')
def autosel_day():
    return call(autosel.day, arg('date'))


@app.get('/autosel/ledger')
def autosel_ledger():
    return call(autosel.ledger)


@app.get('/autosel/mail/config')
def autosel_mail_config():
    """每日更新页「邮件通知」配置：读取（密码只给脱敏值）。"""
    return call(autosel_mail.config)


@app.post('/autosel/mail/config')
def autosel_mail_config_save():
    """保存 SMTP 配置（回写 .env，下一次每日更新生效）。"""
    return call(autosel_mail.save_config, body())


@app.post('/autosel/mail/test')
def autosel_mail_test():
    """用表单当前值（或已保存配置）发送一封测试邮件。"""
    return call(autosel_mail.send_test, body())


@app.post('/autosel/mail/send')
def autosel_mail_send():
    """手动发送最新一份自动选股结果（忽略自动开关）。"""
    return call(autosel_mail.send_latest)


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


@app.post('/starsky/refresh')
def starsky_refresh():
    """按上次板块重算一次：前端发现结果落后时自动追平。"""
    return call(starsky.refresh)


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


@app.post('/pattern/refresh')
def pattern_refresh():
    """按上次模板重算一次：前端发现结果落后时自动追平。"""
    return call(pattern.refresh)


# ---------- 数据新鲜度：各节点数据日期巡检（谁落后于日线一眼可见） ----------

@app.get('/freshness')
def freshness_overview():
    return call(freshness.overview)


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


# ---------- 单股综合分析（聚合 + 规则引擎 + AI 点评） ----------

@app.get('/stock/analyze')
def stock_analyze():
    return call(stock_analysis.analyze, arg('code', ''), arg('date'))


@app.get('/stock/ai/providers')
def stock_ai_providers():
    return call(ai_llm.providers)


@app.post('/stock/ai')
def stock_ai():
    b = body()
    return call(stock_analysis.ai_analyze, b.get('code', ''),
                b.get('provider') or None, b.get('model') or None,
                b.get('mode') or 'summary', b.get('question'), b.get('date'))


@app.get('/stock/ai/config')
def stock_ai_config():
    """「AI 配置」页面：读取全部供应商配置（key 只给脱敏值）。"""
    return call(ai_llm.config)


@app.post('/stock/ai/config')
def stock_ai_config_save():
    """保存供应商配置 / 新增或删除自定义兼容供应商（回写 .env，立即生效）。"""
    return call(ai_llm.save_config, body())


@app.post('/stock/ai/test')
def stock_ai_test():
    """用表单当前值（或已保存配置）测试供应商连通性。"""
    return call(ai_llm.test_provider, body())


def _port_in_use(host, port):
    """端口已被监听时返回 True，用于给出可读提示而不是 werkzeug 堆栈。"""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def main():
    parser = argparse.ArgumentParser(description='复盘平台 · 策略服务')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=5100)
    args = parser.parse_args()

    if _port_in_use(args.host, args.port):
        print('[pyapi] 端口 %d 已被占用：策略服务可能已经在运行。' % args.port)
        print('        如需重启，先结束占用该端口的进程：')
        print('        netstat -ano | findstr :%d' % args.port)
        return 1

    bootstrap()
    print('[pyapi] listening http://%s:%d' % (args.host, args.port))
    app.run(host=args.host, port=args.port, debug=False, threaded=True, use_reloader=False)
    return 0


if __name__ == '__main__':
    sys.exit(main())

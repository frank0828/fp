// 复盘平台 · 每日更新（定时任务设置）
// 后端：GET/POST /api/job —— 配置落盘 fupan/_daily_job.json，到点执行 fupan_platform\每日更新数据.bat
(function () {
  'use strict';

  var S = { d: null, auto: null, autoErr: '', autoErrKind: '', busy: false, msg: '', poll: null, logAtBottom: true };
  var FR = { d: null, err: '' };
  var active = false;

  // 自动选股（每日更新的最后一环，结果落 autosel_results/latest.json）
  var AUTO_STATUS = {
    ok: ['正常输出', 'var(--ok)'],
    degraded: ['降级输出（只给观察池）', 'var(--accent)'],
    no_candidate: ['无合适标的（空输出合法）', 'var(--muted)'],
    aborted: ['校验未通过，中止', 'var(--up)'],
    skipped: ['非交易日跳过', 'var(--muted)'],
    error: ['执行失败', 'var(--up)']
  };

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function codeText(code) {
    if (code === null || code === undefined) return '—';
    if (code === 0) return '0 · 成功';
    if (code === 2) return '2 · 已有更新在跑（锁被占用）';
    if (code === 1) return '1 · 失败（见日志）';
    return String(code);
  }

  function shell() {
    var h = '<div class="page">';
    h += '<div class="row" style="margin-bottom:10px">';
    h += '<div class="card" style="flex:1;min-width:460px">';
    h += '<h3>每日更新定时任务 <em>执行 每日更新数据.bat</em></h3>';
    h += '<div class="kbar" style="margin-bottom:8px">';
    h += '<label style="display:inline-flex;align-items:center;gap:5px"><input type="checkbox" id="dj-en"> 启用定时</label>';
    h += '<label style="display:inline-flex;align-items:center;gap:5px">每天 <input type="time" id="dj-time" class="kinput" step="60" style="width:112px"> 执行</label>';
    h += '<span class="ksep"></span>';
    h += '<button class="btn" id="dj-save">保存</button>';
    h += '<button class="btn" id="dj-run">立即运行</button>';
    h += '<button class="btn" id="dj-refresh">刷新</button>';
    h += '<span class="dim" id="dj-msg" style="font-size:11px"></span>';
    h += '</div>';
    h += '<div class="kv" id="dj-kv"></div>';
    h += '<div class="dim" id="dj-note" style="margin-top:10px;font-size:11px;line-height:1.8"></div>';
    h += '</div>';
    h += '</div>';
    h += '<div class="row" style="margin-bottom:10px">';
    h += '<div class="card" style="flex:1;min-width:460px">';
    h += '<h3>自动选股 · 明日推荐票 <em>每日更新最后一环，选下一个交易日的票</em></h3>';
    h += '<div class="kv" id="dj-auto-kv"><div>状态<b>加载中…</b></div></div>';
    h += '<div id="dj-auto-body" style="margin-top:8px"></div>';
    h += '<div class="dim" id="dj-auto-note" style="margin-top:8px;font-size:11px;line-height:1.8"></div>';
    h += '</div>';
    h += '</div>';
    h += '<div class="row" style="margin-bottom:10px">';
    h += '<div class="card" style="flex:1;min-width:460px">';
    h += '<h3>各节点数据日期 <em id="dj-fresh-meta">—</em></h3>';
    h += '<div id="dj-fresh" style="font-size:11.5px">加载中…</div>';
    h += '<div class="dim" id="dj-fresh-note" style="margin-top:8px;font-size:11px;line-height:1.8"></div>';
    h += '</div>';
    h += '</div>';
    h += '<div class="card">';
    h += '<h3>运行日志 <em id="dj-logmeta">—</em></h3>';
    h += '<pre id="dj-log" style="margin:0;max-height:calc(100vh - 330px);overflow:auto;background:var(--input);' +
      'border:1px solid var(--line);padding:8px;font:11px/1.6 Consolas,\'Courier New\',monospace;color:var(--text);white-space:pre-wrap"></pre>';
    h += '</div>';
    h += '</div>';
    return h;
  }

  function render() {
    var d = S.d;
    var kv = document.getElementById('dj-kv');
    var note = document.getElementById('dj-note');
    var logEl = document.getElementById('dj-log');
    var logMeta = document.getElementById('dj-logmeta');
    var en = document.getElementById('dj-en');
    var tm = document.getElementById('dj-time');
    var msg = document.getElementById('dj-msg');
    if (!kv) return;

    if (msg) msg.innerHTML = S.msg ? '<span style="color:var(--accent)">' + esc(S.msg) + '</span>' : '';

    if (!d || !d.ok) {
      kv.innerHTML = '<div>状态<b>' + esc((d && d.error) || '接口不可用') + '</b></div>';
      return;
    }

    var st = d.state || {};
    var cfg = d.config || {};
    if (document.activeElement !== en) en.checked = !!cfg.enabled;
    if (document.activeElement !== tm && cfg.time) tm.value = cfg.time;

    var runTag = st.running
      ? '<span style="color:var(--accent)">运行中</span>' + (st.pid ? ' <span class="pill">PID ' + st.pid + '</span>' : '')
      : '<span style="color:var(--ok)">空闲</span>';
    var todayDone = st.lastRunDate && d.today && st.lastRunDate === d.today;

    kv.innerHTML =
      '<div>任务<b style="font-size:13px">' + runTag + '</b></div>' +
      '<div>启用<b style="font-size:13px">' + (cfg.enabled ? '每天 ' + esc(cfg.time) : '未启用') + '</b></div>' +
      '<div>下次运行<b style="font-size:13px">' + esc(d.nextRun || '—') + '</b></div>' +
      '<div>今日<b style="font-size:13px">' + (todayDone ? '已执行' : '未执行') + '</b></div>' +
      '<div>上次开始<b style="font-size:13px">' + esc(st.lastStart || '—') + '</b></div>' +
      '<div>上次结束<b style="font-size:13px">' + esc(st.lastEnd || '—') + '</b></div>' +
      '<div>退出码<b style="font-size:13px">' + esc(codeText(st.lastCode)) + '</b></div>';

    if (note) {
      var t = d.target || {};
      note.innerHTML =
        '执行目标：<b>' + esc(t.bat || '') + '</b>（' + (t.batExists ? '存在' : '缺失，将退回 daily_update.py') + '）<br>' +
        '工作目录：' + esc(t.cwd || '') + '　日志文件：' + esc(d.logFile || '') + '<br>' +
        '说明：到点后由门户进程启动 bat，等同双击它；门户需保持运行。休眠/关机导致错过时间点，' +
        '开机后 3 小时内会自动补跑一次，更久则等下一个周期。' +
        (cfg.enabled ? '' : '<br><span style="color:var(--accent)">当前未启用，不会自动运行。</span>');
    }

    var lines = (d.log || []).join('\n');
    if (logEl) {
      var wasBottom = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 24;
      if (logEl.textContent !== lines) logEl.textContent = lines || '（暂无日志）';
      if (wasBottom || S.logAtBottom) logEl.scrollTop = logEl.scrollHeight;
      S.logAtBottom = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 24;
    }
    if (logMeta) {
      logMeta.textContent = (d.log || []).length + ' 行' +
        (st.running ? ' · 实时刷新中' : '') + ' · 服务器时间 ' + (d.now || '');
    }
  }

  function pct(v) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return (v > 0 ? '+' : '') + (v * 100).toFixed(2) + '%';
  }

  function renderAuto() {
    var kv = document.getElementById('dj-auto-kv');
    var body = document.getElementById('dj-auto-body');
    var note = document.getElementById('dj-auto-note');
    if (!kv || !body) return;

    if (S.autoErr) {
      var stale = S.autoErrKind === 'stale';
      kv.innerHTML = '<div>接口<b style="color:var(--up)">不可用</b></div>';
      body.innerHTML = '<div style="font-size:11.5px;line-height:1.9">' + (stale
        ? '<span style="color:var(--accent)">HTTP 404：pyapi 还是更新代码之前启动的那个进程</span>' +
          '（新接口只在进程启动时注册，热更新无效）。<br>修：左侧「运维 → 服务控制」点 <b>重启</b>，再点本页「刷新」。'
        : '<span style="color:var(--accent)">连不上 pyapi（未启动或端口不通）</span>。<br>' +
          '修：左侧「运维 → 服务控制」点 <b>启动</b>，再点本页「刷新」。') +
        '<br><span class="dim">原始错误：' + esc(S.autoErr) + '</span></div>';
      if (note) note.innerHTML = '选股结果文件：<b>fupan_platform\\autosel_results\\latest.html</b>，可直接双击查看。';
      return;
    }
    var a = S.auto;
    if (!a || !a.ok) {
      kv.innerHTML = '<div>状态<b>暂无选股结果</b></div>';
      body.innerHTML = '';
      if (note) note.innerHTML = '先跑一次「每日更新」或手动执行 <b>python -m autosel</b> 生成结果。';
      return;
    }

    var st = a.state || {};
    var status = a.status || 'no_candidate';
    var sMeta = AUTO_STATUS[status] || [status, 'var(--text)'];
    var picks = a.picks || [];
    var watch = a.watch || [];
    var conf = st.confidence === 'high' ? '高' : (st.confidence === 'low' ? '低' : '中');
    var bf = a.backfill || {};

    kv.innerHTML =
      '<div>交易日<b style="font-size:13px">' + esc(a.trade_date || '—') + '</b></div>' +
      '<div>输出状态<b style="font-size:13px;color:' + sMeta[1] + '">' + esc(sMeta[0]) + '</b></div>' +
      '<div>情绪温度<b style="font-size:13px">' + esc(st.score != null ? st.score : '—') + ' 分</b></div>' +
      '<div>市场阶段<b style="font-size:13px">' + esc(st.state_cn || '—') + '</b></div>' +
      '<div>置信度<b style="font-size:13px">' + esc(conf) + '</b></div>' +
      '<div>推荐 / 观察<b style="font-size:13px">' + picks.length + ' / ' + watch.length + ' 只</b></div>' +
      '<div>回填进度<b style="font-size:13px">' + esc(bf.filled || 0) + ' 已回填' +
        (bf.pending ? ' · ' + bf.pending + ' 待回填' : '') + '</b></div>';

    if (picks.length) {
      var h = '<table style="width:100%;font-size:11.5px"><thead><tr>' +
        '<th>级别</th><th>代码</th><th>名称</th><th>总分</th><th>收盘</th><th>涨跌</th>' +
        '<th>主板块</th><th>命中</th></tr></thead><tbody>';
      picks.slice(0, 10).forEach(function (p) {
        h += '<tr><td>' + esc(p.grade) + '</td><td>' + esc(p.code) + '</td><td>' + esc(p.name) + '</td>' +
          '<td>' + esc(p.score) + '</td><td>' + esc(p.close) + '</td>' +
          '<td>' + pct(p.pct_chg) + '</td><td>' + esc(p.sector || '—') + '</td>' +
          '<td>' + esc(p.hit_count || 0) + ' 条</td></tr>';
      });
      h += '</tbody></table>';
      if (picks.length > 10) h += '<div class="dim" style="font-size:11px;margin-top:4px">另有 ' + (picks.length - 10) + ' 只，见完整报告</div>';
      body.innerHTML = h;
    } else {
      body.innerHTML = '<div style="font-size:12px;line-height:1.8">' +
        '<span style="color:var(--accent)">今日不输出可交易名单</span>' +
        (a.reason ? '<br><span class="dim" style="font-size:11px">原因：' + esc(a.reason) + '</span>' : '') +
        (watch.length ? '<br><span class="dim" style="font-size:11px">观察池 ' + watch.length + ' 只（待情绪转强后升为可买）</span>' : '') +
        '</div>';
    }

    if (note) {
      note.innerHTML = '下一步：明日开盘后自动回填溢价与胜率，按公式独立记账。<br>' +
        '<a href="#/autosel" style="color:var(--accent)">查看完整选股报告 →</a>' +
        '　结果文件：<b>autosel_results\\latest.html</b>';
    }
  }

  function loadAuto() {
    return fetch('/py/autosel/latest').then(function (r) {
      // 404 = pyapi 活着但没有这条路由，说明进程还是更新代码之前启的那个
      if (r.status === 404) { var e = new Error('HTTP 404'); e.kind = 'stale'; throw e; }
      if (!r.ok) { var e2 = new Error('HTTP ' + r.status); e2.kind = 'down'; throw e2; }
      return r.json();
    }).then(function (d) {
      if (d && d.ok === false) {
        var e3 = new Error(d.error || '接口返回失败'); e3.kind = 'down'; throw e3;
      }
      S.auto = d; S.autoErr = ''; S.autoErrKind = '';
      renderAuto();
    }, function (e) {
      S.auto = null;
      S.autoErrKind = e.kind || 'down';
      S.autoErr = e.message || String(e);
      renderAuto();
    });
  }

  // ---------- 各节点数据日期：谁落后于日线一眼可见 ----------
  function freshTag(r) {
    if (r.stale) return '<span style="color:var(--up)">落后</span>';
    if (!r.date) return '<span class="dim">无数据</span>';
    return '<span style="color:var(--ok)">最新</span>';
  }

  function renderFresh() {
    var box = document.getElementById('dj-fresh');
    var meta = document.getElementById('dj-fresh-meta');
    var note = document.getElementById('dj-fresh-note');
    if (!box) return;
    if (FR.err) {
      box.innerHTML = '<div style="color:var(--up);line-height:1.9">' + esc(FR.err) + '</div>';
      if (note) note.innerHTML = '修：左侧「运维 → 服务控制」重启 pyapi，再点本页「刷新」。';
      return;
    }
    var d = FR.d;
    if (!d) { box.innerHTML = '<span class="dim">加载中…</span>'; return; }
    if (meta) {
      meta.textContent = '日线基准 ' + (d.latest || '—') + ' · 巡检于 ' + (d.checked_at || '') +
        (d.stale_count ? ' · ' + d.stale_count + ' 个节点落后' : ' · 全部最新');
    }
    var h = '<table style="width:100%;font-size:11.5px"><thead><tr>' +
      '<th style="text-align:left">节点</th><th>数据日期</th><th>数量</th><th>状态</th>' +
      '<th style="text-align:left">说明</th></tr></thead><tbody>';
    (d.rows || []).forEach(function (r) {
      h += '<tr><td style="text-align:left">' + esc(r.name) + '</td>' +
        '<td style="white-space:nowrap">' + esc(r.date || '—') + '</td>' +
        '<td class="dim">' + (r.count == null ? '—' : esc(r.count)) + '</td>' +
        '<td>' + freshTag(r) + '</td>' +
        '<td class="dim" style="text-align:left">' + esc(r.note || '') + '</td></tr>';
    });
    h += '</tbody></table>';
    box.innerHTML = h;
    if (note) note.innerHTML = esc(d.note || '');
  }

  function loadFreshness() {
    return fetch('/py/freshness').then(function (r) {
      // 404 = pyapi 活着但没这条路由，说明进程还是更新代码之前启的那个
      if (r.status === 404) { throw new Error('HTTP 404：pyapi 还是更新代码之前启动的那个进程'); }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (d) {
      if (!d || d.ok === false) throw new Error((d && d.error) || '接口返回失败');
      FR.d = d; FR.err = ''; renderFresh();
    }, function (e) {
      FR.d = null; FR.err = e.message || String(e); renderFresh();
    });
  }

  function load() {
    return fetch('/api/job').then(function (r) { return r.json(); }).then(function (d) {
      S.d = d;
      render();
    }, function (e) {
      S.d = { ok: false, error: '请求失败：' + e.message };
      render();
    });
  }

  function post(body) {
    if (S.busy) return Promise.resolve(null);
    S.busy = true;
    S.msg = '';
    return fetch('/api/job', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(function (r) { return r.json(); }).then(function (d) {
      S.busy = false;
      if (d && d.ok) { S.d = d; S.msg = ''; } else if (d) { S.msg = d.error || '操作失败'; }
      render();
      return d;
    }, function (e) {
      S.busy = false;
      S.msg = '请求失败：' + e.message;
      render();
      return null;
    });
  }

  function bind() {
    var en = document.getElementById('dj-en');
    var tm = document.getElementById('dj-time');
    var save = document.getElementById('dj-save');
    var run = document.getElementById('dj-run');
    var refresh = document.getElementById('dj-refresh');

    if (save) save.onclick = function () {
      var t = tm.value || '';
      if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(t)) { S.msg = '请选择执行时间（HH:MM）'; render(); return; }
      post({ op: 'save', enabled: !!en.checked, time: t }).then(function (d) {
        if (d && d.ok) S.msg = '已保存：' + (en.checked ? '每天 ' + t + ' 自动执行' : '已停用定时');
        render();
      });
    };

    if (run) run.onclick = function () {
      if (!window.confirm('立即运行「每日更新数据.bat」？\n运行期间会占用数据同步锁，耗时可能十几分钟。')) return;
      post({ op: 'run' }).then(function (d) {
        if (d && d.ok) S.msg = '已启动，日志会实时刷新';
        render();
        if (d && d.ok) { S.logAtBottom = true; setTimeout(load, 1200); }
      });
    };

    if (refresh) refresh.onclick = function () { S.msg = ''; load(); loadAuto(); loadFreshness(); };

    if (en) en.onchange = function () {
      S.msg = en.checked ? '勾选后点「保存」生效' : '取消勾选后点「保存」停用';
      render();
    };
  }

  window.pageDailyjob = function () {
    active = true;
    S.logAtBottom = true;
    document.getElementById('main').innerHTML = shell();
    bind();
    load();
    loadAuto();
    loadFreshness();
    if (S.poll) clearInterval(S.poll);
    S.poll = setInterval(function () { if (active) load(); }, 5000);
  };

  window.disposeDailyjob = function () {
    active = false;
    if (S.poll) { clearInterval(S.poll); S.poll = null; }
  };
})();

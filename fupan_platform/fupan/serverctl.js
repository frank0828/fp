// 复盘平台 · 服务控制（策略服务 pyapi 的启停 + 自动拉起开关）
// 后端：GET/POST /api/pyapi —— 配置落盘 fupan/_pyapi.json，autostart=false 时门户不再自动拉起
(function () {
  'use strict';

  var S = { d: null, busy: false, msg: '', poll: null };
  var active = false;

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function shell() {
    var h = '<div class="page">';
    h += '<div class="row" style="margin-bottom:10px">';
    h += '<div class="card" style="flex:1;min-width:460px">';
    h += '<h3>策略服务 pyapi <em>127.0.0.1:5100</em></h3>';
    h += '<div class="kbar" style="margin-bottom:8px">';
    h += '<label style="display:inline-flex;align-items:center;gap:5px"><input type="checkbox" id="sc-auto"> 自动拉起</label>';
    h += '<span class="ksep"></span>';
    h += '<button class="btn" id="sc-save">保存</button>';
    h += '<button class="btn" id="sc-start">启动</button>';
    h += '<button class="btn" id="sc-stop">停止</button>';
    h += '<button class="btn" id="sc-restart">重启</button>';
    h += '<button class="btn" id="sc-refresh">刷新</button>';
    h += '<span class="dim" id="sc-msg" style="font-size:11px"></span>';
    h += '</div>';
    h += '<div class="kv" id="sc-kv"></div>';
    h += '<div class="dim" id="sc-note" style="margin-top:10px;font-size:11px;line-height:1.8"></div>';
    h += '</div>';
    h += '</div>';
    h += '</div>';
    return h;
  }

  function render() {
    var d = S.d;
    var kv = document.getElementById('sc-kv');
    var note = document.getElementById('sc-note');
    var en = document.getElementById('sc-auto');
    var msg = document.getElementById('sc-msg');
    if (!kv) return;

    if (msg) msg.innerHTML = S.msg ? '<span style="color:var(--accent)">' + esc(S.msg) + '</span>' : '';

    if (!d || !d.ok) {
      kv.innerHTML = '<div>状态<b>' + esc((d && d.error) || '接口不可用') + '</b></div>';
      if (note) note.innerHTML = '';
      return;
    }

    var st = d.state || {};
    var tgt = d.target || {};
    if (en && document.activeElement !== en) en.checked = !!d.autostart;

    var aliveTag = d.alive
      ? '<span style="color:var(--ok)">在线</span>' + (d.pid ? ' <span class="pill">PID ' + d.pid + '</span>' : '')
      : '<span style="color:var(--accent)">已停止</span>';

    kv.innerHTML =
      '<div>运行状态<b style="font-size:13px">' + aliveTag + '</b></div>' +
      '<div>自动拉起<b style="font-size:13px">' + (d.autostart ? '开' : '关') +
        (d.autostartEnv ? '' : '（环境变量强制关闭）') + '</b></div>' +
      '<div>服务地址<b style="font-size:13px">' + esc(d.base || '') + '</b></div>' +
      '<div>启动程序<b style="font-size:13px">' + esc(tgt.bin || '') +
        (tgt.useW ? '（pythonw，无窗口）' : '（python，无窗口）') + '</b></div>' +
      '<div>上次动作<b style="font-size:13px">' + esc(st.lastAction || '—') + '</b></div>' +
      '<div>上次启动<b style="font-size:13px">' + esc(st.lastStart || '—') + '</b></div>' +
      '<div>上次停止<b style="font-size:13px">' + esc(st.lastStop || '—') + '</b></div>' +
      '<div>上次退出<b style="font-size:13px">' + esc(st.lastExit || '—') + '</b></div>';

    if (note) {
      note.innerHTML =
        '「自动拉起」开启时：门户每 30 秒探活 5100，服务挂了就在后台静默重启（<b>无窗口</b>），' +
        '保证选股页、历史截面不缺数据。<br>' +
        '关闭后门户<b>绝不</b>自动启动它，只能靠上面的「启动」按钮手动拉起；' +
        '「停止」会同时关闭自动拉起，所以停掉后不会自己回来。<br>' +
        '配置文件：<b>fupan\\_pyapi.json</b>（autostart）　状态文件：fupan\\_pyapi.off（关闭自动拉起时生成，' +
        '启动复盘平台.bat 会据此跳过 pyapi）。' +
        (d.alive ? '' : '<br><span style="color:var(--accent)">当前策略服务未运行，选股/截面相关页面会提示「策略服务未启动」。</span>');
    }
  }

  function load() {
    return fetch('/api/pyapi').then(function (r) { return r.json(); }).then(function (d) {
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
    S.msg = '处理中…';
    render();
    return fetch('/api/pyapi', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(function (r) { return r.json(); }).then(function (d) {
      S.busy = false;
      if (d && d.ok) { S.d = d; S.msg = d.message || ''; }
      else if (d) { S.msg = d.error || d.message || '操作失败'; }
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
    var en = document.getElementById('sc-auto');
    var save = document.getElementById('sc-save');
    var start = document.getElementById('sc-start');
    var stop = document.getElementById('sc-stop');
    var restart = document.getElementById('sc-restart');
    var refresh = document.getElementById('sc-refresh');

    if (save) save.onclick = function () {
      post({ op: 'save', autostart: !!(en && en.checked) });
    };

    if (start) start.onclick = function () { post({ op: 'start' }); };

    if (stop) stop.onclick = function () {
      if (!window.confirm('停止策略服务并关闭「自动拉起」？\n停止后选股/历史截面相关页面会提示服务未启动，需要时再点「启动」。')) return;
      post({ op: 'stop' });
    };

    if (restart) restart.onclick = function () { post({ op: 'restart' }); };

    if (refresh) refresh.onclick = function () { S.msg = ''; load(); };

    if (en) en.onchange = function () {
      S.msg = '修改后点「保存」生效';
      render();
    };
  }

  window.pageServerctl = function () {
    active = true;
    S.msg = '';
    document.getElementById('main').innerHTML = shell();
    bind();
    load();
    if (S.poll) clearInterval(S.poll);
    S.poll = setInterval(function () { if (active && !S.busy) load(); }, 5000);
  };

  window.disposeServerctl = function () {
    active = false;
    if (S.poll) { clearInterval(S.poll); S.poll = null; }
  };
})();

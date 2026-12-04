// 复盘平台 · 每日更新（定时任务设置）
// 后端：GET/POST /api/job —— 配置落盘 fupan/_daily_job.json，到点执行 fupan_platform\每日更新数据.bat
(function () {
  'use strict';

  var S = { d: null, busy: false, msg: '', poll: null, logAtBottom: true };
  var active = false;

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

    if (refresh) refresh.onclick = function () { S.msg = ''; load(); };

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
    if (S.poll) clearInterval(S.poll);
    S.poll = setInterval(function () { if (active) load(); }, 5000);
  };

  window.disposeDailyjob = function () {
    active = false;
    if (S.poll) { clearInterval(S.poll); S.poll = null; }
  };
})();

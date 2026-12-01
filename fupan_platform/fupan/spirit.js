// 复盘平台 · 短线精灵（盘中异动滚动流）
// 后端 /py/spirit/*。本地无实时行情，用 data/1min 全市场
// 1分钟历史K线检测异动（急涨/急跌/放量/盘中新高/盘中新低），前端按分钟时钟回放。
// 页面与结果均明确标注「历史回放 · 非实时」。
(function () {
  'use strict';

  var S = {
    meta: null,
    date: '',
    umode: 'all',
    types: {},
    th: { surge_pct: 1.0, plunge_pct: -1.0, vol_mult: 5, vol_min_amt: 5000000 },
    results: null,
    clock: 0,            // 分钟索引 0..239（09:31~11:30, 13:01~15:00）
    playing: false,
    speed: 16,           // 每真实秒推进的模拟分钟数
    filter: '',          // 类型过滤
    timer: null,
    ptimer: null,
    err: null
  };
  var MINUTES = 240;
  var FEED_CAP = 400;

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function num(v, d) {
    if (v === null || v === undefined || v === '') return '—';
    var n = Number(v);
    return isNaN(n) ? esc(v) : n.toFixed(d === undefined ? 2 : d);
  }
  function py(path, opts) {
    return fetch('/py' + path, opts).then(function (r) {
      return r.text().then(function (t) {
        var d;
        try { d = JSON.parse(t); } catch (e) { d = { ok: false, error: '返回不是 JSON（HTTP ' + r.status + '）：' + t.slice(0, 120) }; }
        if (d && d.ok === undefined) d.ok = r.ok;
        if (!r.ok && !d.error) d.error = 'HTTP ' + r.status;
        return d;
      });
    }, function (e) { return { ok: false, error: '请求失败：' + e.message }; });
  }
  function post(path, obj) {
    return py(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(obj || {}) });
  }

  function idxOf(time) {
    var p = String(time).split(':'), m = Number(p[0]) * 60 + Number(p[1]);
    if (m <= 11 * 60 + 30) return Math.max(0, m - (9 * 60 + 31));
    return Math.min(MINUTES - 1, 120 + m - (13 * 60 + 1));
  }
  function labelOf(idx) {
    var m = idx < 120 ? 9 * 60 + 31 + idx : 13 * 60 + 1 + (idx - 120);
    var h = Math.floor(m / 60), mm = m % 60;
    return (h < 10 ? '0' : '') + h + ':' + (mm < 10 ? '0' : '') + mm;
  }
  function typeColor(id) {
    if (id === 'surge' || id === 'newhigh') return 'var(--up)';
    if (id === 'plunge' || id === 'newlow') return 'var(--down)';
    return 'var(--accent)';
  }

  // ---------- 骨架 ----------
  function shell() {
    var h = '<div class="page">';
    h += '<div class="card" style="margin-bottom:10px"><h3>短线精灵' +
      '<em>历史回放 · 非实时 · 1分钟异动检测</em>' +
      '<span class="pill" id="sp-count" style="margin-left:auto">异动 0</span></h3>';
    h += '<div class="kbar"><label>交易日 <select id="sp-date" class="kinput"></select></label>';
    h += '<label><input type="radio" name="sp-umode" value="all" checked> 全市场</label>';
    h += '<label><input type="radio" name="sp-umode" value="custom"> 自定义</label>';
    h += '<input id="sp-codes" class="kinput" style="width:220px;display:none" placeholder="代码，逗号/空格分隔">';
    h += '<button class="btn" id="sp-run">开始扫描</button>';
    h += '<span id="sp-err" class="down"></span></div>';
    h += '<div class="kbar" id="sp-types"></div>';
    h += '<div class="kbar"><span class="dim">阈值</span>' +
      '<label>急涨≥ <input id="sp-surge" class="kinput ksmall" type="number" step="0.1" min="0.1" max="10" value="1">%</label>' +
      '<label>急跌≤ <input id="sp-plunge" class="kinput ksmall" type="number" step="0.1" min="-10" max="-0.1" value="-1">%</label>' +
      '<label>放量≥ <input id="sp-mult" class="kinput ksmall" type="number" step="1" min="2" max="50" value="5">×前5分钟均量</label>' +
      '<label>额下限 <input id="sp-minamt" class="kinput ksmall" type="number" step="100" min="0" value="500">万</label></div>';
    h += '<div id="sp-prog" style="display:none"><div class="prog"><div class="pbar" id="sp-pbar" style="width:0%"></div></div><div class="dim" id="sp-pmsg"></div></div>';
    h += '</div>';

    h += '<div class="card"><h3>异动回放 <em id="sp-rmeta">未扫描</em></h3>';
    h += '<div class="kbar"><button class="btn" id="sp-play">播放</button>' +
      '<label>速度 <select id="sp-speed" class="kinput"><option value="1">1×</option><option value="4">4×</option><option value="16" selected>16×</option><option value="60">60×</option></select></label>' +
      '<b id="sp-clock" style="min-width:52px">09:30</b>' +
      '<input id="sp-timeline" type="range" min="0" max="239" value="0" style="flex:1" aria-label="回放时间轴">' +
      '<span class="dim" id="sp-shown">显示 0</span></div>';
    h += '<div class="kbar" id="sp-filters"></div>';
    h += '<div id="sp-feed"><div class="empty">选择交易日并点击「开始扫描」；首次扫描某日需构建分钟切片缓存（约1~2分钟），改阈值重扫秒级。</div></div>';
    h += '<div class="dim" id="sp-note" style="margin-top:6px;font-size:11px"></div>';
    h += '</div></div>';
    return h;
  }

  function renderTypes() {
    var el = document.getElementById('sp-types');
    if (!el || !S.meta) return;
    el.innerHTML = '<span class="dim">异动类型</span>' + S.meta.types.map(function (t) {
      return '<label title="' + esc(t.desc) + '"><input type="checkbox" data-sptype="' + t.id + '"' + (S.types[t.id] ? ' checked' : '') + '> ' + esc(t.name) + '</label>';
    }).join('');
    Array.prototype.forEach.call(el.querySelectorAll('[data-sptype]'), function (cb) {
      cb.onchange = function () { S.types[cb.dataset.sptype] = cb.checked; };
    });
  }

  function renderFilters() {
    var el = document.getElementById('sp-filters');
    if (!el || !S.meta) return;
    var chips = [['', '全部']].concat(S.meta.types.map(function (t) { return [t.id, t.name]; }));
    el.innerHTML = chips.map(function (c) {
      var n = c[0] && S.results ? (S.results.counts[c[0]] || 0) : (S.results ? S.results.event_count : 0);
      return '<button class="btn' + (S.filter === c[0] ? ' on' : '') + '" data-spfilter="' + c[0] + '">' + esc(c[1]) + ' ' + n + '</button>';
    }).join('');
    Array.prototype.forEach.call(el.querySelectorAll('[data-spfilter]'), function (b) {
      b.onclick = function () { S.filter = b.dataset.spfilter; renderFilters(); renderFeed(); };
    });
  }

  // ---------- 扫描 ----------
  function run() {
    S.err = null;
    document.getElementById('sp-err').textContent = '';
    var types = Object.keys(S.types).filter(function (k) { return S.types[k]; });
    if (!types.length) { document.getElementById('sp-err').textContent = '至少选择一种异动类型'; return; }
    var payload = {
      date: S.date, types: types,
      surge_pct: Number(document.getElementById('sp-surge').value),
      plunge_pct: Number(document.getElementById('sp-plunge').value),
      vol_mult: Number(document.getElementById('sp-mult').value),
      vol_min_amt: Number(document.getElementById('sp-minamt').value) * 1e4
    };
    if (S.umode === 'custom') {
      payload.codes = document.getElementById('sp-codes').value.split(/[\s,，;；]+/).filter(Boolean);
      if (!payload.codes.length) { document.getElementById('sp-err').textContent = '自定义模式需填写代码'; return; }
    }
    stopReplay();
    S.results = null;
    document.getElementById('sp-prog').style.display = '';
    document.getElementById('sp-pbar').style.width = '0%';
    document.getElementById('sp-pmsg').textContent = '启动扫描…';
    post('/spirit/start', payload).then(function (d) {
      if (d.ok) { poll(); return; }
      document.getElementById('sp-prog').style.display = 'none';
      document.getElementById('sp-err').textContent = d.error || '启动失败';
    });
  }

  function poll() {
    if (S.ptimer) clearTimeout(S.ptimer);
    py('/spirit/progress').then(function (p) {
      var bar = document.getElementById('sp-pbar'), msg = document.getElementById('sp-pmsg');
      if (!bar) return;
      if (p.error) {
        document.getElementById('sp-prog').style.display = 'none';
        document.getElementById('sp-err').textContent = p.error;
        return;
      }
      if (p.running) {
        bar.style.width = p.percent + '%';
        msg.textContent = '构建/读取分钟切片 ' + p.done + ' / ' + p.total + '（' + p.percent + '%）· ' + p.elapsed_seconds + 's';
        S.ptimer = setTimeout(poll, 1000);
        return;
      }
      document.getElementById('sp-prog').style.display = 'none';
      loadResults();
    });
  }

  function renderResultInfo() {
    var d = S.results;
    document.getElementById('sp-count').textContent = '异动 ' + d.event_count;
    document.getElementById('sp-rmeta').textContent = d.date + ' · ' + d.with_data + ' 只有数据 · ' + d.event_count + ' 条异动' + (d.cached ? ' · 缓存命中' : '') + (d.truncated ? ' · 截断保留最近2万条（自 ' + (d.window_start || '') + '）' : '');
    document.getElementById('sp-note').textContent = d.note + ' 阈值：急涨≥' + d.thresholds.surge_pct + '% 急跌≤' + d.thresholds.plunge_pct + '% 放量≥' + d.thresholds.vol_mult + '×且额≥' + (d.thresholds.vol_min_amt / 1e4) + '万。扫描 ' + d.scan_time + '，耗时 ' + d.elapsed_seconds + 's。';
    renderFilters();
  }

  function loadResults() {
    py('/spirit/results').then(function (d) {
      if (!d.ok) { document.getElementById('sp-err').textContent = d.error || '读取结果失败'; return; }
      S.results = d;
      S.filter = '';
      renderResultInfo();
      S.clock = 0;
      S.playing = true;
      syncPlayBtn();
      startReplay();
      renderFeed();
    });
  }

  // ---------- 回放 ----------
  function startReplay() {
    stopReplay();
    S.timer = setInterval(function () {
      if (!S.playing || !S.results) return;
      S.clock = Math.min(MINUTES - 1, S.clock + S.speed * 0.25);
      if (S.clock >= MINUTES - 1) { S.playing = false; syncPlayBtn(); }
      syncClock();
      renderFeed();
    }, 250);
  }
  function stopReplay() { if (S.timer) { clearInterval(S.timer); S.timer = null; } }
  function syncPlayBtn() {
    var b = document.getElementById('sp-play');
    if (b) { b.textContent = S.playing ? '暂停' : '播放'; b.classList.toggle('on', S.playing); }
  }
  function syncClock() {
    var c = document.getElementById('sp-clock'), t = document.getElementById('sp-timeline');
    if (c) c.textContent = labelOf(Math.floor(S.clock));
    if (t) t.value = Math.floor(S.clock);
  }

  function shownEvents() {
    if (!S.results) return [];
    var out = [];
    for (var i = 0; i < S.results.events.length; i++) {
      var e = S.results.events[i];
      if (idxOf(e.time) > Math.floor(S.clock)) break;   // events 按时间升序
      if (S.filter && e.type !== S.filter) continue;
      out.push(e);
    }
    return out;
  }

  function renderFeed() {
    var box = document.getElementById('sp-feed');
    if (!box) return;
    var shown = shownEvents();
    document.getElementById('sp-shown').textContent = '显示 ' + shown.length + (shown.length > FEED_CAP ? '（最近' + FEED_CAP + '）' : '');
    if (!shown.length) {
      var msg = '未扫描';
      if (S.results) {
        msg = '当前时钟前暂无该类型异动';
        if (S.results.truncated && S.results.window_start && Math.floor(S.clock) < idxOf(S.results.window_start)) {
          msg = '当前时钟早于截断保留窗口（自 ' + S.results.window_start + ' 起保留最近2万条），请将时间轴拖到该时间之后';
        }
      }
      box.innerHTML = '<div class="empty">' + msg + '</div>';
      return;
    }
    var rows = shown.slice(-FEED_CAP).reverse();
    var h = '<table><thead><tr><th>时间</th><th>代码</th><th>名称</th><th>类型</th><th>价格</th><th>1分钟涨跌%</th><th>明细</th></tr></thead><tbody>';
    rows.forEach(function (e, i) {
      var pc = e.pct1 > 0 ? 'up' : (e.pct1 < 0 ? 'down' : '');
      h += '<tr data-spcode="' + e.code + '" data-spname="' + esc(e.name) + '" style="cursor:pointer">' +
        '<td class="dim">' + esc(e.time) + '</td><td>' + e.code + '</td><td>' + esc(e.name) + '</td>' +
        '<td style="color:' + typeColor(e.type) + '">' + esc(e.type_name) + '</td>' +
        '<td>' + num(e.price) + '</td><td class="' + pc + '">' + (e.pct1 > 0 ? '+' : '') + num(e.pct1) + '</td>' +
        '<td class="dim">' + esc(e.detail) + (e.vol_ratio ? '（' + e.vol_ratio + '×）' : '') + '</td></tr>';
    });
    h += '</tbody></table>';
    box.innerHTML = h;
  }

  function feedNavigate(code) {
    var rows = Array.prototype.slice.call(document.querySelectorAll('#sp-feed [data-spcode]'));
    var codes = [], seen = {};
    rows.forEach(function (x) {
      if (!seen[x.dataset.spcode]) { seen[x.dataset.spcode] = 1; codes.push({ code: x.dataset.spcode, name: x.dataset.spname || '' }); }
    });
    var idx = codes.findIndex(function (x) { return x.code === code; });
    sessionStorage.setItem('chartNavCtx', JSON.stringify({ source: 'spirit', label: '短线精灵', codes: codes, index: idx >= 0 ? idx : 0 }));
    sessionStorage.setItem('chartCode', code);
    location.hash = '#/chart';
  }

  // ---------- 入口 ----------
  function bind() {
    document.getElementById('sp-run').onclick = run;
    document.getElementById('sp-date').onchange = function (e) { S.date = e.target.value; };
    Array.prototype.forEach.call(document.querySelectorAll('[name="sp-umode"]'), function (r) {
      r.onchange = function () {
        S.umode = r.value;
        document.getElementById('sp-codes').style.display = r.value === 'custom' ? '' : 'none';
      };
    });
    document.getElementById('sp-play').onclick = function () {
      if (!S.results) return;
      if (!S.playing && S.clock >= MINUTES - 1) S.clock = 0;
      S.playing = !S.playing;
      syncPlayBtn();
    };
    document.getElementById('sp-speed').onchange = function (e) { S.speed = Number(e.target.value); };
    document.getElementById('sp-timeline').oninput = function (e) {
      S.clock = Number(e.target.value);
      syncClock(); renderFeed();
    };
    document.getElementById('sp-feed').addEventListener('click', function (e) {
      var tr = e.target.closest('[data-spcode]');
      if (tr) feedNavigate(tr.dataset.spcode);
    });
  }

  window.pageSpirit = function () {
    var main = document.getElementById('main');
    main.onclick = null;
    main.innerHTML = shell();
    bind();
    py('/spirit/meta').then(function (d) {
      if (!d.ok) { document.getElementById('sp-err').textContent = d.error || '元数据加载失败'; return; }
      S.meta = d;
      var sel = document.getElementById('sp-date');
      sel.innerHTML = d.dates.map(function (x) { return '<option value="' + x + '">' + x + '</option>'; }).join('');
      S.date = d.dates.length ? d.dates[d.dates.length - 1] : '';
      sel.value = S.date;
      S.umode = 'all';   // 与骨架默认单选一致，避免重入页面后状态与 UI 脱节
      S.types = {};
      d.types.forEach(function (t) { S.types[t.id] = true; });
      S.th = d.defaults;
      document.getElementById('sp-surge').value = d.defaults.surge_pct;
      document.getElementById('sp-plunge').value = d.defaults.plunge_pct;
      document.getElementById('sp-mult').value = d.defaults.vol_mult;
      document.getElementById('sp-minamt').value = d.defaults.vol_min_amt / 1e4;
      renderTypes();
      renderFilters();
      document.getElementById('sp-note').textContent = d.note + ' 可选交易日 ' + d.dates.length + ' 天（' + (d.dates[0] || '') + ' ~ ' + (d.dates[d.dates.length - 1] || '') + '），全市场 ' + d.universe + ' 只。';
      if (S.results && S.results.date === S.date) {
        S.filter = '';
        renderResultInfo();
        S.playing = false;
        syncPlayBtn();
        syncClock();
        renderFeed();
      }
    });
  };

  window.disposeSpirit = function () {
    stopReplay();
    if (S.ptimer) { clearTimeout(S.ptimer); S.ptimer = null; }
  };
})();
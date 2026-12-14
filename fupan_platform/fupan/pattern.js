// 复盘平台 · 形态选股（框选K线模板 → 全市场相似度匹配）
// 后端 /py/pattern/*。模板来自K线看盘右键框选（sessionStorage.patternTemplate）或「源码+窗口」自动取最近N根。
(function () {
  'use strict';

  var S = {
    template: null, sourceCode: '', sourceName: '', from: '', to: '', window: 30,
    method: 'corr', top: 30, onlyShared: false, codes: '',
    meta: null, data: null, err: null, timer: null, tplFrom: '', fixMsg: ''
  };
  // 本次会话已经尝试追平的“数据日期”，避免重复触发重算
  var fixedAt = '';

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function num(v, d) {
    if (v === null || v === undefined || v === '') return '—';
    var n = Number(v); return isNaN(n) ? esc(v) : n.toFixed(d === undefined ? 2 : d);
  }
  function sgn(v) { var n = Number(v); if (isNaN(n) || n === 0) return ''; return n > 0 ? 'up' : 'down'; }
  function py(path, opts) {
    return fetch('/py' + path, opts).then(function (r) {
      return r.text().then(function (t) {
        var d; try { d = JSON.parse(t); } catch (e) { d = { ok: false, error: '返回不是 JSON（HTTP ' + r.status + '）：' + t.slice(0, 120) }; }
        if (d && d.ok === undefined) d.ok = r.ok;
        if (!r.ok && !d.error) d.error = 'HTTP ' + r.status;
        return d;
      });
    }, function (e) { return { ok: false, error: '请求失败：' + e.message }; });
  }
  function post(path, obj) {
    return py(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(obj || {}) });
  }

  // ---------- 骨架 ----------
  function shell() {
    var h = '<div class="page">';
    h += '<div class="card" style="margin-bottom:10px"><h3>形态选股 <em>框选K线走势 → 全市场相似度匹配</em></h3>';
    h += '<div id="pt-params"></div>';
    h += '<div style="margin-top:8px;display:flex;align-items:center;gap:8px">' +
      '<button class="btn on" id="pt-start">开始匹配</button>' +
      '<div class="prog" id="pt-prog" style="display:none"><div class="pbar"><i style="width:0"></i></div><span></span></div>' +
      '</div></div>';
    h += '<div id="pt-result"></div>';
    h += '</div>';
    return h;
  }

  function paramsHtml() {
    var h = '';
    // 模板预览
    if (S.template && S.template.length) {
      h += '<div class="card" style="background:var(--panel2);margin-bottom:8px"><h3>模板 <em>' +
        (S.sourceCode ? esc(S.sourceName) + ' ' + esc(S.sourceCode) + ' ' : '') +
        esc(S.from) + ' — ' + esc(S.to) + ' · ' + S.template.length + ' 根 · 来源' + esc(S.tplFrom || '手动') + '</em></h3>';
      h += '<div class="kchart" id="pt-tplchart" style="height:120px"><canvas id="pt-tplcv"></canvas></div></div>';
    } else {
      h += '<div class="dim" style="margin-bottom:8px">尚未取模板：在「K线看盘」右键框选一段K线后点「形态选股」，或在下方按源码取最近N根。</div>';
    }
    // 取模板控件
    h += '<div class="kbar">';
    h += '<label>模板源股 <input id="pt-src" class="kinput ksmall" style="width:90px" value="' + esc(S.sourceCode) + '" placeholder="000001"></label>';
    h += '<label>窗口 <input id="pt-win" class="kinput ksmall" type="number" min="3" max="250" value="' + esc(S.window) + '"> 根</label>';
    h += '<button class="btn" id="pt-fetch">取最近N根做模板</button>';
    h += '<span class="dim">框选模板会自动带入</span>';
    h += '</div>';
    // 匹配参数
    if (!S.meta) return h + '<div class="dim">口径加载中…</div>';
    h += '<div class="kbar">';
    h += '<label>相似度口径 <select id="pt-method" class="kinput" style="width:130px">' + S.meta.methods.map(function (m) {
      return '<option value="' + m.id + '"' + (S.method === m.id ? ' selected' : '') + '>' + esc(m.name) + '</option>';
    }).join('') + '</select></label>';
    h += '<label>前 <input id="pt-top" class="kinput ksmall" type="number" min="1" max="500" value="' + esc(S.top) + '"> 名</label>';
    h += '<label class="btn' + (S.onlyShared ? ' on' : '') + '" style="cursor:pointer"><input type="checkbox" id="pt-shared"' + (S.onlyShared ? ' checked' : '') + ' style="vertical-align:middle;margin-right:4px">仅共有板块</label>';
    h += '<label style="flex:1;display:flex;align-items:center;gap:5px">股票 <input class="kinput" id="pt-codes" style="flex:1;min-width:120px" value="' + esc(S.codes) + '" placeholder="留空=全市场；也可填 000001,600519"></label>';
    h += '</div>';
    var cur = S.meta.methods.filter(function (m) { return m.id === S.method; })[0];
    if (cur) h += '<div class="dim" style="margin-bottom:4px">' + esc(cur.desc) + '</div>';
    h += '<div class="dim">「仅共有板块」需模板源股有非全市场板块；剔除覆盖≥90%个股的catch-all板块（如「同花顺全A」）。</div>';
    return h;
  }

  function setProg(p, err) {
    var box = document.getElementById('pt-prog');
    var btn = document.getElementById('pt-start');
    if (btn) btn.disabled = !!(p && p.running);
    if (!box) return;
    if (!p) { box.style.display = 'none'; return; }
    box.style.display = 'flex';
    box.className = 'prog' + (err ? ' err' : '');
    box.querySelector('i').style.width = (p.percent || 0) + '%';
    box.querySelector('span').textContent =
      (p.running ? '匹配中 ' : '已完成 ') + (p.percent || 0) + '% ' +
      (p.done || 0) + '/' + (p.total || 0) + ' 已用 ' + (p.elapsed_seconds || 0) + 's';
    if (p.error) {
      box.className = 'prog err';
      box.querySelector('i').style.width = '100%';
      box.querySelector('span').textContent = p.error;
    }
  }

  // ---------- 模板预览 ----------
  function drawTemplate() {
    var cv = document.getElementById('pt-tplcv');
    var host = document.getElementById('pt-tplchart');
    if (!cv || !host || !S.template) return;
    var dpr = window.devicePixelRatio || 1;
    var W = host.clientWidth, H = 120;
    cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + 'px'; cv.style.height = H + 'px';
    var ctx = cv.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, H);
    var a = S.template, n = a.length;
    var lo = Math.min.apply(null, a), hi = Math.max.apply(null, a);
    if (lo === hi) { lo -= 1; hi += 1; }
    var padL = 46, padR = 12, padT = 10, padB = 20, pw = W - padL - padR, ph = H - padT - padB;
    var css = getComputedStyle(document.documentElement);
    var cLine = css.getPropertyValue('--line').trim() || '#2f2f2f';
    var cMuted = css.getPropertyValue('--muted').trim() || '#7a7a7a';
    var cLink = css.getPropertyValue('--link').trim() || '#7fb3e8';
    ctx.strokeStyle = cLine; ctx.lineWidth = 1; ctx.strokeRect(padL, padT, pw, ph);
    ctx.fillStyle = cMuted; ctx.font = '10px "Microsoft YaHei",sans-serif'; ctx.textAlign = 'right';
    ctx.fillText(num(hi), padL - 6, padT + 8); ctx.fillText(num(lo), padL - 6, padT + ph);
    ctx.beginPath();
    for (var i = 0; i < n; i++) {
      var x = padL + (n === 1 ? pw / 2 : i / (n - 1) * pw);
      var y = padT + ph - (a[i] - lo) / (hi - lo) * ph;
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = cLink; ctx.lineWidth = 1.6; ctx.stroke();
    ctx.fillStyle = cMuted; ctx.textAlign = 'left'; ctx.fillText(S.from || '', padL, H - 6);
    ctx.textAlign = 'right'; ctx.fillText(S.to || '', padL + pw, H - 6);
  }

  // ---------- 结果 ----------
  function resultLabel() {
    var d = S.data;
    if (!d) return '形态选股';
    return '形态选股·' + (d.method ? d.method.name : '') + (d.only_shared_blocks ? '·仅共有板块' : '');
  }

  function render() {
    var box = document.getElementById('pt-result');
    if (!box) return;
    var d = S.data, h = '';
    if (S.err) {
      h += '<div class="card"><div class="empty">' + esc(S.err) + '</div></div>';
    } else if (!d) {
      h += '<div class="card"><div class="empty">取模板后点「开始匹配」</div></div>';
    } else {
      var rows = d.results || [];
      var better = d.method && d.method.id === 'corr' ? '越大越像' : '越小越像';
      h += '<div class="card"><h3>' + esc(resultLabel()) + ' <em>数据日期 ' + esc(d.data_date || '—') +
        ' · 上次扫描 ' + esc(d.scan_date || '') + ' ' + esc(d.scan_time || '') +
        ' · 模板' + d.window + '根 · 命中 ' + d.matched_count + ' / ' + d.total_stocks + ' · 耗时 ' + (d.elapsed_seconds || 0) + 's</em></h3>';
      if (d.stale) {
        // 落盘快照不随日线更新自动刷新：告知落后并已自动重算一次
        h += '<div class="dim" style="margin:-2px 0 8px;color:#d9534f">⚠ 底层日线已到 <b>' +
          esc(d.latest_date || '-') + '</b>，上面是 <b>' + esc(d.data_date || '-') +
          '</b> 的旧快照' + (S.fixMsg ? '（' + esc(S.fixMsg) + '）' : '') + '</div>';
      }
      if (!rows.length) {
        h += '<div class="empty">没有匹配结果</div>';
      } else {
        h += '<table><thead><tr><th>#</th><th>代码</th><th>名称</th><th>现价</th><th>当日涨幅%</th><th>' +
          esc(d.method ? d.method.name : '相似度') + '（' + better + '）</th><th>共有板块</th></tr></thead><tbody>';
        rows.forEach(function (r, i) {
          var link = '<a class="klink" data-c="' + esc(r.code) + '">' + esc(r.code) + '</a>';
          h += '<tr><td class="dim">' + (i + 1) + '</td><td>' + link + '</td>' +
            '<td style="text-align:left"><a class="klink" data-c="' + esc(r.code) + '">' + esc(r.name) + '</a></td>' +
            '<td>' + num(r.close) + '</td>' +
            '<td class="' + sgn(r.pct) + '">' + num(r.pct) + '</td>' +
            '<td><b>' + num(r.score, 4) + '</b></td>' +
            '<td class="dim" style="text-align:left">' + (r.shared_count ? esc(r.shared_count) + '：' + esc((r.shared_blocks || []).join('、')) : '—') + '</td></tr>';
        });
        h += '</tbody></table>';
      }
      if (d.missing_codes && d.missing_codes.length) h += '<div class="dim" style="margin-top:6px">缺数据：' + esc(d.missing_codes.join(', ')) + '</div>';
      h += '</div>';
      h += caliberCard(d);
    }
    box.innerHTML = h;
    box.onclick = function (e) {
      var a = e.target.closest('.klink');
      if (!a) return;
      var code = a.dataset.c;
      var rows = (S.data && S.data.results) || [];
      var codes = rows.map(function (r) { return { code: r.code, name: r.name || '' }; });
      var idx = codes.findIndex(function (s) { return s.code === code; });
      sessionStorage.setItem('chartNavCtx', JSON.stringify({
        source: 'pattern', label: resultLabel(), codes: codes, index: idx >= 0 ? idx : 0
      }));
      sessionStorage.setItem('chartCode', code);
      location.hash = '#/chart';
    };
  }

  function caliberCard(d) {
    var h = '<div class="card" style="margin-top:10px"><h3>口径说明</h3>';
    if (d.method) h += '<div style="margin-bottom:4px"><b>' + esc(d.method.name) + '</b> <span class="dim">' + esc(d.method.desc) + '</span></div>';
    if (d.source_code) h += '<div class="dim" style="margin-bottom:4px">模板源股：' + esc(d.source_name || '') + ' ' + esc(d.source_code) + (d.only_shared_blocks ? '（仅共有板块）' : '') + '</div>';
    h += '<div class="dim" style="margin-top:6px">' + esc((S.meta && S.meta.note) || '') + '</div>';
    return h + '</div>';
  }

  // ---------- 取模板 / 匹配 ----------
  function readParams() {
    var s = document.getElementById('pt-src'); if (s) S.sourceCode = s.value.trim();
    var w = document.getElementById('pt-win'); if (w) S.window = w.value.trim();
    var m = document.getElementById('pt-method'); if (m) S.method = m.value;
    var t = document.getElementById('pt-top'); if (t) S.top = t.value.trim();
    var sh = document.getElementById('pt-shared'); if (sh) S.onlyShared = sh.checked;
    var c = document.getElementById('pt-codes'); if (c) S.codes = c.value.trim();
  }

  function fetchTemplate() {
    readParams();
    if (!S.sourceCode) { setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: '请填写模板源股代码' }, true); return; }
    py('/pattern/template?code=' + encodeURIComponent(S.sourceCode) + '&window=' + encodeURIComponent(S.window)).then(function (d) {
      if (!d.ok) { setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: d.error || '取模板失败' }, true); return; }
      S.template = d.closes; S.sourceCode = d.code; S.sourceName = d.name;
      S.from = d.from; S.to = d.to; S.window = d.window; S.tplFrom = '最近N根';
      refreshParams();
    });
  }

  function start() {
    readParams();
    if (!S.template || S.template.length < 3) { setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: '请先取模板（框选或按源码取最近N根）' }, true); return; }
    var codes = S.codes ? S.codes.split(/[,，\s]+/).filter(Boolean) : [];
    setProg({ percent: 0, done: 0, total: 0, elapsed_seconds: 0, running: true });
    post('/pattern/start', {
      template: S.template, method: S.method, top: S.top,
      source_code: S.sourceCode || null, only_shared_blocks: S.onlyShared, codes: codes
    }).then(function (d) {
      if (!d.ok) { setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: d.error || '启动失败' }, true); return; }
      poll();
    });
  }

  function poll() {
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      py('/pattern/progress').then(function (p) {
        if (!p.ok) { clearInterval(S.timer); S.timer = null; return; }
        setProg(p, false);
        if (!p.running) {
          clearInterval(S.timer); S.timer = null;
          if (p.error) return;
          fetchResults();
        }
      });
    }, 800);
  }

  function fetchResults() {
    py('/pattern/results').then(function (d) {
      if (!d.ok) { S.err = d.error || '读取结果失败'; render(); return; }
      S.err = null; S.data = d; render();
      if (d.stale) autoFix(d);
    });
  }

  // 结果落后于日线时，按上次模板在后台重算一次（同一个数据日期只自动跑一次）
  function autoFix(d) {
    var key = d.data_date || 'stale';
    if (fixedAt === key) return;
    fixedAt = key;
    S.fixMsg = '已自动按上次模板重算，完成后自动刷新';
    render();
    post('/pattern/refresh', {}).then(function (r) {
      if (!r.ok) { S.fixMsg = '自动重算未启动：' + (r.error || r.msg || '未知原因'); render(); return; }
      poll();
    });
  }

  function restore() {
    py('/pattern/progress').then(function (p) {
      if (!p.ok) return;
      if (p.running) { setProg(p, false); poll(); return; }
      if (p.error) { setProg(p, true); return; }
      if (p.total) { setProg(p, false); if (!S.data) fetchResults(); }
    });
  }

  function refreshParams() {
    var box = document.getElementById('pt-params');
    if (!box) return;
    box.innerHTML = paramsHtml();
    bindParams();
    drawTemplate();
  }

  function bindParams() {
    var f = document.getElementById('pt-fetch'); if (f) f.onclick = fetchTemplate;
    var m = document.getElementById('pt-method');
    if (m) m.onchange = function () { S.method = m.value; refreshParams(); };
    var sh = document.getElementById('pt-shared');
    if (sh) sh.onchange = function () { S.onlyShared = sh.checked; sh.parentNode.classList.toggle('on', sh.checked); };
  }

  function bind() {
    refreshParams();
    document.getElementById('pt-start').onclick = start;
    window.addEventListener('resize', onResize);
  }
  function onResize() { if (S.template && document.getElementById('pt-tplcv')) drawTemplate(); }

  function loadChartTemplate() {
    try {
      var raw = sessionStorage.getItem('patternTemplate');
      if (!raw) return false;
      var t = JSON.parse(raw);
      if (t && Array.isArray(t.closes) && t.closes.length >= 3) {
        S.template = t.closes; S.sourceCode = t.code || ''; S.sourceName = t.name || '';
        S.from = t.from || ''; S.to = t.to || ''; S.window = t.closes.length; S.tplFrom = 'K线框选';
        return true;
      }
    } catch (e) { }
    return false;
  }

  window.pagePattern = function () {
    document.getElementById('main').innerHTML = shell();
    loadChartTemplate();
    bind();
    render();
    if (S.meta) { refreshParams(); restore(); }
    else {
      py('/pattern/meta').then(function (d) {
        if (d.ok) {
          S.meta = d;
          if (d.defaults) { S.method = d.defaults.method; S.top = d.defaults.top; if (!S.template) S.window = d.defaults.window; }
        }
        refreshParams();
        restore();
      });
    }
  };

  window.disposePattern = function () {
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
    window.removeEventListener('resize', onResize);
  };
})();
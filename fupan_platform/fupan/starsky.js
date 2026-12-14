// 复盘平台 · 星空图（板块内个股二维散点/气泡图）
// 后端 /py/starsky/*。一次算出板块全部成分的多维指标，前端自由换 X/Y/气泡轴即时重绘。
(function () {
  'use strict';

  var S = {
    block: '', filter: '',
    x: 'pct', y: 'amp', size: 'float_mcap',
    meta: null, data: null, err: null, timer: null,
    points: [], hover: -1, fixMsg: ''
  };
  // 本次会话已经尝试追平的“板块|数据日期”，避免重复触发重算
  var fixedAt = '';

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
  function sgn(v) { var n = Number(v); if (isNaN(n) || n === 0) return ''; return n > 0 ? 'up' : 'down'; }
  function axisName(id) {
    var a = ((S.meta && S.meta.axes) || []).filter(function (x) { return x.id === id; })[0];
    return a ? a.name + (a.unit ? '(' + a.unit + ')' : '') : id;
  }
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
    h += '<div class="card" style="margin-bottom:10px"><h3>星空图 <em>板块内个股二维散点/气泡 · 换轴即时重绘</em></h3>';
    h += '<div id="ss-params"></div>';
    h += '<div style="margin-top:8px;display:flex;align-items:center;gap:8px">' +
      '<button class="btn on" id="ss-start">绘制星空图</button>' +
      '<div class="prog" id="ss-prog" style="display:none"><div class="pbar"><i style="width:0"></i></div><span></span></div>' +
      '</div></div>';
    h += '<div id="ss-result"></div>';
    h += '</div>';
    return h;
  }

  function blockOptions() {
    var f = S.filter.trim().toLowerCase();
    var list = ((S.meta && S.meta.blocks) || []).filter(function (b) {
      return !f || b.name.toLowerCase().indexOf(f) >= 0;
    });
    return list.map(function (b) {
      return '<option value="' + esc(b.name) + '"' + (S.block === b.name ? ' selected' : '') + '>' +
        esc(b.name) + '（' + b.count + '）</option>';
    }).join('');
  }

  function axisSelect(id, cur) {
    return '<select id="' + id + '" class="kinput" style="width:130px">' +
      ((S.meta && S.meta.axes) || []).map(function (a) {
        return '<option value="' + a.id + '"' + (cur === a.id ? ' selected' : '') + '>' + esc(a.name) + (a.unit ? '(' + a.unit + ')' : '') + '</option>';
      }).join('') + '</select>';
  }

  function paramsHtml() {
    if (!S.meta) return '<div class="dim">板块列表加载中…</div>';
    var h = '<div class="kbar">';
    h += '<label>过滤 <input id="ss-filter" class="kinput" style="width:110px" value="' + esc(S.filter) + '" placeholder="板块名关键字"></label>';
    h += '<label>板块 <select id="ss-block" class="kinput" style="width:260px">' + blockOptions() + '</select></label>';
    h += '<span class="dim">共 ' + S.meta.blocks.length + ' 个板块</span>';
    h += '</div>';
    h += '<div class="kbar">';
    h += '<label>X轴 ' + axisSelect('ss-x', S.x) + '</label>';
    h += '<label>Y轴 ' + axisSelect('ss-y', S.y) + '</label>';
    h += '<label>气泡大小 ' + axisSelect('ss-size', S.size) + '</label>';
    h += '<span class="dim">红=当日涨 绿=当日跌；换轴不重算</span>';
    h += '</div>';
    return h;
  }

  function setProg(p, err) {
    var box = document.getElementById('ss-prog');
    var btn = document.getElementById('ss-start');
    if (btn) btn.disabled = !!(p && p.running);
    if (!box) return;
    if (!p) { box.style.display = 'none'; return; }
    box.style.display = 'flex';
    box.className = 'prog' + (err ? ' err' : '');
    box.querySelector('i').style.width = (p.percent || 0) + '%';
    box.querySelector('span').textContent =
      (p.running ? '计算中 ' : '已完成 ') + (p.percent || 0) + '% ' +
      (p.done || 0) + '/' + (p.total || 0) + ' 已用 ' + (p.elapsed_seconds || 0) + 's';
    if (p.error) {
      box.className = 'prog err';
      box.querySelector('i').style.width = '100%';
      box.querySelector('span').textContent = p.error;
    }
  }

  // ---------- 结果 ----------
  function render() {
    var box = document.getElementById('ss-result');
    if (!box) return;
    var d = S.data, h = '';
    if (S.err) {
      h += '<div class="card"><div class="empty">' + esc(S.err) + '</div></div>';
    } else if (!d) {
      h += '<div class="card"><div class="empty">选择板块后点「绘制星空图」</div></div>';
    } else {
      h += '<div class="card"><h3>星空图 · ' + esc(d.block) + ' <em>' + d.count + ' 只成分 · 数据日期 ' +
        esc(d.data_date || '') + ' · 耗时 ' + (d.elapsed_seconds || 0) + 's</em></h3>';
      if (d.stale) {
        // 落盘快照不随日线更新自动刷新：明确告知落后，而不是让人以为行情只到这一天
        h += '<div class="dim" style="margin:-2px 0 8px;color:#d9534f">⚠ 底层日线已到 <b>' +
          esc(d.latest_date || '-') + '</b>，上图是 <b>' + esc(d.data_date || '-') +
          '</b> 的旧快照' + (S.fixMsg ? '（' + esc(S.fixMsg) + '）' : '') + '</div>';
      }
      h += '<div class="kchart" id="ss-chart" style="height:460px"><canvas id="ss-cv"></canvas><div class="kdtip" id="ss-tip"></div></div>';
      h += '<div class="klegend"><span><i class="kdot-up"></i>当日涨</span><span><i class="kdot-down"></i>当日跌</span>' +
        '<span>气泡大小 = ' + esc(axisName(S.size)) + '</span><span>点击散点跳转K线 · PageUp/PageDown 按成分顺序循环</span></div>';
      h += '</div>';
      h += tableCard(d);
      h += '<div class="card" style="margin-top:10px"><h3>口径说明</h3><div class="dim">' + esc((S.meta && S.meta.note) || '') + '</div></div>';
    }
    box.innerHTML = h;
    if (d) { drawScatter(); bindCanvas(); bindTable(); }
  }

  function tableCard(d) {
    var rows = d.items || [];
    var h = '<div class="card" style="margin-top:10px"><h3>成分明细 <em>按代码顺序（即导航顺序）· ' + rows.length + ' 只</em></h3>';
    h += '<div style="max-height:360px;overflow-y:auto"><table><thead><tr><th>#</th><th>代码</th><th>名称</th><th>现价</th><th>当日涨幅%</th><th>振幅%</th><th>流通市值(亿)</th><th>换手率%</th></tr></thead><tbody>';
    rows.forEach(function (r, i) {
      h += '<tr><td class="dim">' + (i + 1) + '</td>' +
        '<td><a class="klink" data-c="' + esc(r.code) + '">' + esc(r.code) + '</a></td>' +
        '<td style="text-align:left"><a class="klink" data-c="' + esc(r.code) + '">' + esc(r.name) + '</a></td>' +
        '<td>' + num(r.price) + '</td>' +
        '<td class="' + sgn(r.pct) + '">' + num(r.pct) + '</td>' +
        '<td>' + num(r.amp) + '</td>' +
        '<td class="dim">' + num(r.float_mcap) + '</td>' +
        '<td class="dim">' + num(r.turnover) + '</td></tr>';
    });
    h += '</tbody></table></div>';
    if (d.missing_codes && d.missing_codes.length) h += '<div class="dim" style="margin-top:6px">缺本地数据：' + esc(d.missing_codes.join(', ')) + '</div>';
    return h + '</div>';
  }

  function navTo(code) {
    var rows = (S.data && S.data.items) || [];
    var codes = rows.map(function (r) { return { code: r.code, name: r.name || '' }; });
    var idx = codes.findIndex(function (s) { return s.code === code; });
    sessionStorage.setItem('chartNavCtx', JSON.stringify({
      source: 'starsky', label: '星空图·' + (S.data ? S.data.block : ''), codes: codes, index: idx >= 0 ? idx : 0
    }));
    sessionStorage.setItem('chartCode', code);
    location.hash = '#/chart';
  }

  function bindTable() {
    var box = document.getElementById('ss-result');
    box.onclick = function (e) {
      var a = e.target.closest('.klink');
      if (a) navTo(a.dataset.c);
    };
  }

  // ---------- 散点绘制 ----------
  function niceTicks(min, max, count) {
    if (!(max > min)) { min -= 1; max += 1; }
    var span = max - min, raw = span / count, mag = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10));
    var norm = raw / mag, step = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
    var out = [], v = Math.ceil(min / step) * step;
    for (; v <= max + 1e-9; v += step) out.push(Math.round(v * 1e6) / 1e6);
    return out;
  }

  function drawScatter() {
    var cv = document.getElementById('ss-cv');
    var host = document.getElementById('ss-chart');
    if (!cv || !host || !S.data) return;
    var dpr = window.devicePixelRatio || 1;
    var W = host.clientWidth, H = 460;
    cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + 'px'; cv.style.height = H + 'px';
    var ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    var items = S.data.items || [];
    var padL = 60, padR = 24, padT = 18, padB = 42;
    var pw = W - padL - padR, ph = H - padT - padB;

    function extent(id) {
      var lo = Infinity, hi = -Infinity;
      items.forEach(function (r) { var v = r[id]; if (v != null && isFinite(v)) { if (v < lo) lo = v; if (v > hi) hi = v; } });
      if (lo === Infinity) { lo = 0; hi = 1; }
      if (lo === hi) { lo -= 1; hi += 1; }
      var pad = (hi - lo) * 0.06; return [lo - pad, hi + pad];
    }
    var xr = extent(S.x), yr = extent(S.y), sr = extent(S.size);
    function X(v) { return padL + (v - xr[0]) / (xr[1] - xr[0]) * pw; }
    function Y(v) { return padT + ph - (v - yr[0]) / (yr[1] - yr[0]) * ph; }
    function R(v) {
      if (v == null || !isFinite(v)) return 5;
      var t = (v - sr[0]) / (sr[1] - sr[0] || 1);
      return 3 + Math.sqrt(Math.max(0, Math.min(1, t))) * 13;
    }

    var css = getComputedStyle(document.documentElement);
    var cLine = css.getPropertyValue('--line').trim() || '#2f2f2f';
    var cMuted = css.getPropertyValue('--muted').trim() || '#7a7a7a';
    var cText = css.getPropertyValue('--text').trim() || '#d0d0d0';
    var cUp = css.getPropertyValue('--up').trim() || '#ff3b30';
    var cDown = css.getPropertyValue('--down').trim() || '#00b050';

    // 网格 + 刻度
    ctx.font = '11px "Microsoft YaHei",sans-serif';
    ctx.strokeStyle = cLine; ctx.fillStyle = cMuted; ctx.lineWidth = 1;
    niceTicks(xr[0], xr[1], 7).forEach(function (t) {
      var px = X(t);
      ctx.beginPath(); ctx.moveTo(px, padT); ctx.lineTo(px, padT + ph); ctx.stroke();
      ctx.textAlign = 'center'; ctx.fillText(String(t), px, padT + ph + 16);
    });
    niceTicks(yr[0], yr[1], 6).forEach(function (t) {
      var py = Y(t);
      ctx.beginPath(); ctx.moveTo(padL, py); ctx.lineTo(padL + pw, py); ctx.stroke();
      ctx.textAlign = 'right'; ctx.fillText(String(t), padL - 8, py + 4);
    });
    // 轴标题
    ctx.fillStyle = cText; ctx.textAlign = 'center';
    ctx.fillText(axisName(S.x), padL + pw / 2, H - 6);
    ctx.save(); ctx.translate(14, padT + ph / 2); ctx.rotate(-Math.PI / 2); ctx.fillText(axisName(S.y), 0, 0); ctx.restore();

    // 散点
    S.points = [];
    items.forEach(function (r, i) {
      var vx = r[S.x], vy = r[S.y];
      if (vx == null || vy == null || !isFinite(vx) || !isFinite(vy)) return;
      var px = X(vx), py = Y(vy), rad = R(r[S.size]);
      var col = r.pct > 0 ? cUp : (r.pct < 0 ? cDown : cMuted);
      ctx.beginPath(); ctx.arc(px, py, rad, 0, Math.PI * 2);
      ctx.fillStyle = col; ctx.globalAlpha = 0.55; ctx.fill();
      ctx.globalAlpha = 1; ctx.strokeStyle = col; ctx.lineWidth = 1; ctx.stroke();
      S.points.push({ i: i, x: px, y: py, r: rad, code: r.code });
    });
    // 边框
    ctx.strokeStyle = cLine; ctx.strokeRect(padL, padT, pw, ph);
    if (S.hover >= 0) highlight(S.hover);
  }

  function highlight(idx) {
    var cv = document.getElementById('ss-cv');
    if (!cv) return;
    var p = S.points.filter(function (q) { return q.i === idx; })[0];
    if (!p) return;
    var ctx = cv.getContext('2d');
    ctx.beginPath(); ctx.arc(p.x, p.y, p.r + 3, 0, Math.PI * 2);
    ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1.5; ctx.stroke();
  }

  function bindCanvas() {
    var cv = document.getElementById('ss-cv');
    var tip = document.getElementById('ss-tip');
    var host = document.getElementById('ss-chart');
    if (!cv) return;
    function hit(mx, my) {
      var best = -1, bd = Infinity;
      S.points.forEach(function (p) {
        var d = Math.sqrt((mx - p.x) * (mx - p.x) + (my - p.y) * (my - p.y));
        if (d <= p.r + 2 && d < bd) { bd = d; best = p.i; }
      });
      return best;
    }
    cv.onmousemove = function (e) {
      var rect = cv.getBoundingClientRect();
      var mx = e.clientX - rect.left, my = e.clientY - rect.top;
      var idx = hit(mx, my);
      if (idx !== S.hover) { S.hover = idx; drawScatter(); }
      if (idx >= 0) {
        var r = S.data.items[idx];
        tip.style.display = 'block';
        tip.innerHTML = '<b>' + esc(r.name) + ' ' + esc(r.code) + '</b><br>' +
          '现价 ' + num(r.price) + ' 涨幅 <span class="' + sgn(r.pct) + '">' + num(r.pct) + '%</span><br>' +
          '振幅 ' + num(r.amp) + '% 流通市值 ' + num(r.float_mcap) + '亿<br>' +
          '换手 ' + num(r.turnover) + '% 量比 ' + num(r.vol_ratio) + '<br>' +
          '5日 ' + num(r.chg5) + '% 20日 ' + num(r.chg20) + '%';
        var tx = mx + 14, ty = my + 14;
        if (tx + 180 > host.clientWidth) tx = mx - 190;
        if (ty + 110 > 460) ty = my - 120;
        tip.style.left = tx + 'px'; tip.style.top = ty + 'px';
        cv.style.cursor = 'pointer';
      } else { tip.style.display = 'none'; cv.style.cursor = 'default'; }
    };
    cv.onmouseleave = function () { tip.style.display = 'none'; if (S.hover !== -1) { S.hover = -1; drawScatter(); } };
    cv.onclick = function (e) {
      var rect = cv.getBoundingClientRect();
      var idx = hit(e.clientX - rect.left, e.clientY - rect.top);
      if (idx >= 0) navTo(S.data.items[idx].code);
    };
  }

  // ---------- 加载 ----------
  function readParams() {
    var f = document.getElementById('ss-filter'); if (f) S.filter = f.value;
    var b = document.getElementById('ss-block'); if (b) S.block = b.value;
    var x = document.getElementById('ss-x'); if (x) S.x = x.value;
    var y = document.getElementById('ss-y'); if (y) S.y = y.value;
    var z = document.getElementById('ss-size'); if (z) S.size = z.value;
  }

  function start() {
    readParams();
    if (!S.block) { setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: '请先选择板块' }, true); return; }
    setProg({ percent: 0, done: 0, total: 0, elapsed_seconds: 0, running: true });
    post('/starsky/start', { block: S.block }).then(function (d) {
      if (!d.ok) { setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: d.error || '启动失败' }, true); return; }
      poll();
    });
  }

  function poll() {
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      py('/starsky/progress').then(function (p) {
        if (!p.ok) { clearInterval(S.timer); S.timer = null; return; }
        setProg(p, false);
        if (!p.running) {
          clearInterval(S.timer); S.timer = null;
          if (p.error) return;
          fetchResults();
        }
      });
    }, 700);
  }

  function fetchResults() {
    py('/starsky/results').then(function (d) {
      if (!d.ok) { S.err = d.error || '读取结果失败'; render(); return; }
      S.err = null; S.data = d; S.hover = -1;
      render();
      if (d.stale) autoFix(d);
    });
  }

  // 结果落后于日线时，按上次板块在后台重算一次（同一个“板块|数据日期”只自动跑一次）
  function autoFix(d) {
    var key = d.block + '|' + (d.data_date || '');
    if (fixedAt === key) return;
    fixedAt = key;
    S.fixMsg = '已自动按「' + d.block + '」重算，完成后自动刷新';
    render();
    post('/starsky/refresh', {}).then(function (r) {
      if (!r.ok) { S.fixMsg = '自动重算未启动：' + (r.error || r.msg || '未知原因'); render(); return; }
      poll();
    });
  }

  function restore() {
    py('/starsky/progress').then(function (p) {
      if (!p.ok) return;
      if (p.running) { setProg(p, false); poll(); return; }
      if (p.error) { setProg(p, true); return; }
      if (p.total) { setProg(p, false); if (!S.data) fetchResults(); }
    });
  }

  function refreshParams() {
    var box = document.getElementById('ss-params');
    if (!box) return;
    box.innerHTML = paramsHtml();
    bindParams();
  }

  function bindParams() {
    var f = document.getElementById('ss-filter');
    if (f) f.oninput = function () {
      S.filter = f.value;
      var b = document.getElementById('ss-block');
      var keep = S.block;
      b.innerHTML = blockOptions();
      if (keep && Array.prototype.some.call(b.options, function (o) { return o.value === keep; })) b.value = keep;
      else if (b.options.length) { b.selectedIndex = 0; S.block = b.value; }
    };
    var b = document.getElementById('ss-block');
    if (b) b.onchange = function () { S.block = b.value; };
    ['ss-x', 'ss-y', 'ss-size'].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.onchange = function () {
        readParams();
        if (S.data) { S.hover = -1; drawScatter(); }
      };
    });
  }

  function bind() {
    refreshParams();
    document.getElementById('ss-start').onclick = start;
    window.addEventListener('resize', onResize);
  }
  function onResize() { if (S.data && document.getElementById('ss-cv')) drawScatter(); }

  window.pageStarsky = function () {
    document.getElementById('main').innerHTML = shell();
    bind();
    render();
    if (S.meta) { refreshParams(); restore(); }
    else {
      py('/starsky/meta').then(function (d) {
        if (d.ok) {
          S.meta = d;
          if (d.defaults) { S.x = d.defaults.x; S.y = d.defaults.y; S.size = d.defaults.size; }
          if (!S.block && d.blocks.length) {
            var mid = d.blocks.filter(function (b) { return b.count >= 30 && b.count <= 120; })[0];
            S.block = (mid || d.blocks[0]).name;
          }
        }
        refreshParams();
        restore();
      });
    }
  };

  window.disposeStarsky = function () {
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
    window.removeEventListener('resize', onResize);
  };
})();
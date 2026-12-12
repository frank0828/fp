// 复盘平台 · 阴阳谱核心（百日新高/新低家数 + 金银手指）
// 后端 /py/yinyangpu/*，统计全市场创新高/新低家数并识别金银手指交叉。
// 使用本地不复权日线统计 N 日新高/新低家数。
// 走势区间可交互：滚轮缩放 / 拖拽平移 / 双指捏合 / 双击复位 / 导航条框选与拖柄。
// 显示层可调：居中均线平滑（仅绘图，读数/信号为原始值）/ 面积 / 镜像 / 色带 / 标记 / 网格 / PNG 导出。
(function () {
  'use strict';

  var MIN_SPAN = 8;

  var S = {
    window: 100, range: 250,
    meta: null, data: null, err: null, timer: null,
    bars: [], hover: -1,
    view: null, drag: null, pinch: null, pointers: {}, navDrag: null, viewTimer: null,
    disp: { smooth: true, smoothWin: 5, area: true, mirror: true, regime: true, marks: true, grid: true, zones: true },
    smoothCache: null
  };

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
  function cssVars() {
    var css = getComputedStyle(document.documentElement);
    function v(name, fb) { return css.getPropertyValue(name).trim() || fb; }
    return {
      line: v('--line', '#2f2f2f'), muted: v('--muted', '#7a7a7a'), text: v('--text', '#d0d0d0'),
      up: v('--up', '#ff3b30'), down: v('--down', '#00b050'), accent: v('--accent', '#e0b050'),
      panel: v('--panel', '#1b1b1b'), line2: v('--line2', '#3a3a3a')
    };
  }

  // ---------- 骨架 ----------
  function shell() {
    var h = '<div class="page">';
    h += '<div class="card" style="margin-bottom:10px"><h3>阴阳谱核心 <em>大盘阴阳谱近似移植 · 百日新高/新低家数 · 金银手指</em></h3>';
    h += '<div id="yy-params"></div>';
    h += '<div style="margin-top:8px;display:flex;align-items:center;gap:8px">' +
      '<button class="btn on" id="yy-start">计算阴阳谱</button>' +
      '<div class="prog" id="yy-prog" style="display:none"><div class="pbar"><i style="width:0"></i></div><span></span></div>' +
      '</div></div>';
    h += '<div id="yy-result"></div>';
    h += '</div>';
    return h;
  }

  function paramsHtml() {
    if (!S.meta) return '<div class="dim">参数加载中…</div>';
    var h = '<div class="kbar">';
    h += '<label>新高/新低窗口 <select id="yy-window" class="kinput" style="width:120px">' +
      (S.meta.windows || [100]).map(function (w) {
        return '<option value="' + w + '"' + (S.window === w ? ' selected' : '') + '>' + w + ' 日</option>';
      }).join('') + '</select></label>';
    h += '<label>显示范围 <select id="yy-range" class="kinput" style="width:130px">' +
      [[250, '近 250 日'], [500, '近 500 日'], [1000, '近 1000 日'], [0, '全部历史']].map(function (r) {
        return '<option value="' + r[0] + '"' + (S.range === r[0] ? ' selected' : '') + '>' + r[1] + '</option>';
      }).join('') + '</select></label>';
    h += '<span class="pill">' + esc(S.meta.universe || '全A股') + '</span>';
    h += '<span class="pill">' + esc(S.meta.adjust || '不复权') + '</span>';
    h += '<span class="pill" style="border-color:var(--accent);color:var(--accent)">本地日线口径</span>';
    h += '<span class="dim">改窗口需点「计算」重算；改范围重置视窗</span>';
    h += '</div>';
    return h;
  }

  function setProg(p, err) {
    var box = document.getElementById('yy-prog');
    var btn = document.getElementById('yy-start');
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

  // ---------- 视窗 ----------
  function full() { return (S.data && S.data.series) || []; }

  function clampView(a, b) {
    var n = full().length;
    if (!n) return { a: 0, b: 0 };
    var span = b - a;
    if (span < MIN_SPAN) { var mid = (a + b) / 2; a = mid - MIN_SPAN / 2; b = mid + MIN_SPAN / 2; span = MIN_SPAN; }
    if (span > n) { a = 0; b = n; }
    if (a < 0) { b -= a; a = 0; }
    if (b > n) { a -= b - n; b = n; }
    if (a < 0) a = 0;
    return { a: a, b: b };
  }
  function presetView(r) {
    var n = full().length;
    if (!r || r >= n) return { a: 0, b: n };
    return { a: n - r, b: n };
  }
  function ensureView() {
    if (!S.view) { var p = presetView(S.range); S.view = clampView(p.a, p.b); }
  }
  function visible() {
    var s = full();
    if (!S.view) return s;
    var a = Math.max(0, Math.floor(S.view.a));
    var b = Math.min(s.length, Math.ceil(S.view.b));
    if (b <= a) return s.slice(a, Math.min(s.length, a + 1));
    return s.slice(a, b);
  }
  function setView(a, b, immediate) {
    if (!S.data) return;
    S.view = clampView(a, b);
    S.hover = -1;
    var tip = document.getElementById('yy-tip');
    if (tip) tip.style.display = 'none';
    updateViewLabel();
    drawChart();
    drawNav();
    if (S.viewTimer) { clearTimeout(S.viewTimer); S.viewTimer = null; }
    if (immediate) refreshSignalCard();
    else S.viewTimer = setTimeout(function () { S.viewTimer = null; refreshSignalCard(); }, 160);
  }
  function zoomBy(factor, anchorT) {
    if (!S.data) return;
    ensureView();
    var v = S.view, span = v.b - v.a;
    var t = v.a + anchorT * span;
    var ns = span * factor;
    setView(t - anchorT * ns, t + (1 - anchorT) * ns);
  }
  function updateViewLabel() {
    var el = document.getElementById('yy-viewlabel');
    if (!el) return;
    var bars = visible(), n = full().length;
    if (!bars.length) { el.textContent = '—'; return; }
    el.textContent = bars[0].date + ' → ' + bars[bars.length - 1].date + ' · ' + bars.length + ' 交易日 / 共 ' + n;
  }

  // ---------- 结果 ----------
  function render() {
    var box = document.getElementById('yy-result');
    if (!box) return;
    var d = S.data, h = '';
    if (S.err) {
      h += '<div class="card"><div class="empty">' + esc(S.err) + '</div></div>';
    } else if (!d) {
      h += '<div class="card"><div class="empty">设置窗口后点「计算阴阳谱」（全市场约 30 秒）</div></div>';
    } else {
      ensureView();
      var s = d.series || [];
      var last = s[s.length - 1] || {};
      var regime = last.jszqj ? '金手指区间（偏多）' : (last.yszqj ? '银手指区间（偏空）' : '—');
      var yszN = 0, jszN = 0;
      s.forEach(function (x) { yszN += x.ysz; jszN += x.jsz; });
      h += '<div class="card" style="margin-bottom:10px"><h3>当前读数 <em>' + esc(d.data_date || '') +
        ' · 窗口 ' + d.window + ' 日 · ' + d.stock_count + ' 只 · 耗时 ' + (d.elapsed_seconds || 0) + 's</em></h3>';
      if (d.stale) {
        // 磁盘快照不随日线更新自动刷新：明确告知落后，而不是让用户以为行情只到这一天
        h += '<div class="dim" style="margin:-2px 0 8px;color:#d9534f">⚠ 底层日线已到 <b>' +
          esc(d.latest_date || '-') + '</b>，上面是 <b>' + esc(d.data_date || '-') +
          '</b> 的旧快照（落后 ' + staleGap(s, d) + ' 个交易日），已自动重算，也可点「计算阴阳谱」</div>';
      }
      h += '<div class="kv">' +
        '<div>阳谱 yap(多方)<b class="up">' + num(last.yap) + '%</b></div>' +
        '<div>阴谱 yip(空方)<b class="down">' + num(last.yip) + '%</b></div>' +
        '<div>创新高家数<b class="up">' + (last.qscxh == null ? '—' : last.qscxh) + '</b></div>' +
        '<div>创新低家数<b class="down">' + (last.qscxl == null ? '—' : last.qscxl) + '</b></div>' +
        '<div>当前区间<b style="font-size:13px">' + esc(regime) + '</b></div>' +
        '</div>';
      h += '<div class="dim" style="margin-top:6px">全历史信号：金手指 ' + jszN + ' 次 · 银手指 ' + yszN +
        ' 次 · 共 ' + d.date_count + ' 个交易日（' + esc(s[0] ? s[0].date : '') + ' 起）</div>';
      h += '</div>';

      h += '<div class="card"><h3>阴阳谱走势 <em>yap/yip 占比 · 金银手指 · BARSLAST 区间着色</em></h3>';
      h += '<div class="kbar" style="margin-bottom:6px">' +
        '<button class="btn" id="yy-zoomin">＋ 放大</button>' +
        '<button class="btn" id="yy-zoomout">－ 缩小</button>' +
        '<button class="btn" id="yy-reset">⟲ 复位</button>' +
        '<button class="btn" id="yy-full">⤢ 全历史</button>' +
        '<span class="pill" id="yy-viewlabel">—</span>' +
        '<span class="dim">滚轮缩放 · 拖拽平移 · 双击复位 · 下方导航条框选/拖柄调区间</span>' +
        '</div>';
      h += displayControlsHtml();
      h += '<div class="kchart" id="yy-chart" style="height:420px"><canvas id="yy-cv"></canvas><div class="kdtip" id="yy-tip"></div></div>';
      h += '<div class="kchart" id="yy-navhost" style="height:64px;margin-top:6px" title="导航条：拖柄缩放 · 拖动平移 · 空白框选 · 双击全历史"><canvas id="yy-nav"></canvas></div>';
      h += '<div class="klegend">' +
        '<span><i class="kdot-up"></i>阳谱 yap（多方占比）</span>' +
        '<span><i class="kdot-down"></i>阴谱 yip（空方占比）</span>' +
        '<span><i style="background:var(--accent)"></i>金手指▲（偏多）</span>' +
        '<span><i style="background:#c0c0c0"></i>银手指▼（偏空）</span>' +
        '<span>顶部色带=金/银手指区间 · 虚线=50% · 上下边带=饱和≥90/恐慌≤10 · 平滑仅影响显示，读数与信号为原始值</span>' +
        '</div></div>';

      h += '<div id="yy-sigcard">' + signalTable(visible()) + '</div>';
      h += '<div class="card" style="margin-top:10px"><h3>口径说明 <em style="color:var(--accent)">本地日线口径</em></h3><div class="dim">' + esc(d.note || (S.meta && S.meta.note) || '') + '</div></div>';
    }
    box.innerHTML = h;
    if (d) {
      injectStyle();
      updateViewLabel();
      drawChart();
      drawNav();
      bindCanvas();
      bindNav();
      bindViewbar();
      bindDisplay();
    }
  }

  function refreshSignalCard() {
    var el = document.getElementById('yy-sigcard');
    if (el) el.innerHTML = signalTable(visible());
  }

  function signalTable(bars) {
    var ev = [];
    for (var i = bars.length - 1; i >= 0 && ev.length < 60; i--) {
      if (bars[i].jsz || bars[i].ysz) ev.push(bars[i]);
    }
    var d0 = bars.length ? bars[0].date : '—';
    var d1 = bars.length ? bars[bars.length - 1].date : '—';
    var h = '<div class="card" style="margin-top:10px"><h3>当前区间金银手指信号 <em>' + esc(d0) + ' → ' + esc(d1) + ' · 最新在上 · 最多 60 条</em></h3>';
    if (!ev.length) { h += '<div class="empty">当前区间内无交叉信号（可缩小/移动区间查看）</div>'; return h + '</div>'; }
    h += '<div class="yy-scroll" style="max-height:340px;overflow-y:auto"><table><thead><tr>' +
      '<th>日期</th><th>信号</th><th>创新高家数</th><th>创新低家数</th><th>阳谱yap%</th><th>阴谱yip%</th></tr></thead><tbody>';
    ev.forEach(function (x) {
      var isJ = !!x.jsz;
      h += '<tr>' +
        '<td style="text-align:left">' + esc(x.date) + '</td>' +
        '<td style="text-align:left;color:' + (isJ ? 'var(--accent)' : '#c0c0c0') + '">' + (isJ ? '金手指▲ 偏多' : '银手指▼ 偏空') + '</td>' +
        '<td class="up">' + x.qscxh + '</td>' +
        '<td class="down">' + x.qscxl + '</td>' +
        '<td class="up">' + num(x.yap) + '</td>' +
        '<td class="down">' + num(x.yip) + '</td></tr>';
    });
    return h + '</tbody></table></div></div>';
  }

  function injectStyle() {
    if (document.getElementById('yy-style')) return;
    var st = document.createElement('style');
    st.id = 'yy-style';
    st.textContent =
      '#yy-result .yy-scroll{scrollbar-width:thin;scrollbar-color:var(--line2) var(--panel)}' +
      '#yy-result .yy-scroll::-webkit-scrollbar{width:8px}' +
      '#yy-result .yy-scroll::-webkit-scrollbar-track{background:var(--panel)}' +
      '#yy-result .yy-scroll::-webkit-scrollbar-thumb{background:var(--line2);border-radius:4px}' +
      '#yy-result .yy-scroll::-webkit-scrollbar-thumb:hover{background:var(--accent)}' +
      '#yy-chart canvas{touch-action:none;cursor:crosshair}' +
      '#yy-navhost canvas{touch-action:none;cursor:crosshair}';
    document.head.appendChild(st);
  }

  // ---------- 几何 ----------
  function geom(W, H) {
    var padL = 46, padR = 16, padT = 16, padB = 40;
    return { padL: padL, padR: padR, padT: padT, padB: padB, pw: W - padL - padR, ph: H - padT - padB };
  }
  function navGeom(W) {
    var padL = 46, padR = 16, padT = 6, padB = 18, H = 64;
    return { padL: padL, padR: padR, padT: padT, padB: padB, pw: W - padL - padR, ph: H - padT - padB };
  }

  // ---------- 显示平滑 ----------
  // 居中均线仅作用于绘图；tooltip/当前读数/信号表始终用原始值，不改变任何计算口径。
  function smoothFull(win) {
    if (S.smoothCache && S.smoothCache.win === win) return S.smoothCache;
    var s = full(), n = s.length, half = Math.floor(win / 2);
    var yap = new Array(n), yip = new Array(n);
    for (var i = 0; i < n; i++) {
      var sum = 0, cnt = 0;
      var lo = Math.max(0, i - half), hi = Math.min(n - 1, i + half);
      for (var j = lo; j <= hi; j++) {
        var v = s[j].yap;
        if (v != null && isFinite(v)) { sum += v; cnt++; }
      }
      if (cnt) { yap[i] = sum / cnt; yip[i] = 100 - yap[i]; }
      else { yap[i] = null; yip[i] = null; }
    }
    S.smoothCache = { win: win, yap: yap, yip: yip };
    return S.smoothCache;
  }
  function dispSeries(bars) {
    if (!S.disp.smooth) {
      return {
        yap: bars.map(function (b) { return b.yap; }),
        yip: bars.map(function (b) { return b.yip; })
      };
    }
    var sm = smoothFull(S.disp.smoothWin);
    var a = S.view ? Math.max(0, Math.floor(S.view.a)) : 0;
    return { yap: sm.yap.slice(a, a + bars.length), yip: sm.yip.slice(a, a + bars.length) };
  }

  // ---------- 极值区（饱和 yap≥90 / 恐慌 yap≤10，仅显示参考带，不改变任何计算） ----------
  function zoneBands(ctx, g, Y, c, alpha) {
    if (!S.disp.zones) return;
    ctx.globalAlpha = alpha === undefined ? 0.08 : alpha;
    ctx.fillStyle = c.up;
    ctx.fillRect(g.padL, Y(100), g.pw, Y(90) - Y(100));
    ctx.fillStyle = c.down;
    ctx.fillRect(g.padL, Y(10), g.pw, Y(0) - Y(10));
    ctx.globalAlpha = 1;
    ctx.save(); ctx.setLineDash([3, 3]); ctx.lineWidth = 1; ctx.globalAlpha = 0.55;
    ctx.strokeStyle = c.up;
    ctx.beginPath(); ctx.moveTo(g.padL, Y(90)); ctx.lineTo(g.padL + g.pw, Y(90)); ctx.stroke();
    ctx.strokeStyle = c.down;
    ctx.beginPath(); ctx.moveTo(g.padL, Y(10)); ctx.lineTo(g.padL + g.pw, Y(10)); ctx.stroke();
    ctx.restore();
  }
  function zoneLabels(ctx, g, Y, c) {
    if (!S.disp.zones) return;
    ctx.font = '11px "Microsoft YaHei",sans-serif';
    ctx.textAlign = 'right';
    [['饱和区 ≥90', c.up, (Y(100) + Y(90)) / 2], ['恐慌区 ≤10', c.down, (Y(10) + Y(0)) / 2]].forEach(function (z) {
      var tw = ctx.measureText(z[0]).width;
      var x = g.padL + g.pw - 6;
      ctx.fillStyle = c.panel; ctx.globalAlpha = 0.75;
      ctx.fillRect(x - tw - 4, z[2] - 9, tw + 8, 14);
      ctx.globalAlpha = 1;
      ctx.fillStyle = z[1];
      ctx.fillText(z[0], x, z[2] + 4);
    });
  }

  // ---------- 走势绘制 ----------
  function drawChart() {
    var cv = document.getElementById('yy-cv');
    var host = document.getElementById('yy-chart');
    if (!cv || !host || !S.data) return;
    var bars = visible();
    S.bars = bars;
    var dpr = window.devicePixelRatio || 1;
    var W = host.clientWidth, H = 420;
    if (W < 10) return;
    cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + 'px'; cv.style.height = H + 'px';
    var ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    var n = bars.length;
    if (!n) return;
    var g = geom(W, H);
    var padL = g.padL, padT = g.padT, pw = g.pw, ph = g.ph;
    function X(i) { return padL + (i + 0.5) / n * pw; }
    function Y(v) { return padT + ph - (v / 100) * ph; }
    var half = pw / n / 2;

    var c = cssVars();
    var cLine = c.line, cMuted = c.muted, cUp = c.up, cDown = c.down, cAccent = c.accent;
    var ds = dispSeries(bars);

    // 区间色带：顶部细带（金手指区间红 / 银手指区间绿），不再整幅铺底
    if (S.disp.regime) {
      var rcol = function (b) { return b.jszqj ? cUp : (b.yszqj ? cDown : null); };
      var runStart = 0, runCol = rcol(bars[0]);
      for (var i = 1; i <= n; i++) {
        var col = i < n ? rcol(bars[i]) : null;
        if (col !== runCol) {
          if (runCol) {
            ctx.fillStyle = runCol; ctx.globalAlpha = 0.8;
            ctx.fillRect(X(runStart) - half, padT, X(i - 1) - X(runStart) + half * 2, 4);
            ctx.globalAlpha = 1;
          }
          runStart = i; runCol = col;
        }
      }
    }

    // Y 刻度（0/25/50/75/100）；横向网格可关，刻度始终保留
    ctx.font = '11px "Microsoft YaHei",sans-serif';
    ctx.lineWidth = 1;
    [0, 25, 50, 75, 100].forEach(function (t) {
      var py = Y(t);
      if (S.disp.grid && t !== 50) {
        ctx.strokeStyle = cLine; ctx.globalAlpha = 0.55;
        ctx.beginPath(); ctx.moveTo(padL, py); ctx.lineTo(padL + pw, py); ctx.stroke();
        ctx.globalAlpha = 1;
      }
      ctx.fillStyle = cMuted; ctx.textAlign = 'right'; ctx.fillText(String(t), padL - 6, py + 4);
    });
    // X 日期刻度（约 6 个）；竖向网格线随网格开关
    var step = Math.max(1, Math.floor(n / 6));
    ctx.textAlign = 'center';
    for (var k = 0; k < n; k += step) {
      var px = X(k);
      if (S.disp.grid) {
        ctx.strokeStyle = cLine; ctx.globalAlpha = 0.4;
        ctx.beginPath(); ctx.moveTo(px, padT); ctx.lineTo(px, padT + ph); ctx.stroke();
        ctx.globalAlpha = 1;
      }
      ctx.fillStyle = cMuted; ctx.fillText(bars[k].date, px, padT + ph + 16);
    }
    // 50% 参考虚线（始终保留）
    ctx.save(); ctx.setLineDash([4, 4]); ctx.strokeStyle = cMuted; ctx.globalAlpha = 0.6;
    ctx.beginPath(); ctx.moveTo(padL, Y(50)); ctx.lineTo(padL + pw, Y(50)); ctx.stroke(); ctx.restore();

    // 极值区边带（饱和≥90 红 / 恐慌≤10 绿）+ 边界虚线
    zoneBands(ctx, g, Y, c);

    // 面积：yap 与 50% 之间，上方红 / 下方绿（按 50% 线裁剪两遍）
    if (S.disp.area) {
      var y50 = Y(50), segs = [], cur = [];
      for (var i2 = 0; i2 <= n; i2++) {
        var av = i2 < n ? ds.yap[i2] : null;
        if (av == null || !isFinite(av)) {
          if (cur.length > 1) segs.push(cur);
          cur = [];
        } else cur.push([X(i2), Y(av)]);
      }
      segs.forEach(function (seg) {
        function areaPath() {
          ctx.beginPath();
          ctx.moveTo(seg[0][0], y50);
          seg.forEach(function (p) { ctx.lineTo(p[0], p[1]); });
          ctx.lineTo(seg[seg.length - 1][0], y50);
          ctx.closePath();
        }
        ctx.save();
        ctx.beginPath(); ctx.rect(padL, padT, pw, Math.max(0, y50 - padT)); ctx.clip();
        areaPath(); ctx.fillStyle = cUp; ctx.globalAlpha = 0.16; ctx.fill();
        ctx.restore();
        ctx.save();
        ctx.beginPath(); ctx.rect(padL, y50, pw, Math.max(0, padT + ph - y50)); ctx.clip();
        areaPath(); ctx.fillStyle = cDown; ctx.globalAlpha = 0.16; ctx.fill();
        ctx.restore();
      });
    }

    // 曲线：阴谱镜像淡绿细线（可关）+ 阳谱主线；圆角连接减少毛刺感
    function dline(arr, color, width, alpha) {
      ctx.strokeStyle = color; ctx.lineWidth = width; ctx.globalAlpha = alpha;
      ctx.lineJoin = 'round'; ctx.lineCap = 'round';
      ctx.beginPath();
      var started = false;
      for (var i3 = 0; i3 < n; i3++) {
        var v = arr[i3];
        if (v == null || !isFinite(v)) { started = false; continue; }
        var px2 = X(i3), py2 = Y(v);
        if (!started) { ctx.moveTo(px2, py2); started = true; } else ctx.lineTo(px2, py2);
      }
      ctx.stroke(); ctx.globalAlpha = 1;
    }
    if (S.disp.mirror) dline(ds.yip, cDown, 1, 0.45);
    dline(ds.yap, cUp, 1.8, 1);

    // 放大到较少 bar 时补点，便于读数
    if (n <= 90) {
      ctx.fillStyle = cUp;
      for (var i4 = 0; i4 < n; i4++) {
        var dv = ds.yap[i4];
        if (dv == null || !isFinite(dv)) continue;
        ctx.beginPath(); ctx.arc(X(i4), Y(dv), 2.2, 0, Math.PI * 2); ctx.fill();
      }
      if (S.disp.mirror) {
        ctx.fillStyle = cDown; ctx.globalAlpha = 0.5;
        for (var i5 = 0; i5 < n; i5++) {
          var mv = ds.yip[i5];
          if (mv == null || !isFinite(mv)) continue;
          ctx.beginPath(); ctx.arc(X(i5), Y(mv), 1.6, 0, Math.PI * 2); ctx.fill();
        }
        ctx.globalAlpha = 1;
      }
    }

    // 金银手指事件标记：边缘三角 + 曲线落点，不再画整幅竖线
    if (S.disp.marks) {
      for (var j = 0; j < n; j++) {
        var bb = bars[j];
        if (!bb.jsz && !bb.ysz) continue;
        var ex = X(j);
        var isJ = !!bb.jsz;
        var mcol = isJ ? cAccent : '#c0c0c0';
        ctx.fillStyle = mcol;
        ctx.beginPath();
        if (isJ) { // 底部上三角
          var by = padT + ph - 2;
          ctx.moveTo(ex, by - 7); ctx.lineTo(ex - 4, by); ctx.lineTo(ex + 4, by);
        } else { // 顶部下三角（色带下方）
          var ty = padT + 7;
          ctx.moveTo(ex, ty + 7); ctx.lineTo(ex - 4, ty); ctx.lineTo(ex + 4, ty);
        }
        ctx.closePath(); ctx.fill();
        var sv = ds.yap[j];
        if (sv != null && isFinite(sv)) {
          ctx.beginPath(); ctx.arc(ex, Y(sv), 3, 0, Math.PI * 2);
          ctx.fillStyle = mcol; ctx.fill();
          ctx.strokeStyle = c.panel; ctx.lineWidth = 1; ctx.stroke();
        }
      }
    }

    // 极值区标签（曲线之上，带半透明底保证可读）
    zoneLabels(ctx, g, Y, c);

    // 边框
    ctx.strokeStyle = cLine; ctx.lineWidth = 1; ctx.strokeRect(padL, padT, pw, ph);
    if (S.hover >= 0 && S.hover < n) crosshair(S.hover);
  }

  function crosshair(idx) {
    var cv = document.getElementById('yy-cv');
    var host = document.getElementById('yy-chart');
    if (!cv || !host) return;
    var n = S.bars.length; if (!n) return;
    var g = geom(host.clientWidth, 420);
    var px = g.padL + (idx + 0.5) / n * g.pw;
    var ctx = cv.getContext('2d');
    ctx.save(); ctx.strokeStyle = '#ffffff'; ctx.globalAlpha = 0.5; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(px, g.padT); ctx.lineTo(px, g.padT + g.ph); ctx.stroke(); ctx.restore();
  }

  // ---------- 导航条绘制 ----------
  function drawNav() {
    var cv = document.getElementById('yy-nav');
    var host = document.getElementById('yy-navhost');
    if (!cv || !host || !S.data) return;
    var bars = full();
    var n = bars.length;
    var dpr = window.devicePixelRatio || 1;
    var W = host.clientWidth, H = 64;
    if (W < 10 || !n) return;
    cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + 'px'; cv.style.height = H + 'px';
    var ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    var g = navGeom(W);
    function X(i) { return g.padL + (i + 0.5) / n * g.pw; }
    function Y(v) { return g.padT + g.ph - (v / 100) * g.ph; }
    var c = cssVars();
    var sm = S.disp.smooth ? smoothFull(S.disp.smoothWin) : null;
    function nv(i, key) { return sm ? sm[key][i] : bars[i][key]; }
    ensureView();
    var x0 = g.padL + S.view.a / n * g.pw;
    var x1 = g.padL + S.view.b / n * g.pw;

    // yap 面积渐变（按连续段填充）
    var grad = ctx.createLinearGradient(0, g.padT, 0, g.padT + g.ph);
    grad.addColorStop(0, c.up + '59');
    grad.addColorStop(1, c.up + '00');
    ctx.fillStyle = grad;
    var seg = [];
    function flush() {
      if (seg.length < 2) { seg = []; return; }
      ctx.beginPath();
      ctx.moveTo(seg[0][0], g.padT + g.ph);
      seg.forEach(function (p) { ctx.lineTo(p[0], p[1]); });
      ctx.lineTo(seg[seg.length - 1][0], g.padT + g.ph);
      ctx.closePath(); ctx.fill();
      seg = [];
    }
    for (var i = 0; i < n; i++) {
      var v = nv(i, 'yap');
      if (v == null || !isFinite(v)) { flush(); continue; }
      seg.push([X(i), Y(v)]);
    }
    flush();

    function nline(key, color, alpha) {
      ctx.strokeStyle = color; ctx.globalAlpha = alpha; ctx.lineWidth = 1; ctx.beginPath();
      var started = false;
      for (var i = 0; i < n; i++) {
        var v = nv(i, key);
        if (v == null || !isFinite(v)) { started = false; continue; }
        var px = X(i), py = Y(v);
        if (!started) { ctx.moveTo(px, py); started = true; } else ctx.lineTo(px, py);
      }
      ctx.stroke(); ctx.globalAlpha = 1;
    }
    nline('yip', c.down, 0.5);
    nline('yap', c.up, 0.85);

    // 选区外压暗
    ctx.fillStyle = 'rgba(8,8,8,0.62)';
    ctx.fillRect(g.padL, g.padT, Math.max(0, x0 - g.padL), g.ph);
    ctx.fillRect(x1, g.padT, Math.max(0, g.padL + g.pw - x1), g.ph);

    // 选区窗（描边发光）
    ctx.save();
    ctx.fillStyle = c.accent; ctx.globalAlpha = 0.10;
    ctx.fillRect(x0, g.padT, x1 - x0, g.ph);
    ctx.globalAlpha = 1;
    ctx.shadowColor = c.accent; ctx.shadowBlur = 6;
    ctx.strokeStyle = c.accent; ctx.lineWidth = 1.2;
    ctx.strokeRect(x0, g.padT, x1 - x0, g.ph);
    ctx.restore();

    // 极值区边带：画在压暗/选区之上，保证全历史缩略里依然可见（alpha 提高）
    zoneBands(ctx, g, Y, c, 0.20);

    // 左右拖柄
    [x0, x1].forEach(function (hx) {
      ctx.fillStyle = c.accent;
      ctx.fillRect(hx - 3, g.padT, 6, g.ph);
      ctx.strokeStyle = 'rgba(20,20,20,0.8)'; ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(hx - 1, g.padT + g.ph / 2 - 5); ctx.lineTo(hx - 1, g.padT + g.ph / 2 + 5);
      ctx.moveTo(hx + 1, g.padT + g.ph / 2 - 5); ctx.lineTo(hx + 1, g.padT + g.ph / 2 + 5);
      ctx.stroke();
    });

    // 首尾日期
    ctx.font = '10px "Microsoft YaHei",sans-serif';
    ctx.fillStyle = c.muted;
    ctx.textAlign = 'left'; ctx.fillText(bars[0].date, g.padL, H - 5);
    ctx.textAlign = 'right'; ctx.fillText(bars[n - 1].date, g.padL + g.pw, H - 5);

    ctx.strokeStyle = c.line; ctx.lineWidth = 1;
    ctx.strokeRect(g.padL, g.padT, g.pw, g.ph);
  }

  // ---------- 主图交互 ----------
  function bindCanvas() {
    var cv = document.getElementById('yy-cv');
    var tip = document.getElementById('yy-tip');
    var host = document.getElementById('yy-chart');
    if (!cv || !host) return;
    function g() { return geom(host.clientWidth, 420); }
    function local(e) { var r = cv.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }
    function idxAt(mx) {
      var n = S.bars.length; if (!n) return -1;
      var gg = g();
      var i = Math.floor((mx - gg.padL) / gg.pw * n);
      return Math.max(0, Math.min(n - 1, i));
    }
    function capture(e) { try { cv.setPointerCapture(e.pointerId); } catch (err) { /* 合成事件无捕获 */ } }

    cv.addEventListener('wheel', function (e) {
      if (!S.data) return;
      e.preventDefault();
      var p = local(e), gg = g();
      var t = Math.max(0, Math.min(1, (p.x - gg.padL) / gg.pw));
      zoomBy(e.deltaY > 0 ? 1.25 : 1 / 1.25, t);
    }, { passive: false });

    cv.addEventListener('pointerdown', function (e) {
      if (!S.data) return;
      ensureView();
      capture(e);
      var p = local(e);
      S.pointers[e.pointerId] = p;
      var ids = Object.keys(S.pointers);
      if (ids.length === 2) {
        var p1 = S.pointers[ids[0]], p2 = S.pointers[ids[1]];
        var gg = g();
        var mid = (p1.x + p2.x) / 2;
        var span = S.view.b - S.view.a;
        S.drag = null;
        S.pinch = {
          d0: Math.max(1, Math.abs(p1.x - p2.x)),
          span0: span,
          t0: S.view.a + Math.max(0, Math.min(1, (mid - gg.padL) / gg.pw)) * span
        };
        if (tip) tip.style.display = 'none';
      } else if (ids.length === 1) {
        S.pinch = null;
        S.drag = { x0: p.x, a0: S.view.a, b0: S.view.b };
        cv.style.cursor = 'grabbing';
        if (tip) tip.style.display = 'none';
      }
    });

    cv.addEventListener('pointermove', function (e) {
      if (!S.data) return;
      var p = local(e);
      if (S.pointers[e.pointerId]) S.pointers[e.pointerId] = p;
      var gg = g();
      if (S.pinch && Object.keys(S.pointers).length === 2) {
        var ids = Object.keys(S.pointers);
        var p1 = S.pointers[ids[0]], p2 = S.pointers[ids[1]];
        var d = Math.max(1, Math.abs(p1.x - p2.x));
        var ns = S.pinch.span0 * S.pinch.d0 / d;
        var mid = (p1.x + p2.x) / 2;
        var t = Math.max(0, Math.min(1, (mid - gg.padL) / gg.pw));
        setView(S.pinch.t0 - t * ns, S.pinch.t0 + (1 - t) * ns);
        return;
      }
      if (S.drag) {
        var span = S.drag.b0 - S.drag.a0;
        var dIdx = -(p.x - S.drag.x0) / gg.pw * span;
        setView(S.drag.a0 + dIdx, S.drag.b0 + dIdx);
        return;
      }
      var idx = idxAt(p.x);
      if (idx !== S.hover) { S.hover = idx; drawChart(); }
      if (idx >= 0 && tip) {
        var b = S.bars[idx];
        var sig = b.jsz ? '<span style="color:var(--accent)">金手指▲ 偏多</span>' :
          (b.ysz ? '<span style="color:#c0c0c0">银手指▼ 偏空</span>' : '—');
        var reg = b.jszqj ? '金手指区间' : (b.yszqj ? '银手指区间' : '—');
        var zone = (S.disp.zones && b.yap != null) ?
          (b.yap <= 10 ? '<br><span style="color:var(--down)">恐慌区 ≤10：只观察、不抄底</span>' :
            (b.yap >= 90 ? '<br><span style="color:var(--up)">饱和区 ≥90：不追高</span>' : '')) : '';
        tip.style.display = 'block';
        tip.innerHTML = '<b>' + esc(b.date) + '</b><br>' +
          '创新高 <span class="up">' + b.qscxh + '</span> 家 · 创新低 <span class="down">' + b.qscxl + '</span> 家<br>' +
          '阳谱 yap <span class="up">' + num(b.yap) + '%</span> · 阴谱 yip <span class="down">' + num(b.yip) + '%</span><br>' +
          '信号 ' + sig + ' · 区间 ' + esc(reg) + zone +
          (S.disp.smooth ? '<br><span class="dim">曲线为 ' + S.disp.smoothWin + ' 日均平滑（仅显示）；以上为原始值</span>' : '');
        var tx = p.x + 14, ty = p.y + 14;
        var th = 96 + (S.disp.smooth ? 22 : 0) + (zone ? 22 : 0);
        if (tx + 210 > host.clientWidth) tx = p.x - 220;
        if (ty + th > 420) ty = p.y - th - 4;
        tip.style.left = tx + 'px'; tip.style.top = ty + 'px';
        cv.style.cursor = 'crosshair';
      } else if (tip) { tip.style.display = 'none'; }
    });

    function endPointer(e) {
      delete S.pointers[e.pointerId];
      var ids = Object.keys(S.pointers);
      if (ids.length === 1) {
        var p = S.pointers[ids[0]];
        S.pinch = null;
        S.drag = { x0: p.x, a0: S.view.a, b0: S.view.b };
      } else if (ids.length === 0) {
        S.pinch = null; S.drag = null;
        cv.style.cursor = 'crosshair';
      }
    }
    cv.addEventListener('pointerup', endPointer);
    cv.addEventListener('pointercancel', endPointer);
    cv.addEventListener('pointerleave', function () {
      if (S.drag || S.pinch) return;
      if (tip) tip.style.display = 'none';
      if (S.hover !== -1) { S.hover = -1; drawChart(); }
    });
    cv.addEventListener('dblclick', function () {
      var p = presetView(S.range);
      setView(p.a, p.b, true);
    });
  }

  // ---------- 导航条交互 ----------
  function bindNav() {
    var cv = document.getElementById('yy-nav');
    var host = document.getElementById('yy-navhost');
    if (!cv || !host) return;
    function ng() { return navGeom(host.clientWidth); }
    function local(e) { var r = cv.getBoundingClientRect(); return e.clientX - r.left; }
    function idxAt(mx) {
      var n = full().length; if (!n) return 0;
      var g = ng();
      return Math.max(0, Math.min(n, (mx - g.padL) / g.pw * n));
    }
    function selX() {
      var g = ng(), n = full().length;
      ensureView();
      return { x0: g.padL + S.view.a / n * g.pw, x1: g.padL + S.view.b / n * g.pw };
    }
    function hit(mx) {
      var s = selX();
      if (Math.abs(mx - s.x0) <= 6) return 'l';
      if (Math.abs(mx - s.x1) <= 6) return 'r';
      if (mx > s.x0 && mx < s.x1) return 'move';
      return 'new';
    }
    function capture(e) { try { cv.setPointerCapture(e.pointerId); } catch (err) { /* 合成事件无捕获 */ } }

    cv.addEventListener('pointerdown', function (e) {
      if (!S.data) return;
      ensureView();
      capture(e);
      var mx = local(e);
      var mode = hit(mx);
      S.navDrag = { mode: mode, x0: mx, a0: S.view.a, b0: S.view.b, anchor: idxAt(mx), moved: false };
      cv.style.cursor = mode === 'move' ? 'grabbing' : (mode === 'new' ? 'crosshair' : 'ew-resize');
    });
    cv.addEventListener('pointermove', function (e) {
      if (!S.data) return;
      var mx = local(e);
      if (!S.navDrag) {
        var m = hit(mx);
        cv.style.cursor = m === 'move' ? 'grab' : (m === 'new' ? 'crosshair' : 'ew-resize');
        return;
      }
      var nd = S.navDrag;
      if (Math.abs(mx - nd.x0) > 2) nd.moved = true;
      var n = full().length;
      if (nd.mode === 'move') {
        var g = ng();
        var dIdx = (mx - nd.x0) / g.pw * n;
        setView(nd.a0 + dIdx, nd.b0 + dIdx);
      } else if (nd.mode === 'l') {
        setView(Math.min(idxAt(mx), S.view.b - MIN_SPAN), S.view.b);
      } else if (nd.mode === 'r') {
        setView(S.view.a, Math.max(idxAt(mx), S.view.a + MIN_SPAN));
      } else if (nd.mode === 'new') {
        var cur = idxAt(mx);
        setView(Math.min(nd.anchor, cur), Math.max(nd.anchor, cur) + 1);
      }
    });
    function navUp() {
      if (!S.navDrag) return;
      var nd = S.navDrag;
      S.navDrag = null;
      cv.style.cursor = 'crosshair';
      if (nd.mode === 'new' && !nd.moved) {
        var span = S.view.b - S.view.a;
        setView(nd.anchor - span / 2, nd.anchor + span / 2, true);
      }
    }
    cv.addEventListener('pointerup', navUp);
    cv.addEventListener('pointercancel', navUp);
    cv.addEventListener('dblclick', function () { setView(0, full().length, true); });
  }

  function bindViewbar() {
    var zi = document.getElementById('yy-zoomin');
    var zo = document.getElementById('yy-zoomout');
    var rs = document.getElementById('yy-reset');
    var fu = document.getElementById('yy-full');
    if (zi) zi.onclick = function () { zoomBy(1 / 1.5, 0.5); };
    if (zo) zo.onclick = function () { zoomBy(1.5, 0.5); };
    if (rs) rs.onclick = function () { var p = presetView(S.range); setView(p.a, p.b, true); };
    if (fu) fu.onclick = function () { setView(0, full().length, true); };
  }

  // ---------- 显示控制（常显，全部即时生效，不重算、不重置视窗） ----------
  function displayControlsHtml() {
    function tg(id, label, on, title) {
      return '<button class="btn' + (on ? ' on' : '') + '" id="' + id + '" title="' + title + '">' + label + '</button>';
    }
    var h = '<div class="kbar" style="margin-bottom:6px">';
    h += '<span class="dim">显示</span>';
    h += tg('yy-d-smooth', '平滑', S.disp.smooth, '居中均线平滑，仅影响绘图；读数/信号仍为原始值');
    h += '<select id="yy-d-smoothWin" class="kinput" style="width:92px"' + (S.disp.smooth ? '' : ' disabled') + ' title="平滑窗口（交易日）">' +
      [3, 5, 8, 13].map(function (w) {
        return '<option value="' + w + '"' + (S.disp.smoothWin === w ? ' selected' : '') + '>' + w + ' 日均</option>';
      }).join('') + '</select>';
    h += tg('yy-d-area', '面积', S.disp.area, 'yap 与 50% 之间的面积填充：上方红/下方绿');
    h += tg('yy-d-mirror', '阴谱镜像', S.disp.mirror, '淡绿细线显示 yip 镜像曲线');
    h += tg('yy-d-regime', '区间色带', S.disp.regime, '顶部细色带：红=金手指区间 / 绿=银手指区间');
    h += tg('yy-d-marks', '信号标记', S.disp.marks, '金▲银▼ 边缘三角与曲线落点');
    h += tg('yy-d-grid', '网格', S.disp.grid, '横向/竖向网格线（刻度与 50% 虚线始终保留）');
    h += tg('yy-d-zones', '极值区', S.disp.zones, '上下边带：饱和区 yap≥90（红）/ 恐慌区 yap≤10（绿），含边界虚线与标签');
    h += '<button class="btn" id="yy-d-export" title="导出当前主图+导航条为 PNG（含标题与口径标注）">⤓ 导出PNG</button>';
    h += '</div>';
    return h;
  }

  function bindDisplay() {
    [['yy-d-smooth', 'smooth'], ['yy-d-area', 'area'], ['yy-d-mirror', 'mirror'],
     ['yy-d-regime', 'regime'], ['yy-d-marks', 'marks'], ['yy-d-grid', 'grid'], ['yy-d-zones', 'zones']].forEach(function (p) {
      var el = document.getElementById(p[0]);
      if (!el) return;
      el.onclick = function () {
        S.disp[p[1]] = !S.disp[p[1]];
        el.classList.toggle('on', S.disp[p[1]]);
        if (p[1] === 'smooth') {
          var sw = document.getElementById('yy-d-smoothWin');
          if (sw) sw.disabled = !S.disp.smooth;
        }
        drawChart(); drawNav();
      };
    });
    var sw = document.getElementById('yy-d-smoothWin');
    if (sw) sw.onchange = function () {
      S.disp.smoothWin = parseInt(sw.value, 10) || 5;
      S.smoothCache = null;
      drawChart(); drawNav();
    };
    var ex = document.getElementById('yy-d-export');
    if (ex) ex.onclick = exportPNG;
  }

  function exportPNG() {
    var cv = document.getElementById('yy-cv');
    var nav = document.getElementById('yy-nav');
    if (!cv || !nav || !S.data) return;
    // 导出前清掉悬停十字线，避免把交互态烤进图片
    S.hover = -1;
    drawChart();
    var dpr = window.devicePixelRatio || 1;
    var W = cv.width / dpr, H = 420, NH = 64;
    var head = 46, gap = 8, foot = 26;
    var out = document.createElement('canvas');
    out.width = Math.round(W * dpr); out.height = Math.round((head + H + gap + NH + foot) * dpr);
    var ctx = out.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = '#141414'; ctx.fillRect(0, 0, W, head + H + gap + NH + foot);
    var c = cssVars();
    ctx.textAlign = 'left';
    ctx.font = 'bold 14px "Microsoft YaHei",sans-serif'; ctx.fillStyle = c.text;
    ctx.fillText('阴阳谱核心 · 本地日线口径 · 窗口 ' + S.data.window + ' 日 · ' + (S.data.data_date || ''), 12, 20);
    ctx.font = '11px "Microsoft YaHei",sans-serif'; ctx.fillStyle = c.muted;
    var bars = visible();
    var vlabel = bars.length ? bars[0].date + ' → ' + bars[bars.length - 1].date + ' · ' + bars.length + ' 交易日' : '';
    var smoothNote = S.disp.smooth ? ' · 显示平滑 ' + S.disp.smoothWin + ' 日均（读数/信号为原始值）' : ' · 原始曲线';
    ctx.fillText(vlabel + smoothNote, 12, 38);
    ctx.drawImage(cv, 0, head, W, H);
    ctx.drawImage(nav, 0, head + H + gap, W, NH);
    ctx.fillStyle = c.muted; ctx.font = '10px "Microsoft YaHei",sans-serif';
    ctx.fillText('全A股 · 不复权 · 新高/新低家数占比 · 金▲偏多 银▼偏空 · 顶部色带=区间' + (S.disp.zones ? ' · 边带=饱和/恐慌区' : ''), 12, head + H + gap + NH + 17);
    var a = document.createElement('a');
    a.download = 'yinyangpu_' + String(S.data.data_date || 'latest').replace(/-/g, '') + '.png';
    a.href = out.toDataURL('image/png');
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
  }

  // ---------- 加载 ----------
  function readParams() {
    var w = document.getElementById('yy-window'); if (w) S.window = parseInt(w.value, 10) || 100;
    var r = document.getElementById('yy-range'); if (r) S.range = parseInt(r.value, 10) || 0;
  }

  function start() {
    readParams();
    setProg({ percent: 0, done: 0, total: 0, elapsed_seconds: 0, running: true });
    post('/yinyangpu/start', { window: S.window }).then(function (d) {
      if (!d.ok) { setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: d.error || '启动失败' }, true); return; }
      poll();
    });
  }

  function poll() {
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      py('/yinyangpu/progress').then(function (p) {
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
    py('/yinyangpu/results').then(function (d) {
      if (!d.ok) {
        // 首次使用尚无缓存：保持空态提示，不当作错误
        if (d.error && d.error.indexOf('暂无结果') >= 0) { S.err = null; S.data = null; render(); return; }
        S.err = d.error || '读取结果失败'; render(); return;
      }
      S.err = null; S.data = d; S.hover = -1; S.view = null; S.smoothCache = null;
      render();
      autoRefreshIfStale(d);
    });
  }

  // 结果落后于底层日线（日更后没重算过）时，打开页面自动追平一次；只试一次，避免失败后死循环
  function autoRefreshIfStale(d) {
    if (!d || !d.stale) { S.autoTried = false; return; }
    if (S.autoTried) return;
    S.autoTried = true;
    if (d.window) {
      S.window = d.window;
      var sel = document.getElementById('yy-window');
      if (sel && sel.value !== String(d.window)) sel.value = String(d.window);
    }
    start();
  }

  // 落后的交易日数：按自然日差折算，仅用于提示，不参与计算
  function staleGap(series, d) {
    var n = (series || []).length;
    if (!d || !d.data_date || !d.latest_date || !n) return 0;
    var a = Date.parse(d.data_date), b = Date.parse(d.latest_date);
    if (isNaN(a) || isNaN(b) || b <= a) return 0;
    return Math.max(1, Math.round((b - a) / 86400000 * 5 / 7));
  }

  function restore() {
    py('/yinyangpu/progress').then(function (p) {
      if (!p.ok) return;
      if (p.running) { setProg(p, false); poll(); return; }
      if (p.error) { setProg(p, true); return; }
      setProg(p, false);
      // 不依赖 total：进程重启后 total=0，但磁盘缓存仍应恢复
      if (!S.data) fetchResults();
    });
  }

  function refreshParams() {
    var box = document.getElementById('yy-params');
    if (!box) return;
    box.innerHTML = paramsHtml();
    bindParams();
  }

  function bindParams() {
    var w = document.getElementById('yy-window');
    if (w) w.onchange = function () { S.window = parseInt(w.value, 10) || 100; };
    var r = document.getElementById('yy-range');
    if (r) r.onchange = function () {
      S.range = parseInt(r.value, 10) || 0;
      if (S.data) { var p = presetView(S.range); setView(p.a, p.b, true); }
    };
  }

  function bind() {
    refreshParams();
    document.getElementById('yy-start').onclick = start;
    window.addEventListener('resize', onResize);
  }
  function onResize() {
    if (S.data && document.getElementById('yy-cv')) { drawChart(); drawNav(); }
  }

  window.pageYinyangpu = function () {
    document.getElementById('main').innerHTML = shell();
    bind();
    render();
    if (S.meta) { refreshParams(); restore(); }
    else {
      py('/yinyangpu/meta').then(function (d) {
        if (d.ok) {
          S.meta = d;
          if (d.default_window) S.window = d.default_window;
        }
        refreshParams();
        restore();
      });
    }
  };

  window.disposeYinyangpu = function () {
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
    if (S.viewTimer) { clearTimeout(S.viewTimer); S.viewTimer = null; }
    S.drag = null; S.pinch = null; S.pointers = {}; S.navDrag = null;
    window.removeEventListener('resize', onResize);
  };
})();
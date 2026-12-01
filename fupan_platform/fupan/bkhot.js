// 复盘平台 · 板块热度（东财资金流按板块成分聚合）
// 后端 /py/bkhot/*（同步聚合，无轮询）。口径由后端 meta 下发，前端原样标注「推断」。
// 资金流=东财全市场个股主力净流入（超大单+大单，非L2 BBD）；板块成分=同花顺概念/行业板块。
(function () {
  'use strict';

  var S = {
    period: 'day',
    sort: 'main_net',
    includeBroad: false,
    includeMeta: false,
    meta: null,
    rank: null,
    detail: null,
    block: null,
    view: 'rank',
    showCharts: true,
    err: null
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

  function sgn(v) {
    var n = Number(v);
    if (isNaN(n) || n === 0) return '';
    return n > 0 ? 'up' : 'down';
  }

  function py(path) {
    return fetch('/py' + path).then(function (r) {
      return r.text().then(function (t) {
        var d;
        try { d = JSON.parse(t); } catch (e) {
          d = { ok: false, error: '返回不是 JSON（HTTP ' + r.status + '）：' + t.slice(0, 120) };
        }
        if (d && d.ok === undefined) d.ok = r.ok;
        if (!r.ok && !d.error) d.error = 'HTTP ' + r.status;
        return d;
      });
    }, function (e) { return { ok: false, error: '请求失败：' + e.message }; });
  }

  function periodName(p) {
    var list = (S.meta && S.meta.periods) || [];
    for (var i = 0; i < list.length; i++) if (list[i].id === p) return list[i].name;
    return p;
  }

  // ---------- 骨架 ----------
  function shell() {
    var h = '<div class="page">';
    h += '<div class="card" style="margin-bottom:10px"><h3>板块热度 ' +
      '<em>东财资金流按板块成分聚合（估算口径）</em></h3>';
    h += '<div id="bh-ctrl"></div>';
    h += '<div class="dim" id="bh-status" style="margin-top:6px"></div>';
    h += '</div>';
    h += '<div id="bh-body"></div>';
    h += '<div id="bh-caliber"></div>';
    h += '</div>';
    return h;
  }

  function ctrlHtml() {
    if (!S.meta) return '<div class="dim">加载中…</div>';
    var h = '<div class="kbar">';
    h += '<span class="dim">周期</span>';
    S.meta.periods.forEach(function (p) {
      h += '<button class="btn' + (S.period === p.id ? ' on' : '') + '" data-period="' + esc(p.id) + '">' + esc(p.name) + '</button>';
    });
    h += '<span class="ksep"></span><span class="dim">排序</span>';
    S.meta.sorts.forEach(function (s) {
      h += '<button class="btn' + (S.sort === s.id ? ' on' : '') + '" data-sort="' + esc(s.id) + '">' + esc(s.name) + '</button>';
    });
    h += '<span class="ksep"></span>';
    h += '<label class="btn' + (S.includeBroad ? ' on' : '') + '" style="cursor:pointer" title="成分股≥' +
      esc(S.meta.broad_min) + ' 的宽基/全市场板块（全A/融资融券/沪深300等）">' +
      '<input type="checkbox" id="bh-broad"' + (S.includeBroad ? ' checked' : '') +
      ' style="vertical-align:middle;margin-right:4px">含宽基板块</label>';
    h += '<label class="btn' + (S.includeMeta ? ' on' : '') + '" style="cursor:pointer" title="统计/指数/事件类伪板块（预增/昨日/前十/成份股/百元/高ROE/创历史新高/股东户数/涨停/龙虎/回购增持等）">' +
      '<input type="checkbox" id="bh-meta"' + (S.includeMeta ? ' checked' : '') +
      ' style="vertical-align:middle;margin-right:4px">含统计/指数</label>';
    h += '<span class="ksep"></span><button class="btn' + (S.showCharts ? ' on' : '') +
      '" data-charts="1">图形:' + (S.showCharts ? '开' : '关') + '</button>';
    if (S.view === 'detail') {
      h += '<span class="ksep"></span><button class="btn" id="bh-back">← 返回板块列表</button>';
    }
    h += '</div>';
    return h;
  }

  function statusText() {
    if (!S.meta) return '';
    var t = '快照 ' + esc(S.meta.date || '—') + '（下载于 ' + esc(S.meta.fetched_at || '—') + '）　' +
      '板块 ' + S.meta.sector_count + ' · 个股 ' + S.meta.stock_count;
    if (S.period !== 'day') t += '　·　5/10日主力净流入与涨跌幅为真实区间求和；成交额按个股净占比还原（极小净占比个股略去）';
    return t;
  }

  // ---------- 图形视图（自绘，无第三方库） ----------
  // 涨跌幅→颜色：红涨绿跌，|pct| 越大越饱和（5% 封顶）
  function heatColor(p) {
    var v = Number(p);
    if (isNaN(v)) return '#3a3f4a';
    var t = Math.min(Math.abs(v) / 5, 1);
    function mix(a, b) { return Math.round(a + (b - a) * t); }
    if (v > 0) return 'rgb(' + mix(70, 224) + ',' + mix(35, 64) + ',' + mix(40, 64) + ')';
    if (v < 0) return 'rgb(' + mix(35, 32) + ',' + mix(60, 160) + ',' + mix(45, 96) + ')';
    return '#3a3f4a';
  }

  // squarified treemap：在 W×H 内按 value 面积铺矩形，返回 {x,y,w,h,r}
  function layoutTreemap(items, W, H) {
    var total = 0;
    items.forEach(function (it) { total += it.v; });
    if (total <= 0) return [];
    var nodes = items.map(function (it) { return { r: it.r, a: it.v / total * W * H }; });
    var out = [];
    var rect = { x: 0, y: 0, w: W, h: H };
    var i = 0;
    while (i < nodes.length) {
      var rem = nodes.slice(i);
      var remTotal = 0;
      rem.forEach(function (n) { remTotal += n.a; });
      var scale = (rect.w * rect.h) / remTotal;
      var areas = rem.map(function (n) { return n.a * scale; });
      var side = Math.min(rect.w, rect.h);
      var worst = function (arr, sum) {
        var mx = -Infinity, mn = Infinity;
        arr.forEach(function (a) { if (a > mx) mx = a; if (a < mn) mn = a; });
        var s2 = sum * sum, d2 = side * side;
        return Math.max(d2 * mx / s2, s2 / (d2 * mn));
      };
      var row = [], rowSum = 0, best = Infinity, k = 0;
      while (k < areas.length) {
        var cand = row.concat([areas[k]]);
        var cs = rowSum + areas[k];
        var w = worst(cand, cs);
        if (row.length && w > best) break;
        row = cand; rowSum = cs; best = w; k++;
      }
      var thick = rowSum / side;
      var vert = rect.w >= rect.h; // 宽≥高时铺竖列（跨满高），否则铺横行（跨满宽）
      var off = 0;
      for (var j = 0; j < row.length; j++) {
        var len = row[j] / thick;
        if (vert) out.push({ r: rem[j].r, x: rect.x, y: rect.y + off, w: thick, h: len });
        else out.push({ r: rem[j].r, x: rect.x + off, y: rect.y, w: len, h: thick });
        off += len;
      }
      if (vert) rect = { x: rect.x + thick, y: rect.y, w: rect.w - thick, h: rect.h };
      else rect = { x: rect.x, y: rect.y + thick, w: rect.w, h: rect.h - thick };
      i += row.length;
    }
    return out;
  }

  function treemapHtml(rows) {
    var items = rows.filter(function (r) { return Number(r.amount_yi) > 0; })
      .slice().sort(function (a, b) { return Number(b.amount_yi) - Number(a.amount_yi); }).slice(0, 48);
    var rects = layoutTreemap(items.map(function (r) { return { v: Number(r.amount_yi), r: r }; }), 100, 100);
    var h = '<div style="position:relative;height:400px;background:#12151c;border:1px solid #232833;overflow:hidden">';
    rects.forEach(function (n) {
      var r = n.r;
      var showName = n.w >= 9 && n.h >= 7;
      var showPct = n.w >= 9 && n.h >= 11;
      h += '<div class="bh-block" data-b="' + esc(r.name) + '" title="' + esc(r.name) +
        '　涨跌' + num(r.pct) + '%　主力' + num(r.main_net_yi) + '亿　净占比' + num(r.main_pct) +
        '%　成交' + num(r.amount_yi) + '亿" style="position:absolute;left:' + n.x.toFixed(3) +
        '%;top:' + n.y.toFixed(3) + '%;width:' + n.w.toFixed(3) + '%;height:' + n.h.toFixed(3) +
        '%;background:' + heatColor(r.pct) + ';border:1px solid #0d1017;box-sizing:border-box;cursor:pointer;' +
        'overflow:hidden;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:2px">' +
        (showName ? '<span style="font-size:11px;color:#fff;text-shadow:0 1px 2px rgba(0,0,0,.6);max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(r.name) + '</span>' : '') +
        (showPct ? '<span style="font-size:11px;color:#fff;opacity:.9">' + num(r.pct) + '%</span>' : '') +
        '</div>';
    });
    h += '</div>';
    return h;
  }

  function barHtml(rows) {
    var sorted = rows.slice().sort(function (a, b) { return Number(b.main_net_yi) - Number(a.main_net_yi); });
    var top = sorted.slice(0, 10);
    var bot = sorted.slice(-10).reverse();
    var list = top.concat(bot.filter(function (r) { return top.indexOf(r) < 0; }));
    var max = 1e-9;
    list.forEach(function (r) { max = Math.max(max, Math.abs(Number(r.main_net_yi) || 0)); });
    var h = '<div style="display:flex;flex-direction:column;gap:3px">';
    list.forEach(function (r) {
      var v = Number(r.main_net_yi) || 0;
      var w = Math.abs(v) / max * 100;
      var col = v > 0 ? '#e04545' : (v < 0 ? '#22a06b' : '#5a6070');
      h += '<div class="bh-block" data-b="' + esc(r.name) + '" title="' + esc(r.name) +
        '　主力' + num(r.main_net_yi) + '亿　涨跌' + num(r.pct) + '%" style="display:flex;align-items:center;gap:6px;cursor:pointer;height:20px">' +
        '<span style="flex:0 0 110px;font-size:11px;color:#cfd6e4;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-align:right">' + esc(r.name) + '</span>' +
        '<span style="flex:1;position:relative;height:12px;background:#1a1f29">' +
        '<span style="position:absolute;left:0;top:0;bottom:0;width:' + w.toFixed(2) + '%;background:' + col + '"></span></span>' +
        '<span style="flex:0 0 64px;font-size:11px;color:' + col + ';text-align:right">' + num(r.main_net_yi) + '</span>' +
        '</div>';
    });
    h += '</div>';
    return h;
  }

  function chartsHtml(rows) {
    var h = '<div class="card" style="margin-bottom:10px"><h3>图形视图 ' +
      '<em>热力矩形树图（面积=成交额·颜色=涨跌幅）＋ 主力净流入柱状图（红入绿出）· 点击钻取个股</em></h3>';
    h += '<div style="display:flex;gap:12px;flex-wrap:wrap">';
    h += '<div style="flex:3;min-width:320px">' + treemapHtml(rows) + '</div>';
    h += '<div style="flex:2;min-width:280px">' + barHtml(rows) + '</div>';
    h += '</div></div>';
    return h;
  }

  // ---------- 板块排名 ----------
  function rankHtml() {
    var d = S.rank;
    if (S.err) return '<div class="card"><div class="empty">' + esc(S.err) + '</div></div>';
    if (!d) return '<div class="card"><div class="empty">加载中…</div></div>';
    var rows = d.items || [];
    var h = '<div class="card"><h3>板块热度排名 · ' + esc(periodName(S.period)) +
      ' <em>按' + esc(sortName(S.sort)) + '降序　显示 ' + rows.length + ' / ' + d.total_sectors +
      ' 个板块（' + (S.includeBroad ? '含' : '不含') + '宽基·' + (S.includeMeta ? '含' : '不含') + '统计/指数）</em></h3>';
    if (!rows.length) {
      h += '<div class="empty">无数据</div></div>';
      return h;
    }
    if (S.showCharts) h += chartsHtml(rows);
    h += '<table><thead><tr><th>#</th><th>板块</th><th>成分(匹配/总)</th>' +
      '<th>主力净流入(亿)</th><th>涨跌幅%</th><th>净占比%</th><th>成交额(亿)</th>' +
      '<th>涨/跌/平</th><th>领涨股</th></tr></thead><tbody>';
    rows.forEach(function (r, i) {
      h += '<tr>' +
        '<td class="dim">' + (i + 1) + '</td>' +
        '<td style="text-align:left"><a class="klink bh-block" data-b="' + esc(r.name) + '">' + esc(r.name) + '</a>' +
        (r.broad ? ' <span class="pill">宽基</span>' : '') +
        (r.meta ? ' <span class="pill">统计</span>' : '') + '</td>' +
        '<td class="dim">' + r.n + '/' + r.n_total + '</td>' +
        '<td class="' + sgn(r.main_net_yi) + '">' + num(r.main_net_yi) + '</td>' +
        '<td class="' + sgn(r.pct) + '">' + num(r.pct) + '</td>' +
        '<td class="' + sgn(r.main_pct) + '">' + num(r.main_pct) + '</td>' +
        '<td class="dim">' + num(r.amount_yi) + '</td>' +
        '<td class="dim"><span class="up">' + r.up + '</span>/<span class="down">' + r.down + '</span>/' + r.flat + '</td>' +
        '<td style="text-align:left"><a class="klink bh-lead" data-c="' + esc(r.lead_code) + '" data-b="' + esc(r.name) + '">' +
        esc(r.lead_name || r.lead_code || '—') + '</a> <span class="' + sgn(r.lead_pct) + '">' + num(r.lead_pct) + '</span></td>' +
        '</tr>';
    });
    h += '</tbody></table></div>';
    return h;
  }

  function sortName(s) {
    var list = (S.meta && S.meta.sorts) || [];
    for (var i = 0; i < list.length; i++) if (list[i].id === s) return list[i].name;
    return s;
  }

  // ---------- 板块内个股热度 ----------
  function detailHtml() {
    var d = S.detail;
    if (S.err) return '<div class="card"><div class="empty">' + esc(S.err) + '</div></div>';
    if (!d) return '<div class="card"><div class="empty">加载中…</div></div>';
    var rows = d.items || [];
    var h = '<div class="card"><h3>' + esc(d.block) + ' · 个股热度 · ' + esc(periodName(S.period)) +
      ' <em>按' + esc(sortName(S.sort)) + '降序　匹配 ' + d.n_matched + '/' + d.n_total +
      ' 只　显示 ' + rows.length + ' 只</em></h3>';
    if (!rows.length) {
      h += '<div class="empty">该板块无匹配资金流的成分股</div></div>';
      return h;
    }
    h += '<table><thead><tr><th>#</th><th>代码</th><th>名称</th><th>现价</th><th>涨跌幅%</th>' +
      '<th>主力净流入(亿)</th><th>净占比%</th><th>超大单(亿)</th><th>大单(亿)</th><th>中单(亿)</th><th>小单(亿)</th>' +
      '</tr></thead><tbody>';
    rows.forEach(function (r, i) {
      h += '<tr>' +
        '<td class="dim">' + (i + 1) + '</td>' +
        '<td style="text-align:left"><a class="klink bh-stock" data-c="' + esc(r.code) + '">' + esc(r.code) + '</a></td>' +
        '<td style="text-align:left"><a class="klink bh-stock" data-c="' + esc(r.code) + '">' + esc(r.name) + '</a></td>' +
        '<td>' + num(r.close) + '</td>' +
        '<td class="' + sgn(r.pct) + '">' + num(r.pct) + '</td>' +
        '<td class="' + sgn(r.main_net_yi) + '">' + num(r.main_net_yi, 3) + '</td>' +
        '<td class="' + sgn(r.main_pct) + '">' + num(r.main_pct) + '</td>' +
        '<td class="' + sgn(r.super_yi) + '">' + num(r.super_yi, 3) + '</td>' +
        '<td class="' + sgn(r.large_yi) + '">' + num(r.large_yi, 3) + '</td>' +
        '<td class="' + sgn(r.mid_yi) + '">' + num(r.mid_yi, 3) + '</td>' +
        '<td class="' + sgn(r.small_yi) + '">' + num(r.small_yi, 3) + '</td>' +
        '</tr>';
    });
    h += '</tbody></table></div>';
    return h;
  }

  function caliberHtml() {
    if (!S.meta) return '';
    return '<div class="card" style="margin-top:10px"><h3>口径说明 <em>估算口径</em></h3>' +
      '<div class="dim">' + esc(S.meta.note || '') + '</div></div>';
  }

  // ---------- 渲染 ----------
  function render() {
    var ctrl = document.getElementById('bh-ctrl');
    var body = document.getElementById('bh-body');
    var cal = document.getElementById('bh-caliber');
    var st = document.getElementById('bh-status');
    if (ctrl) ctrl.innerHTML = ctrlHtml();
    if (st) st.innerHTML = statusText();
    if (body) body.innerHTML = S.view === 'detail' ? detailHtml() : rankHtml();
    if (cal) cal.innerHTML = caliberHtml();
    bind();
  }

  function bind() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-period]'), function (b) {
      b.onclick = function () { S.period = b.dataset.period; reload(); };
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-sort]'), function (b) {
      b.onclick = function () { S.sort = b.dataset.sort; reload(); };
    });
    var cg = document.querySelector('[data-charts]');
    if (cg) cg.onclick = function () { S.showCharts = !S.showCharts; render(); };
    var bb = document.getElementById('bh-broad');
    if (bb) bb.onchange = function () { S.includeBroad = bb.checked; if (S.view === 'rank') loadRank(); else render(); };
    var bm = document.getElementById('bh-meta');
    if (bm) bm.onchange = function () { S.includeMeta = bm.checked; if (S.view === 'rank') loadRank(); else render(); };
    var back = document.getElementById('bh-back');
    if (back) back.onclick = function () { S.view = 'rank'; S.block = null; S.detail = null; S.err = null; render(); };

    var body = document.getElementById('bh-body');
    if (body) body.onclick = function (e) {
      var blk = e.target.closest('.bh-block');
      if (blk) { openDetail(blk.dataset.b); return; }
      var lead = e.target.closest('.bh-lead');
      if (lead) { jumpChart(lead.dataset.c, lead.dataset.b, null); return; }
      var stk = e.target.closest('.bh-stock');
      if (stk) { jumpChart(stk.dataset.c, S.block, S.detail); return; }
    };
  }

  // ---------- 数据 ----------
  function reload() {
    if (S.view === 'detail' && S.block) loadDetail(S.block);
    else loadRank();
  }

  function loadRank() {
    S.err = null;
    py('/bkhot/rank?period=' + encodeURIComponent(S.period) + '&sort=' + encodeURIComponent(S.sort) +
      '&limit=150&include_broad=' + (S.includeBroad ? '1' : '0') +
      '&include_meta=' + (S.includeMeta ? '1' : '0')).then(function (d) {
      if (!d.ok) { S.err = d.error || '加载板块排名失败'; S.rank = null; render(); return; }
      S.rank = d; render();
    });
  }

  function openDetail(block) {
    S.view = 'detail';
    S.block = block;
    loadDetail(block);
  }

  function loadDetail(block) {
    S.err = null;
    S.detail = null;
    render();
    py('/bkhot/detail?block=' + encodeURIComponent(block) + '&period=' + encodeURIComponent(S.period) +
      '&sort=' + encodeURIComponent(S.sort) + '&limit=500').then(function (d) {
      if (!d.ok) { S.err = d.error || '加载板块个股失败'; render(); return; }
      S.detail = d; render();
    });
  }

  // ---------- K线导航（navCtx 协议） ----------
  function jumpChart(code, block, detail) {
    if (!code) return;
    var codes, label;
    if (detail && detail.items && detail.items.length) {
      codes = detail.items.map(function (r) { return { code: r.code, name: r.name || '' }; });
      label = '板块热度·' + (block || '');
    } else {
      codes = [{ code: code, name: '' }];
      label = '板块热度·' + (block || '');
    }
    var idx = codes.findIndex(function (s) { return s.code === code; });
    sessionStorage.setItem('chartNavCtx', JSON.stringify({
      source: 'bkhot', label: label, codes: codes, index: idx >= 0 ? idx : 0
    }));
    sessionStorage.setItem('chartCode', code);
    location.hash = '#/chart';
  }

  // ---------- 入口 ----------
  window.pageBkhot = function () {
    document.getElementById('main').innerHTML = shell();
    render();
    if (S.meta) {
      reload();
    } else {
      py('/bkhot/meta').then(function (d) {
        if (d.ok) S.meta = d;
        else S.err = d.error || '元信息加载失败';
        render();
        if (d.ok) reload();
      });
    }
  };

  window.disposeBkhot = function () {
    var body = document.getElementById('bh-body');
    if (body) body.onclick = null;
  };
})();
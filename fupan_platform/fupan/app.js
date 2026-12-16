// 复盘平台 · 前端框架
(function () {
  'use strict';

  var NAV = [
    { grp: '总览', items: [
      { id: 'home', name: '今日概览' },
      { id: 'limitup', name: '涨停池', tag: '新' },
      { id: 'sectors', name: '板块排行' },
      { id: 'bkhot', name: '板块热度', tag: '新' }
    ]},
    { grp: '选股', items: [
      { id: 'autosel', name: '每日自动选股', tag: '新' },
      { id: 'stock', name: '个股分析', tag: '新' },
      { id: 'xuangu', name: '策略选股', tag: '已通' },
      { id: 'techsel', name: '技术选股', tag: '新' },
      { id: 'northsel', name: '北向选股', tag: '新' },
      { id: 'pattern', name: '形态选股', tag: '新' },
      { id: 'alert', name: '预警中心', tag: '新' },
      { id: 'lists', name: '股票列表', tag: '已通' },
      { id: 'watch', name: '自选股' }
    ]},
    { grp: '行情', items: [
      { id: 'chart', name: 'K 线看盘', tag: '已通' },
      { id: 'starsky', name: '星空图', tag: '新' },
      { id: 'yinyangpu', name: '阴阳谱', tag: '新' },
      { id: 'rt', name: '实时日线合成' },
      { id: 'spirit', name: '短线精灵', tag: '新' }
    ]},
    { grp: '运维', items: [
      { id: 'dailyjob', name: '每日更新', tag: '新' },
      { id: 'serverctl', name: '服务控制', tag: '新' },
      { id: 'aiconfig', name: 'AI 配置', tag: '新' }
    ]}
  ];

  var sideEl = document.getElementById('side');
  var mainEl = document.getElementById('main');
  var metalEl = document.getElementById('metal');
  var meta = null;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  // ---------- 导航渲染 ----------
  function renderNav(active) {
    var h = '';
    NAV.forEach(function (g) {
      h += '<div class="grp"><h4>' + esc(g.grp) + '</h4>';
      g.items.forEach(function (it) {
        h += '<div class="nav' + (it.id === active ? ' on' : '') + '" data-id="' + it.id + '">' +
          '<i class="dot"></i><span>' + esc(it.name) + '</span>' +
          (it.tag ? '<em class="tag">' + esc(it.tag) + '</em>' : '') +
          '</div>';
      });
      h += '</div>';
    });
    sideEl.innerHTML = h;
  }

  sideEl.addEventListener('click', function (e) {
    var n = e.target.closest('.nav');
    if (!n) return;
    location.hash = '#/' + n.dataset.id;
  });

  // ---------- 顶栏元信息 ----------
  function renderMeta() {
    if (!meta) { metalEl.innerHTML = '<span>数据加载失败</span>'; return; }
    var s = meta.sectors;
    metalEl.innerHTML =
      '<span>股票 <b>' + meta.stocks + '</b></span>' +
      '<span>板块 <b>' + (s ? s.count : 0) + '</b></span>' +
      '<span>板块日期 <b>' + (s ? s.date : '-') + '</b></span>';
  }

  // ---------- 首页 ----------
  function pageHome() {
    mainEl.innerHTML = '<div class="page"><div class="empty">加载中…</div></div>';
    Promise.all([
      fetch('/api/sectors?sort=chg20&limit=10').then(function (r) { return r.json(); }),
      fetch('/api/sectors?sort=chg20&order=asc&limit=10').then(function (r) { return r.json(); })
    ]).then(function (res) {
      var up = res[0], dn = res[1];
      var h = '<div class="page">';

      h += '<div class="row" style="margin-bottom:10px">';
      h += '<div class="card" style="flex:1;min-width:260px"><h3>数据状态</h3><div class="kv">' +
        '<div>股票<b>' + (meta ? meta.stocks : 0) + '</b></div>' +
        '<div>板块<b>' + (meta && meta.sectors ? meta.sectors.count : 0) + '</b></div>' +
        '<div>板块日期<b>' + (meta && meta.sectors ? meta.sectors.date : '-') + '</b></div>' +
        '</div></div>';
      h += '</div>';

      h += '<div class="row">';
      h += '<div class="card" style="flex:1;min-width:380px">';
      h += '<h3>板块 20日涨幅 TOP10 <em>' + esc(up.date || '') + '</em></h3>';
      h += tableSectors(up.rows, false);
      h += '</div>';

      h += '<div class="card" style="flex:1;min-width:380px">';
      h += '<h3>板块 20日跌幅 TOP10 <em>' + esc(dn.date || '') + '</em></h3>';
      h += tableSectors(dn.rows, true);
      h += '</div>';
      h += '</div>';

      h += '</div>';
      mainEl.innerHTML = h;
    }).catch(function (e) {
      mainEl.innerHTML = '<div class="page"><div class="empty">加载失败：' + esc(e.message) + '</div></div>';
    });
  }

  function tableSectors(rows, asc) {
    if (!rows || !rows.length) return '<div class="empty">无数据</div>';
    var h = '<table><thead><tr>' +
      '<th>板块</th><th>涨幅%</th><th>20日%</th><th>60日%</th><th>位置120</th>' +
      '</tr></thead><tbody>';
    rows.forEach(function (s) {
      var pc = s.pct > 0 ? 'up' : (s.pct < 0 ? 'down' : '');
      var c20 = s.chg20 > 0 ? 'up' : (s.chg20 < 0 ? 'down' : '');
      var c60 = s.chg60 > 0 ? 'up' : (s.chg60 < 0 ? 'down' : '');
      h += '<tr>' +
        '<td>' + esc(s.name) + '</td>' +
        '<td class="' + pc + '">' + fmt(s.pct) + '</td>' +
        '<td class="' + c20 + '">' + fmt(s.chg20) + '</td>' +
        '<td class="' + c60 + '">' + fmt(s.chg60) + '</td>' +
        '<td class="dim">' + fmt(s.pos120, 1) + '</td>' +
        '</tr>';
    });
    return h + '</tbody></table>';
  }

  function fmt(v, d) {
    if (v === null || v === undefined) return '—';
    return Number(v).toFixed(d === undefined ? 2 : d);
  }

  // ---------- 涨停池 ----------
  var limitTab = 'up';
  var limitData = null;

  function pageLimitup() {
    if (limitData) { renderLimitup(); return; }
    mainEl.innerHTML = '<div class="page"><div class="empty">计算中…</div></div>';
    fetch('/api/limitup').then(function (r) { return r.json(); }).then(function (d) {
      if (!d.ok) { mainEl.innerHTML = '<div class="page"><div class="empty">' + esc(d.error || '加载失败') + '</div></div>'; return; }
      limitData = d;
      renderLimitup();
    }).catch(function (e) {
      mainEl.innerHTML = '<div class="page"><div class="empty">' + esc(e.message) + '</div></div>';
    });
  }

  function renderLimitup() {
    var d = limitData;
    var h = '<div class="page">';

    // 统计卡
    h += '<div class="row" style="margin-bottom:10px">';
    h += '<div class="card" style="flex:1;min-width:200px"><h3>涨停 <em>' + esc(d.date) + '</em></h3>' +
      '<div class="kv"><div>涨停<b class="up">' + d.stats.upCount + '</b></div>' +
      '<div>跌停<b class="down">' + d.stats.downCount + '</b></div>' +
      '<div>炸板<b>' + d.stats.brokenCount + '</b></div></div></div>';

    // 连板梯队
    h += '<div class="card" style="flex:1;min-width:280px"><h3>连板梯队</h3><div class="kv">';
    (d.ladder || []).forEach(function (x) {
      h += '<div>' + x.boards + '板<b>' + x.count + '</b></div>';
    });
    h += '</div></div>';
    h += '</div>';

    // Tab
    h += '<div class="card"><h3>';
    [['up', '涨停池 ', d.stats.upCount], ['broken', '炸板 ', d.stats.brokenCount], ['down', '跌停池 ', d.stats.downCount]].forEach(function (t) {
      h += '<button class="btn' + (limitTab === t[0] ? ' on' : '') + '" data-tab="' + t[0] + '" style="margin-right:4px">' + t[1] + '(' + t[2] + ')</button>';
    });
    h += '</h3>';

    var rows = d[limitTab] || [];
    if (!rows.length) {
      h += '<div class="empty">无</div>';
    } else {
      h += '<table><thead><tr><th>#</th><th>代码</th><th>名称</th>';
      if (limitTab === 'up') h += '<th>连板</th>';
      h += '<th>涨幅%</th><th>现价</th><th>昨收</th></tr></thead><tbody>';
      rows.forEach(function (s, i) {
        h += '<tr>' +
          '<td class="dim">' + (i + 1) + '</td>' +
          '<td><a class="klink" data-c="' + esc(s.code) + '">' + esc(s.code) + '</a></td>' +
          '<td><a class="klink" data-c="' + esc(s.code) + '">' + esc(s.name) + '</a></td>' +
          (limitTab === 'up' ? '<td class="' + (s.boards >= 3 ? 'up' : '') + '">' + s.boards + '</td>' : '') +
          '<td class="' + cls(s.pct) + '">' + fmt(s.pct) + '</td>' +
          '<td>' + fmt(s.close) + '</td>' +
          '<td class="dim">' + fmt(s.prev) + '</td>' +
          '</tr>';
      });
      h += '</tbody></table>';
    }
    h += '</div></div>';
    mainEl.innerHTML = h;

    Array.prototype.forEach.call(mainEl.querySelectorAll('[data-tab]'), function (b) {
      b.onclick = function () { limitTab = b.dataset.tab; renderLimitup(); };
    });
    mainEl.onclick = function (e) {
      var a = e.target.closest('.klink');
      if (!a) return;
      var code = a.dataset.c;
      var rows = limitData[limitTab] || [];
      var codes = rows.map(function (s) { return { code: s.code, name: s.name || '' }; });
      var idx = codes.findIndex(function (s) { return s.code === code; });
      var labels = { up: '涨停池', broken: '炸板池', down: '跌停池' };
      sessionStorage.setItem('chartNavCtx', JSON.stringify({ source: 'limitup', label: labels[limitTab] || '涨停池', codes: codes, index: idx >= 0 ? idx : 0 }));
      sessionStorage.setItem('chartCode', code);
      location.hash = '#/chart';
    };
  }

  // ---------- 板块排行 ----------
  var sectorSort = 'chg20';
  function pageSectors() {
    mainEl.innerHTML = '<div class="page"><div class="empty">加载中…</div></div>';
    fetch('/api/sectors?sort=' + sectorSort + '&limit=60').then(function (r) { return r.json(); }).then(function (d) {
      var h = '<div class="page">';
      h += '<div class="card" style="margin-bottom:10px">';
      h += '<h3>板块排行 <em>共 ' + d.total + ' 个 · ' + esc(d.date || '') + '</em></h3>';
      h += '<div style="margin-bottom:8px">';
      [['chg5', '5日'], ['chg20', '20日'], ['chg60', '60日'], ['pct', '当日']].forEach(function (k) {
        h += '<button class="btn' + (sectorSort === k[0] ? ' on' : '') + '" data-sort="' + k[0] + '">' + k[1] + '</button> ';
      });
      h += '</div>';
      h += '<table><thead><tr><th>#</th><th>板块</th><th>类型</th><th>收盘</th><th>涨幅%</th>' +
        '<th>5日%</th><th>20日%</th><th>60日%</th><th>位置20</th><th>位置60</th><th>位置120</th>' +
        '<th>距120高%</th><th>盘整天</th></tr></thead><tbody>';
      d.rows.forEach(function (s, i) {
        var kind = s.kind === 'concept' ? '概念' : (s.kind === 'sw' ? '申万' : '同花顺');
        h += '<tr>' +
          '<td class="dim">' + (i + 1) + '</td>' +
          '<td>' + esc(s.name) + '</td>' +
          '<td class="dim">' + kind + '</td>' +
          '<td>' + fmt(s.close) + '</td>' +
          '<td class="' + cls(s.pct) + '">' + fmt(s.pct) + '</td>' +
          '<td class="' + cls(s.chg5) + '">' + fmt(s.chg5) + '</td>' +
          '<td class="' + cls(s.chg20) + '">' + fmt(s.chg20) + '</td>' +
          '<td class="' + cls(s.chg60) + '">' + fmt(s.chg60) + '</td>' +
          '<td class="dim">' + fmt(s.pos20, 1) + '</td>' +
          '<td class="dim">' + fmt(s.pos60, 1) + '</td>' +
          '<td class="dim">' + fmt(s.pos120, 1) + '</td>' +
          '<td class="' + cls(s.dd120) + '">' + fmt(s.dd120) + '</td>' +
          '<td class="dim">' + fmt(s.consol60, 0) + '</td>' +
          '</tr>';
      });
      h += '</tbody></table></div></div>';
      mainEl.innerHTML = h;

      Array.prototype.forEach.call(mainEl.querySelectorAll('[data-sort]'), function (b) {
        b.onclick = function () {
          sectorSort = b.dataset.sort;
          pageSectors();
        };
      });
    });
  }

  function cls(v) {
    if (v === null || v === undefined) return 'dim';
    return v > 0 ? 'up' : (v < 0 ? 'down' : '');
  }

  // ---------- iframe 模块 ----------
  function pageFrame(url, name) {
    mainEl.innerHTML = '<iframe src="' + url + '" title="' + esc(name) + '"></iframe>';
  }

  // ---------- 占位 ----------
  function pageTodo(name, desc) {
    mainEl.innerHTML = '<div class="page"><div class="placeholder">' +
      '<b>' + esc(name) + '</b>' +
      '<div>' + esc(desc || '待接入') + '</div>' +
      '<div class="pill">Python 工具通过 /api/run 挂接</div>' +
      '</div></div>';
  }

  // ---------- 路由 ----------
  function route() {
    if (window.disposeChartPage) window.disposeChartPage();
    if (window.disposeRt) window.disposeRt();
    if (window.disposeTechsel) window.disposeTechsel();
    if (window.disposeNorthsel) window.disposeNorthsel();
    if (window.disposeStarsky) window.disposeStarsky();
    if (window.disposeYinyangpu) window.disposeYinyangpu();
    if (window.disposePattern) window.disposePattern();
    if (window.disposeAlert) window.disposeAlert();
    if (window.disposeSpirit) window.disposeSpirit();
    if (window.disposeBkhot) window.disposeBkhot();
    if (window.disposeAutosel) window.disposeAutosel();
    if (window.disposeStock) window.disposeStock();
    if (window.disposeDailyjob) window.disposeDailyjob();
    if (window.disposeServerctl) window.disposeServerctl();
    if (window.disposeAIConfig) window.disposeAIConfig();
    mainEl.onclick = null;
    var raw = (location.hash || '#/home').replace(/^#\//, '') || 'home';
    var qi = raw.indexOf('?');
    var id = qi >= 0 ? raw.slice(0, qi) : raw;
    var query = {};
    if (qi >= 0) {
      raw.slice(qi + 1).split('&').forEach(function (kv) {
        if (!kv) return;
        var i = kv.indexOf('=');
        var k = i >= 0 ? kv.slice(0, i) : kv;
        var v = i >= 0 ? kv.slice(i + 1) : '';
        try { query[decodeURIComponent(k)] = decodeURIComponent(v); } catch (e) { query[k] = v; }
      });
    }
    window.__routeQuery = query;
    if (['zhanfa', 'scan', 'rrg', 'zhouxian', 'research', 'feature', 'zhiting'].indexOf(id) !== -1) {
      location.replace('#/home');
      return;
    }
    renderNav(id);
    switch (id) {
      case 'home': pageHome(); break;
      case 'limitup': pageLimitup(); break;
      case 'sectors': pageSectors(); break;
      case 'bkhot': if (window.pageBkhot) window.pageBkhot(); else pageTodo('板块热度', '模块未加载'); break;
      case 'autosel': if (window.pageAutosel) window.pageAutosel(); else pageTodo('每日自动选股', '模块未加载'); break;
      case 'stock': if (window.pageStock) window.pageStock(query); else pageTodo('个股分析', '模块未加载'); break;
      case 'xuangu': pageFrame('/xuangu/', '策略选股'); break;
      case 'techsel': if (window.pageTechsel) window.pageTechsel(); else pageTodo('技术选股', '模块未加载'); break;
      case 'northsel': if (window.pageNorthsel) window.pageNorthsel(); else pageTodo('北向选股', '模块未加载'); break;
      case 'pattern': if (window.pagePattern) window.pagePattern(); else pageTodo('形态选股', '模块未加载'); break;
      case 'alert': if (window.pageAlert) window.pageAlert(); else pageTodo('预警中心', '模块未加载'); break;
      case 'lists': pageFrame('/xuangu/lists.html', '股票列表'); break;
      case 'watch': if (window.pageWatch) window.pageWatch(); else pageTodo('自选股', '模块未加载'); break;
      case 'chart': if (window.pageChart) window.pageChart(); else pageTodo('K 线看盘', '模块未加载'); break;
      case 'starsky': if (window.pageStarsky) window.pageStarsky(); else pageTodo('星空图', '模块未加载'); break;
      case 'yinyangpu': if (window.pageYinyangpu) window.pageYinyangpu(); else pageTodo('阴阳谱', '模块未加载'); break;
      // 旧链接兼容：三个行情页已合并到 K 线看盘
      case 'kline': if (window.pageChart) window.pageChart(); else pageTodo('K 线看盘', '模块未加载'); break;
      case 'min': if (window.pageChart) window.pageChart(); else pageTodo('K 线看盘', '模块未加载'); break;
      case 'rt': if (window.pageRt) window.pageRt(); else pageTodo('实时日线合成', '模块未加载'); break;
      case 'spirit': if (window.pageSpirit) window.pageSpirit(); else pageTodo('短线精灵', '模块未加载'); break;
      case 'dailyjob': if (window.pageDailyjob) window.pageDailyjob(); else pageTodo('每日更新', '模块未加载'); break;
            case 'serverctl': if (window.pageServerctl) window.pageServerctl(); else pageTodo('服务控制', '模块未加载'); break;
      case 'aiconfig': if (window.pageAIConfig) window.pageAIConfig(); else pageTodo('AI 配置', '模块未加载'); break;
      default: pageTodo(id, '未实现的模块');
    }
  }

  window.addEventListener('hashchange', route);

  // ---------- 启动 ----------
  document.getElementById('clock').textContent = new Date().toLocaleString('zh-CN');
  fetch('/api/meta').then(function (r) { return r.json(); }).then(function (d) {
    meta = d;
    renderMeta();
    route();
  }).catch(function () {
    metalEl.innerHTML = '<span>API 不可用</span>';
    route();
  });
})();

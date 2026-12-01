// 复盘平台 · 自选股
// 数据存 localStorage（与 /xuangu/ 同源，策略选股页点「加自选」会写这里）。
(function () {
  'use strict';

  var KEY = 'fupan_watchlist';

  function load() {
    try {
      var raw = localStorage.getItem(KEY);
      return raw ? JSON.parse(raw) : [];
    } catch (e) {
      return [];
    }
  }

  function save(list) {
    try {
      localStorage.setItem(KEY, JSON.stringify(list));
    } catch (e) { /* 隐私模式下忽略 */ }
  }

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function openKline(code) {
    var list = load().sort(function (a, b) { return (b.at || 0) - (a.at || 0); });
    var codes = list.map(function (it) { return { code: it.code, name: it.name || '' }; });
    var idx = codes.findIndex(function (s) { return s.code === code; });
    sessionStorage.setItem('chartNavCtx', JSON.stringify({ source: 'watch', label: '自选股', codes: codes, index: idx >= 0 ? idx : 0 }));
    sessionStorage.setItem('chartCode', code);
    location.hash = '#/chart';
  }

  function render() {
    var main = document.getElementById('main');
    var list = load().sort(function (a, b) { return (b.at || 0) - (a.at || 0); });
    var h = '<div class="page"><div class="card">';
    h += '<h3>自选股 <em>共 ' + list.length + ' 只</em></h3>';
    if (!list.length) {
      h += '<div class="empty">还没有自选股。到「策略选股」的结果表里点「加自选」，会出现在这里。</div>';
    } else {
      h += '<table><thead><tr><th>#</th><th>代码</th><th>名称</th><th>加入时间</th><th>操作</th></tr></thead><tbody>';
      list.forEach(function (it, i) {
        h += '<tr>' +
          '<td class="dim">' + (i + 1) + '</td>' +
          '<td>' + esc(it.code) + '</td>' +
          '<td>' + esc(it.name) + '</td>' +
          '<td class="dim">' + esc(it.at ? new Date(it.at).toLocaleString('zh-CN') : '—') + '</td>' +
          '<td><a class="klink" data-c="' + esc(it.code) + '">看 K 线</a>　<a class="wdel" data-c="' + esc(it.code) + '">删除</a></td>' +
          '</tr>';
      });
      h += '</tbody></table>';
      h += '<div style="margin-top:8px"><button class="btn" id="wclear">清空自选</button></div>';
    }
    h += '</div></div>';
    main.innerHTML = h;

    main.onclick = function (e) {
      var k = e.target.closest('.klink');
      if (k) { openKline(k.dataset.c); return; }
      var d = e.target.closest('.wdel');
      if (d) {
        save(load().filter(function (x) { return x.code !== d.dataset.c; }));
        render();
        return;
      }
      if (e.target.id === 'wclear') {
        save([]);
        render();
      }
    };
  }

  window.pageWatch = render;
})();

// 策略选股页 · 「加入列表」工具条
// 列表的管理与五指标评分在独立页：/xuangu/lists.html（左侧导航「股票列表」）
(function () {
  'use strict';

  var API = '/api/lists';
  var LS_CUR = 'jrsds_cur_list';

  var CTX = null;
  var LISTS = [];
  var CUR = '';
  var BY_CODE = Object.create(null);
  var MSG = '';

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function api(method, body) {
    var opt = { method: method };
    if (body) {
      opt.headers = { 'Content-Type': 'application/json' };
      opt.body = JSON.stringify(body);
    }
    return fetch(API, opt).then(function (r) { return r.json(); });
  }

  function curList() {
    for (var i = 0; i < LISTS.length; i++) if (LISTS[i].name === CUR) return LISTS[i];
    return null;
  }

  function msg(t) {
    MSG = t || '';
    var e = document.getElementById('listMsg');
    if (e) e.textContent = MSG;
  }

  // ---------- 渲染工具条 ----------
  function renderBar() {
    var bar = document.getElementById('listBar');
    if (!bar) return;
    var h = '<span class="hint">加入列表</span>';
    h += '<select id="listSel">';
    if (!LISTS.length) h += '<option value="">（无列表）</option>';
    LISTS.forEach(function (l) {
      h += '<option value="' + esc(l.name) + '"' + (l.name === CUR ? ' selected' : '') + '>' +
        esc(l.name) + '（' + l.count + '）</option>';
    });
    h += '</select>';
    h += '<a class="rlink" id="listAll">全部加入</a>';
    h += '<a class="rlink" id="listNew">＋新建</a>';
    h += '<a class="rlink" id="listOpen">管理/评分</a>';
    h += '<span class="hint" id="listMsg">' + esc(MSG) + '</span>';
    bar.innerHTML = h;
  }

  // ---------- 加入 ----------
  function addCodes(codes, label) {
    var cur = curList();
    if (!cur) { msg('先点「＋新建」建一个列表'); return; }
    var have = Object.create(null);
    cur.items.forEach(function (it) { have[it.code] = 1; });
    var items = cur.items.slice();
    var added = 0;
    codes.forEach(function (c) {
      if (!/^\d{6}$/.test(c) || have[c]) return;
      have[c] = 1;
      var s = BY_CODE[c];
      items.push({ code: c, name: s ? s.name : '', at: Date.now() });
      added++;
    });
    if (!added) { msg('没有新股票（' + codes.length + ' 只都已在列表里）'); return; }
    api('POST', { op: 'save', name: cur.name, items: items }).then(function (d) {
      if (!d.ok) { msg('保存失败：' + d.error); return; }
      LISTS = d.lists || LISTS;
      renderBar();
      msg('已加入 ' + added + ' 只（' + label + '），共 ' + items.length + ' 只');
    }).catch(function (e) {
      msg('保存请求失败：' + e.message);
    });
  }

  // ---------- 事件 ----------
  function bind() {
    var bar = document.getElementById('listBar');
    if (!bar) return;

    bar.addEventListener('change', function (e) {
      if (e.target.id !== 'listSel') return;
      CUR = e.target.value;
      try { localStorage.setItem(LS_CUR, CUR); } catch (err) { /* 忽略 */ }
      msg('');
      renderBar();
    });

    bar.addEventListener('click', function (e) {
      var id = e.target.id;
      if (id === 'listAll') {
        var rows = (CTX && CTX.rows) ? CTX.rows() : [];
        if (!rows.length) { msg('当前没有选股结果'); return; }
        var cur = curList();
        if (!cur) { msg('先点「＋新建」建一个列表'); return; }
        if (rows.length > 200 && !window.confirm('当前命中 ' + rows.length + ' 只，全部加入「' + cur.name + '」？')) return;
        addCodes(rows.map(function (r) { return r.code; }), '当前结果');
        return;
      }
      if (id === 'listNew') {
        var name = (window.prompt('新建列表名称（中文/字母/数字/下划线）', '') || '').trim();
        if (!name) return;
        api('POST', { op: 'save', name: name, items: [] }).then(function (d) {
          if (!d.ok) { msg('新建失败：' + d.error); return; }
          LISTS = d.lists || LISTS;
          CUR = name;
          try { localStorage.setItem(LS_CUR, CUR); } catch (err) { /* 忽略 */ }
          renderBar();
          msg('已新建 ' + name);
        }).catch(function (err) { msg('请求失败：' + err.message); });
        return;
      }
      if (id === 'listOpen') {
        try {
          if (window.parent && window.parent !== window) {
            window.parent.location.hash = '#/lists';
          } else {
            window.open('/xuangu/lists.html', '_blank');
          }
        } catch (err) { /* 跨域忽略 */ }
      }
    });

    // 结果表每行的「＋列表」
    document.addEventListener('click', function (e) {
      var a = e.target.closest('.addlist');
      if (a) addCodes([a.dataset.c], '单只');
    });
  }

  function refresh() {
    api('GET').then(function (d) {
      if (!d.ok) { msg('列表服务不可用：' + d.error); renderBar(); return; }
      LISTS = d.lists || [];
      if (!curList() && LISTS.length) {
        var saved = '';
        try { saved = localStorage.getItem(LS_CUR) || ''; } catch (e) { saved = ''; }
        var hit = LISTS.filter(function (l) { return l.name === saved; })[0];
        CUR = hit ? hit.name : LISTS[0].name;
      }
      renderBar();
    }).catch(function (e) {
      msg('列表服务请求失败：' + e.message);
      renderBar();
    });
  }

  function init(ctx) {
    CTX = ctx || {};
    setSnapshot(CTX.snapshot || window.SNAPSHOT || { rows: [] });
    try { CUR = localStorage.getItem(LS_CUR) || ''; } catch (e) { CUR = ''; }
    bind();
    refresh();
  }

  // 切换截面日期后调用：只换 name 映射，不重绑事件
  function setSnapshot(snap) {
    BY_CODE = Object.create(null);
    (snap.rows || []).forEach(function (r) { BY_CODE[r.code] = r; });
  }

  window.JRSDS_LISTS = {
    init: init,
    setSnapshot: setSnapshot,
    addCode: function (code) { addCodes([code], '单只'); },
    reload: refresh
  };
})();

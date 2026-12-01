// 复盘平台 · 实时日线合成
// 数据：/py/rt/daily（清单）+ /py/rt/bars（最近 N 根，最后一根可能是盘中未收盘）
(function () {
  'use strict';

  var S = { items: null, code: '', data: null, chart: null, limit: 250, err: '' };
  var active = false;

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function num(v, d) {
    if (v === null || v === undefined) return '—';
    var n = Number(v);
    return isNaN(n) ? '—' : n.toFixed(d === undefined ? 2 : d);
  }

  function py(path) {
    return fetch('/py' + path).then(function (r) {
      return r.text().then(function (t) {
        var d;
        try { d = JSON.parse(t); } catch (e) {
          d = { ok: false, error: '返回不是 JSON（HTTP ' + r.status + '）：' + t.slice(0, 120) };
        }
        if (d && d.ok === undefined) d.ok = r.ok;
        return d;
      });
    }, function (e) { return { ok: false, error: '请求失败：' + e.message }; });
  }

  function shell() {
    var h = '<div class="page">';
    h += '<div class="split">';
    h += '<div class="split-main card"><h3 id="rt-title">实时日线合成 <em>选左侧股票</em></h3>' +
      '<div class="kbar" style="margin-bottom:6px">' +
      '<button class="btn" id="rt-prev" title="上一只 (PageUp)">上一只</button>' +
      '<button class="btn" id="rt-next" title="下一只 (PageDown)">下一只</button>' +
      '<span id="rt-pos" class="dim" style="margin-left:8px;font-size:12px"></span></div>' +
      '<div class="kchart" id="rt-chart" style="height:420px"></div>' +
      '<div class="klegend"><span><i class="kdot-up"></i>阳线</span><span><i class="kdot-down"></i>阴线</span>' +
      '<span id="rt-note" style="color:var(--muted)"></span></div></div>';
    h += '<div class="split-side card"><h3>合成清单 <em id="rt-count">—</em></h3>' +
      '<div id="rt-list" style="max-height:520px;overflow-y:auto"><div class="empty">加载中…</div></div></div>';
    h += '</div></div>';
    return h;
  }

  function renderList() {
    var box = document.getElementById('rt-list');
    var cnt = document.getElementById('rt-count');
    if (!box) return;
    var items = S.items || [];
    if (cnt) cnt.textContent = items.length + ' 只';
    if (!items.length) {
      box.innerHTML = '<div class="empty">' + esc(S.err || '没有 日线_实时 文件') + '</div>';
      return;
    }
    var h = '<table><thead><tr><th>代码</th><th>名称</th><th style="text-align:left">文件</th></tr></thead><tbody>';
    items.forEach(function (it) {
      h += '<tr data-code="' + esc(it.code) + '" style="cursor:pointer"' +
        (it.code === S.code ? ' class="on"' : '') + '>' +
        '<td>' + esc(it.code) + '</td><td>' + esc(it.name) + '</td>' +
        '<td class="dim" style="text-align:left">' + esc(it.file) + '</td></tr>';
    });
    h += '</tbody></table>';
    box.innerHTML = h;
    box.onclick = function (e) {
      var tr = e.target.closest('tr[data-code]');
      if (tr) selectCode(tr.dataset.code);
    };
  }

  function selectCode(code) {
    S.code = code;
    loadBars();
    var box = document.getElementById('rt-list');
    if (box) {
      Array.prototype.forEach.call(box.querySelectorAll('tr[data-code]'), function (r) {
        r.className = (r.dataset.code === S.code) ? 'on' : '';
      });
    }
    renderPos();
  }

  function renderPos() {
    var el = document.getElementById('rt-pos');
    if (!el) return;
    var items = S.items || [];
    if (!items.length) { el.textContent = ''; return; }
    var i = items.findIndex(function (it) { return it.code === S.code; });
    el.textContent = '合成清单 · ' + (i + 1) + '/' + items.length;
    el.title = '来源：合成清单（PageUp/PageDown 翻页）';
  }

  function stepStock(step) {
    var items = S.items || [];
    if (!items.length) return;
    var i = items.findIndex(function (it) { return it.code === S.code; });
    if (i < 0) i = 0;
    selectCode(items[(i + step + items.length) % items.length].code);
  }

  document.addEventListener('keydown', function (e) {
    if (!active) return;
    var tag = (e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (e.key === 'PageDown') { e.preventDefault(); stepStock(1); }
    else if (e.key === 'PageUp') { e.preventDefault(); stepStock(-1); }
  });

  function setTitle(d) {
    var title = document.getElementById('rt-title');
    if (!title || !d || !d.bars.length) return;
    title.innerHTML = esc(d.code) + ' ' + esc(d.name) +
      ' <em>' + esc(d.bars.length) + ' 根 · ' + esc(d.bars[0].date) + ' ~ ' +
      esc(d.bars[d.bars.length - 1].date) + ' · 不复权</em>';
  }

  function loadBars() {
    if (!S.code) return;
    var note = document.getElementById('rt-note');
    if (note) note.textContent = '读取中…';
    py('/rt/bars?code=' + encodeURIComponent(S.code) + '&limit=' + S.limit).then(function (d) {
      if (!d.ok) {
        if (note) note.textContent = d.error || '读取失败';
        return;
      }
      S.data = d;
      draw(d);
      setTitle(d);
      if (note) {
        note.textContent = (d.intraday ? '末根为盘中未收盘 K 线　' : '') +
          '合成，非交易所行情　' + (d.file || '');
      }
    });
  }

  function draw(d) {
    var host = document.getElementById('rt-chart');
    if (!host || !window.KChart) return;
    S.chart = KChart.render(host, {
      bars: d.bars,
      height: 420,
      panes: [
        { type: 'price', ratio: 0.74 },
        { type: 'volume', ratio: 0.26 }
      ],
      tip: function (i) {
        var b = d.bars[i];
        if (!b) return '';
        return '<b>' + b.date + '</b><br>开 ' + num(b.o, 2) + '　高 ' + num(b.h, 2) +
          '<br>低 ' + num(b.l, 2) + '　收 ' + num(b.c, 2) + '<br>量 ' + num(b.v, 0);
      }
    });
  }

  window.pageRt = function () {
    active = true;
    document.getElementById('main').innerHTML = shell();
    document.getElementById('rt-prev').onclick = function () { stepStock(-1); };
    document.getElementById('rt-next').onclick = function () { stepStock(1); };
    if (S.items) {
      renderList();
      renderPos();
      if (S.data) {
        draw(S.data);
        setTitle(S.data);
        var note = document.getElementById('rt-note');
        if (note) {
          note.textContent = (S.data.intraday ? '末根为盘中未收盘 K 线　' : '') +
            '合成，非交易所行情　' + (S.data.file || '');
        }
      } else if (S.code) {
        loadBars();
      }
      return;
    }
    py('/rt/daily').then(function (d) {
      if (d.ok) {
        S.items = d.items || [];
        if (S.items.length && !S.code) S.code = S.items[0].code;
      } else {
        S.items = [];
        S.err = d.error || '读取失败';
      }
      renderList();
      renderPos();
      if (S.code) loadBars();
    });
  };

  window.disposeRt = function () {
    active = false;
    if (S.chart && S.chart.destroy) S.chart.destroy();
    S.chart = null;
  };
})();

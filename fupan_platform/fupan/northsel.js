// 复盘平台 · 北向选股（陆股通18条规则的季度口径改造）
// 后端 /py/northsel/*。规则定义与口径由后端 meta 下发，前端原样展示。
(function () {
  'use strict';

  var S = {
    rule: 'netbuy_top',
    top: 10,
    codes: '',
    meta: null,
    data: null,
    err: null,
    timer: null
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

  function wan(v) {
    if (v === null || v === undefined) return '—';
    return num(Number(v) / 1e4, 1);
  }

  function py(path, opts) {
    return fetch('/py' + path, opts).then(function (r) {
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

  function post(path, obj) {
    return py(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(obj || {})
    });
  }

  function ruleById(id) {
    var list = (S.meta && S.meta.rules) || [];
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    return null;
  }

  // ---------- 骨架 ----------
  function shell() {
    var h = '<div class="page">';
    h += '<div class="card" style="margin-bottom:10px"><h3>北向选股 ' +
      '<em>陆股通18条 · 季度口径（2024-08-18 起日频断供）</em></h3>';
    h += '<div id="ns-params"></div>';
    h += '<div style="margin-top:8px;display:flex;align-items:center;gap:8px">' +
      '<button class="btn on" id="ns-start">开始选股</button>' +
      '<div class="prog" id="ns-prog" style="display:none"><div class="pbar"><i style="width:0"></i></div><span></span></div>' +
      '</div></div>';
    h += '<div id="ns-result"></div>';
    h += '</div>';
    return h;
  }

  function paramsHtml() {
    if (!S.meta) return '<div class="dim">规则加载中…</div>';
    var h = '<div style="margin-bottom:6px">';
    S.meta.rules.forEach(function (r) {
      var on = S.rule === r.id;
      h += '<label class="btn' + (on ? ' on' : '') + '" style="margin:0 4px 4px 0;cursor:pointer" title="' + esc(r.desc) + '">' +
        '<input type="radio" name="ns-rule" value="' + esc(r.id) + '"' + (on ? ' checked' : '') +
        ' style="vertical-align:middle;margin-right:4px">' + esc(r.name) + '</label>';
    });
    h += '</div>';
    var cur = ruleById(S.rule);
    if (cur) h += '<div class="dim" style="margin-bottom:6px">' + esc(cur.desc) + '</div>';
    h += '<div class="kbar">';
    if (cur && cur.kind === 'rank') {
      h += '<label>前 <input class="kinput ksmall" id="ns-top" value="' + esc(S.top) + '"> 名</label>';
    }
    h += '<label style="flex:1;display:flex;align-items:center;gap:5px">股票 <input class="kinput" id="ns-codes" style="flex:1;min-width:120px" value="' +
      esc(S.codes) + '" placeholder="留空 = 全部北向标的；也可填 000001,600519"></label>';
    h += '</div>';
    if (S.meta.data_dates && S.meta.data_dates.length === 2) {
      h += '<div class="dim" style="margin-top:6px">数据季末：' + esc(S.meta.data_dates[0]) +
        ' vs ' + esc(S.meta.data_dates[1]) + '（下载于 ' + esc(S.meta.fetched_at || '—') + '）</div>';
    }
    if (S.meta.unavailable && S.meta.unavailable.length) {
      h += '<div class="dim" style="margin-top:6px">断供未接入：' +
        S.meta.unavailable.map(function (u) { return esc(u.name) + '（' + esc(u.reason) + '）'; }).join('；') + '</div>';
    }
    return h;
  }

  function setProg(p, err) {
    var box = document.getElementById('ns-prog');
    var btn = document.getElementById('ns-start');
    if (btn) btn.disabled = !!(p && p.running);
    if (!box) return;
    if (!p) { box.style.display = 'none'; return; }
    box.style.display = 'flex';
    box.className = 'prog' + (err ? ' err' : '');
    box.querySelector('i').style.width = (p.percent || 0) + '%';
    box.querySelector('span').textContent =
      (p.running ? '选股中　' : '已完成　') + (p.percent || 0) + '%　' +
      (p.done || 0) + '/' + (p.total || 0) + '　已用 ' + (p.elapsed_seconds || 0) + 's';
    if (p.error) {
      box.className = 'prog err';
      box.querySelector('i').style.width = '100%';
      box.querySelector('span').textContent = p.error;
    }
  }

  // ---------- 结果 ----------
  function resultLabel() {
    var d = S.data;
    if (!d || !d.rule) return '北向选股';
    return '北向选股·' + d.rule.name;
  }

  function render() {
    var box = document.getElementById('ns-result');
    if (!box) return;
    var d = S.data;
    var h = '';
    if (S.err) {
      h += '<div class="card"><div class="empty">' + esc(S.err) + '</div></div>';
    } else if (!d) {
      h += '<div class="card"><div class="empty">暂无结果，点「开始选股」</div></div>';
    } else {
      var rows = d.results || [];
      var key = d.rule && d.rule.kind === 'rank' ? sortKey(d.rule.id) : null;
      h += '<div class="card"><h3>' + esc(resultLabel()) + ' <em>' +
        esc(d.scan_date || '') + ' ' + esc(d.scan_time || '') +
        '　命中 ' + (d.triggered_count !== undefined ? d.triggered_count : rows.length) +
        ' / ' + (d.total_stocks || rows.length) + '　耗时 ' +
        (d.elapsed_seconds !== undefined ? d.elapsed_seconds + 's' : '—') +
        '　季末 ' + esc((d.data_dates || []).join(' vs ')) + '</em></h3>';
      if (!rows.length) {
        h += '<div class="empty">没有命中</div>';
      } else {
        h += '<table><thead><tr><th>#</th><th>代码</th><th>名称</th><th>现价</th><th>当日涨幅%</th>' +
          '<th>上季持股(万股)</th><th>本季持股(万股)</th><th>增减幅%</th><th>占流通盘%(上季→本季)</th>' +
          '<th>增仓占流通盘%</th><th>净买入额(亿·推断)</th></tr></thead><tbody>';
        rows.forEach(function (r, i) {
          var link = '<a class="klink" data-c="' + esc(r.code) + '">' + esc(r.code) + '</a>';
          h += '<tr><td class="dim">' + (i + 1) + '</td><td>' + link + '</td>' +
            '<td><a class="klink" data-c="' + esc(r.code) + '">' + esc(r.name) + '</a></td>' +
            '<td>' + num(r.close) + '</td>' +
            '<td class="' + sgn(r.pct) + '">' + num(r.pct) + '</td>' +
            '<td class="dim">' + wan(r.vol_prev) + '</td>' +
            '<td class="dim">' + wan(r.vol_now) + '</td>' +
            '<td class="' + sgn(r.delta_pct) + (key === 'delta_pct' ? '"' : ' dim"') + '>' + num(r.delta_pct) + '</td>' +
            '<td class="dim">' + num(r.ratio_prev) + '→' + num(r.ratio_now) + '</td>' +
            '<td class="' + sgn(r.add_pct) + (key === 'add_pct' ? '"' : ' dim"') + '>' + num(r.add_pct) + '</td>' +
            '<td class="' + sgn(r.netbuy_yi) + (key === 'netbuy_yi' ? '"' : ' dim"') + '>' + num(r.netbuy_yi, 3) + '</td>' +
            '</tr>';
        });
        h += '</tbody></table>';
      }
      if (d.missing_codes && d.missing_codes.length) {
        h += '<div class="dim" style="margin-top:6px">缺本地数据（未参与）：' + esc(d.missing_codes.join(', ')) + '</div>';
      }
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
        source: 'northsel', label: resultLabel(), codes: codes, index: idx >= 0 ? idx : 0
      }));
      sessionStorage.setItem('chartCode', code);
      location.hash = '#/chart';
    };
  }

  function sortKey(ruleId) {
    if (ruleId === 'netbuy_top' || ruleId === 'netsell_top') return 'netbuy_yi';
    if (ruleId === 'add_top') return 'add_pct';
    if (ruleId === 'reduce_top') return 'delta_pct';
    return null;
  }

  function caliberCard(d) {
    var h = '<div class="card" style="margin-top:10px"><h3>口径说明</h3>';
    if (d.rule) {
      h += '<div style="margin-bottom:4px"><b>' + esc(d.rule.name) + '</b>　<span class="dim">' + esc(d.rule.desc) + '</span></div>';
    }
    h += '<div class="dim" style="margin-top:6px">' + esc((S.meta && S.meta.note) || '') + '</div>';
    return h + '</div>';
  }

  // ---------- 扫描 ----------
  function readParams() {
    var c = document.getElementById('ns-codes');
    if (c) S.codes = c.value.trim();
    var r = document.querySelector('input[name="ns-rule"]:checked');
    if (r) S.rule = r.value;
    var tp = document.getElementById('ns-top');
    if (tp) S.top = tp.value.trim();
  }

  function start() {
    readParams();
    var codes = S.codes ? S.codes.split(/[,，\s]+/).filter(Boolean) : [];
    var req = post('/northsel/start', { rule: S.rule, top: S.top, codes: codes });
    setProg({ percent: 0, done: 0, total: 0, elapsed_seconds: 0, running: true });
    req.then(function (d) {
      if (!d.ok) { setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: d.error || '启动失败' }, true); return; }
      poll();
    });
  }

  function poll() {
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      py('/northsel/progress').then(function (p) {
        if (!p.ok) { clearInterval(S.timer); S.timer = null; return; }
        setProg(p, false);
        if (!p.running) {
          clearInterval(S.timer);
          S.timer = null;
          if (p.error) return;
          fetchResults();
        }
      });
    }, 900);
  }

  function fetchResults() {
    py('/northsel/results').then(function (d) {
      if (!d.ok) { S.err = d.error || '读取结果失败'; render(); return; }
      S.err = null;
      S.data = d;
      render();
    });
  }

  function restore() {
    py('/northsel/progress').then(function (p) {
      if (!p.ok) return;
      if (p.running) { setProg(p, false); poll(); return; }
      if (p.error) { setProg(p, true); return; }
      if (p.total) {
        setProg(p, false);
        if (!S.data) fetchResults();
      }
    });
  }

  // ---------- 入口 ----------
  function refreshParams() {
    var box = document.getElementById('ns-params');
    if (!box) return;
    box.innerHTML = paramsHtml();
    bindParams();
  }

  function bindParams() {
    Array.prototype.forEach.call(document.querySelectorAll('input[name="ns-rule"]'), function (rb) {
      rb.onchange = function () {
        if (!rb.checked) return;
        S.rule = rb.value;
        refreshParams();
      };
    });
  }

  function bind() {
    refreshParams();
    document.getElementById('ns-start').onclick = start;
  }

  window.pageNorthsel = function () {
    document.getElementById('main').innerHTML = shell();
    bind();
    render();
    if (S.meta) {
      refreshParams();
      restore();
    } else {
      py('/northsel/meta').then(function (d) {
        if (d.ok) S.meta = d;
        refreshParams();
        restore();
      });
    }
  };

  window.disposeNorthsel = function () {
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
  };
})();
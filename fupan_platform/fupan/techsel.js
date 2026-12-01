// 复盘平台 · 技术选股（技术面条件库 + 一键选股 + 阶段排名）
// 后端 /py/techsel/*。条件定义与口径由后端 meta 下发，前端原样展示。
(function () {
  'use strict';

  var S = {
    mode: 'cond',          // cond=条件选股 rule=一键选股 rank=阶段排名
    conds: [],             // 条件选股：选中的条件 id
    match: 'all',          // all=全部命中 any=任一命中
    rule: 'ycs_duotou',    // 一键选股：单选
    codes: '',
    rankMetric: 'chg',
    rankPeriod: 5,
    rankTop: 50,
    meta: null,
    data: null,
    err: null,
    timer: null
  };

  var MODES = [['cond', '条件选股'], ['rule', '一键选股'], ['rank', '阶段排名']];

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

  function allConds() {
    var out = [];
    ((S.meta && S.meta.groups) || []).forEach(function (g) {
      g.conditions.forEach(function (c) { out.push(c); });
    });
    return out;
  }

  function condById(id) {
    var list = allConds();
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    return null;
  }

  // ---------- 骨架 ----------
  function shell() {
    var h = '<div class="page">';
    h += '<div class="card" style="margin-bottom:10px"><h3>';
    MODES.forEach(function (m) {
      h += '<button class="btn' + (S.mode === m[0] ? ' on' : '') + '" data-mode="' + m[0] +
        '" style="margin-right:4px">' + m[1] + '</button>';
    });
    h += '<em>技术面条件库 · 一键选股规则 · 阶段排名</em></h3>';
    h += '<div id="ts-params"></div>';
    h += '<div style="margin-top:8px;display:flex;align-items:center;gap:8px">' +
      '<button class="btn on" id="ts-start">开始选股</button>' +
      '<div class="prog" id="ts-prog" style="display:none"><div class="pbar"><i style="width:0"></i></div><span></span></div>' +
      '</div></div>';
    h += '<div id="ts-result"></div>';
    h += '</div>';
    return h;
  }

  function paramsHtml() {
    if (!S.meta) return '<div class="dim">条件库加载中…</div>';
    var h = '';
    if (S.mode === 'cond') {
      S.meta.groups.forEach(function (g) {
        if (g.group === '一键选股') return;
        h += '<div style="margin-bottom:6px"><span class="dim" style="display:inline-block;width:64px">' + esc(g.group) + '</span>';
        g.conditions.forEach(function (c) {
          var on = S.conds.indexOf(c.id) >= 0;
          h += '<label class="btn' + (on ? ' on' : '') + '" style="margin:0 4px 4px 0;cursor:pointer" title="' + esc(c.desc) + '">' +
            '<input type="checkbox" data-cond="' + esc(c.id) + '"' + (on ? ' checked' : '') +
            ' style="vertical-align:middle;margin-right:4px">' + esc(c.name) + '</label>';
        });
        h += '</div>';
      });
      h += '<div class="kbar" style="margin-top:6px">';
      h += '<label><input type="radio" name="ts-match" value="all"' + (S.match === 'all' ? ' checked' : '') + '> 全部命中</label>';
      h += '<label><input type="radio" name="ts-match" value="any"' + (S.match === 'any' ? ' checked' : '') + '> 任一命中</label>';
      h += codesInput();
      h += '</div>';
      h += unavailableNote();
    } else if (S.mode === 'rule') {
      var rules = [];
      S.meta.groups.forEach(function (g) { if (g.group === '一键选股') rules = g.conditions; });
      h += '<div style="margin-bottom:6px">';
      rules.forEach(function (c) {
        var on = S.rule === c.id;
        h += '<label class="btn' + (on ? ' on' : '') + '" style="margin:0 4px 4px 0;cursor:pointer" title="' + esc(c.desc) + '">' +
          '<input type="radio" name="ts-rule" value="' + esc(c.id) + '"' + (on ? ' checked' : '') +
          ' style="vertical-align:middle;margin-right:4px">' + esc(c.name) + '</label>';
      });
      h += '</div>';
      var cur = condById(S.rule);
      if (cur) h += '<div class="dim" style="margin-bottom:6px">' + esc(cur.desc) + '</div>';
      h += '<div class="kbar">' + codesInput() + '</div>';
      h += unavailableNote();
    } else {
      h += '<div class="kbar">';
      h += '<label>指标 <select id="ts-metric">' + S.meta.rank_metrics.map(function (m) {
        return '<option value="' + m.id + '"' + (S.rankMetric === m.id ? ' selected' : '') + '>' + esc(m.name) + '</option>';
      }).join('') + '</select></label>';
      h += '<label>周期 <select id="ts-period">' + S.meta.rank_periods.map(function (p) {
        return '<option value="' + p + '"' + (S.rankPeriod === p ? ' selected' : '') + '>' + p + '日</option>';
      }).join('') + '</select></label>';
      h += '<label>前 <input class="kinput ksmall" id="ts-top" value="' + esc(S.rankTop) + '"> 名</label>';
      h += codesInput();
      h += '</div>';
      h += '<div class="dim">口径：N日涨幅=(今收/N日前收-1)；N日换手=Σ(日成交量/最新流通股本)，缺流通股本数据的个股不参与换手排名。</div>';
    }
    return h;
  }

  function codesInput() {
    return '<label style="flex:1;display:flex;align-items:center;gap:5px">股票 <input class="kinput" id="ts-codes" style="flex:1;min-width:120px" value="' +
      esc(S.codes) + '" placeholder="留空 = 全市场；也可填 000001,600519"></label>';
  }

  function unavailableNote() {
    if (!S.meta || !S.meta.unavailable) return '';
    var h = '<div class="dim" style="margin-top:6px">未接入：';
    h += S.meta.unavailable.map(function (u) { return esc(u.name) + '（' + esc(u.reason) + '）'; }).join('；');
    return h + '</div>';
  }

  function setProg(p, err) {
    var box = document.getElementById('ts-prog');
    var btn = document.getElementById('ts-start');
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
    if (!d) return '技术选股';
    if (d.mode === 'rank') {
      var mn = { chg: '涨幅', chg_asc: '跌幅', turnover: '换手' }[d.rank.metric] || '';
      return '阶段排名·' + mn + d.rank.period + '日';
    }
    if (d.conditions && d.conditions.length === 1 && d.conditions[0].id.indexOf('ycs_') === 0) {
      return '一键选股·' + d.conditions[0].name;
    }
    return '条件选股·' + (d.conditions || []).length + '项';
  }

  function render() {
    var box = document.getElementById('ts-result');
    if (!box) return;
    var d = S.data;
    var h = '';
    if (S.err) {
      h += '<div class="card"><div class="empty">' + esc(S.err) + '</div></div>';
    } else if (!d) {
      h += '<div class="card"><div class="empty">暂无结果，点「开始选股」</div></div>';
    } else {
      var rows = d.results || [];
      var isRank = d.mode === 'rank';
      h += '<div class="card"><h3>' + esc(resultLabel()) + ' <em>' +
        esc(d.scan_date || '') + ' ' + esc(d.scan_time || '') +
        '　命中 ' + (d.triggered_count !== undefined ? d.triggered_count : rows.length) +
        ' / ' + (d.total_stocks || rows.length) + '　耗时 ' +
        (d.elapsed_seconds !== undefined ? d.elapsed_seconds + 's' : '—') +
        (isRank ? '' : '　' + (d.match === 'all' ? '全部命中' : '任一命中')) + '</em></h3>';
      if (!rows.length) {
        h += '<div class="empty">没有命中</div>';
      } else {
        h += '<table><thead><tr><th>#</th><th>代码</th><th>名称</th><th>现价</th><th>当日涨幅%</th>';
        if (isRank) {
          h += '<th>' + d.rank.period + '日涨幅%</th>';
          if (d.rank.metric === 'turnover') h += '<th>' + d.rank.period + '日换手%</th>';
        } else {
          h += '<th style="text-align:left">命中条件</th>';
        }
        h += '</tr></thead><tbody>';
        rows.forEach(function (r, i) {
          var link = '<a class="klink" data-c="' + esc(r.code) + '">' + esc(r.code) + '</a>';
          h += '<tr><td class="dim">' + (i + 1) + '</td><td>' + link + '</td>' +
            '<td><a class="klink" data-c="' + esc(r.code) + '">' + esc(r.name) + '</a></td>' +
            '<td>' + num(r.close) + '</td>' +
            '<td class="' + sgn(r.pct) + '">' + (r.pct === undefined ? '—' : num(r.pct)) + '</td>';
          if (isRank) {
            h += '<td class="' + sgn(r.chg) + '">' + num(r.chg) + '</td>';
            if (d.rank.metric === 'turnover') h += '<td class="dim">' + num(r.turnover) + '</td>';
          } else {
            h += '<td class="dim" style="text-align:left">' + esc((r.hits || []).join('、')) + '</td>';
          }
          h += '</tr>';
        });
        h += '</tbody></table>';
      }
      if (d.missing_codes && d.missing_codes.length) {
        h += '<div class="dim" style="margin-top:6px">缺数据：' + esc(d.missing_codes.join(', ')) + '</div>';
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
        source: 'techsel', label: resultLabel(), codes: codes, index: idx >= 0 ? idx : 0
      }));
      sessionStorage.setItem('chartCode', code);
      location.hash = '#/chart';
    };
  }

  function caliberCard(d) {
    var h = '<div class="card" style="margin-top:10px"><h3>口径说明</h3>';
    if (d.mode === 'rank') {
      h += '<div class="dim">统计周期 ' + d.rank.period + ' 个交易日；涨幅=(今收/' + d.rank.period +
        '日前收-1)×100；换手=Σ(日成交量/最新流通股本)×100，流通股本取 daily_indicators 最后一行（万股）。</div>';
    } else {
      (d.conditions || []).forEach(function (c) {
        h += '<div style="margin-bottom:4px"><b>' + esc(c.name) + '</b>　<span class="dim">' + esc(c.desc) + '</span></div>';
      });
    }
    h += '<div class="dim" style="margin-top:6px">' + esc((S.meta && S.meta.note) || '') + '</div>';
    return h + '</div>';
  }

  // ---------- 扫描 ----------
  function readParams() {
    var c = document.getElementById('ts-codes');
    if (c) S.codes = c.value.trim();
    var m = document.querySelector('input[name="ts-match"]:checked');
    if (m) S.match = m.value;
    var r = document.querySelector('input[name="ts-rule"]:checked');
    if (r) S.rule = r.value;
    var mt = document.getElementById('ts-metric');
    if (mt) S.rankMetric = mt.value;
    var pd = document.getElementById('ts-period');
    if (pd) S.rankPeriod = Number(pd.value);
    var tp = document.getElementById('ts-top');
    if (tp) S.rankTop = tp.value.trim();
  }

  function start() {
    readParams();
    var codes = S.codes ? S.codes.split(/[,，\s]+/).filter(Boolean) : [];
    var req;
    if (S.mode === 'rank') {
      req = post('/techsel/start', {
        mode: 'rank', codes: codes,
        rank: { metric: S.rankMetric, period: S.rankPeriod, top: S.rankTop }
      });
    } else {
      var conds = S.mode === 'rule' ? [S.rule] : S.conds.slice();
      if (!conds.length) {
        setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: '请至少选择一个条件' }, true);
        return;
      }
      req = post('/techsel/start', { mode: 'cond', conditions: conds, match: S.mode === 'rule' ? 'all' : S.match, codes: codes });
    }
    setProg({ percent: 0, done: 0, total: 0, elapsed_seconds: 0, running: true });
    req.then(function (d) {
      if (!d.ok) { setProg({ percent: 100, done: 0, total: 0, elapsed_seconds: 0, error: d.error || '启动失败' }, true); return; }
      poll();
    });
  }

  function poll() {
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      py('/techsel/progress').then(function (p) {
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
    py('/techsel/results').then(function (d) {
      if (!d.ok) { S.err = d.error || '读取结果失败'; render(); return; }
      S.err = null;
      S.data = d;
      render();
    });
  }

  function restore() {
    py('/techsel/progress').then(function (p) {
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
    var box = document.getElementById('ts-params');
    if (!box) return;
    box.innerHTML = paramsHtml();
    bindParams();
  }

  function bindParams() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-cond]'), function (cb) {
      cb.onchange = function () {
        var id = cb.dataset.cond;
        var i = S.conds.indexOf(id);
        if (cb.checked && i < 0) S.conds.push(id);
        if (!cb.checked && i >= 0) S.conds.splice(i, 1);
        cb.parentNode.classList.toggle('on', cb.checked);
      };
    });
    Array.prototype.forEach.call(document.querySelectorAll('input[name="ts-rule"]'), function (rb) {
      rb.onchange = function () {
        if (!rb.checked) return;
        S.rule = rb.value;
        refreshParams();
      };
    });
  }

  function bind() {
    refreshParams();
    document.getElementById('ts-start').onclick = start;
    Array.prototype.forEach.call(document.querySelectorAll('[data-mode]'), function (b) {
      b.onclick = function () {
        readParams();
        S.mode = b.dataset.mode;
        document.getElementById('main').innerHTML = shell();
        bind();
        render();
      };
    });
  }

  window.pageTechsel = function () {
    document.getElementById('main').innerHTML = shell();
    bind();
    render();
    if (S.meta) {
      refreshParams();
      restore();
    } else {
      py('/techsel/meta').then(function (d) {
        if (d.ok) S.meta = d;
        refreshParams();
        restore();
      });
    }
  };

  window.disposeTechsel = function () {
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
  };
})();
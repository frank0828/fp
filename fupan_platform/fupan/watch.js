// 复盘平台 · 自选股（行情 + 技术指标 + 所属板块 + 自选后收益）
// 清单存 localStorage（与 /xuangu/ 同源，策略选股页点「加自选」写同一个 key）。
// 指标来自 /api/watch（本地快照按代码切片，一次批量带回）+ /api/kline（日线，
// 用来算多周期涨幅与「自选后收益」——自选股最重要的就是看自己选完之后涨了没）。
(function () {
  'use strict';

  var KEY = 'fupan_watchlist';
  var NOTE_KEY = 'fupan_watch_notes';
  var UI_KEY = 'fupan_watch_ui';

  var UI = read(UI_KEY, {});
  var S = {
    items: [], date: '', lastDate: '', autoDate: '', staleNote: '', loading: false, err: '', msg: '',
    kw: UI.kw || '', filter: UI.filter || 'all',
    sort: UI.sort || 'pct', dir: UI.dir === undefined ? -1 : UI.dir,
    notes: read(NOTE_KEY, {}), editing: ''
  };

  function read(key, fb) {
    try {
      var raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fb;
    } catch (e) { return fb; }
  }
  function write(key, v) {
    try { localStorage.setItem(key, JSON.stringify(v)); } catch (e) { /* 隐私模式忽略 */ }
  }
  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function num(v) {
    var n = Number(v);
    return (isFinite(n) && String(v).trim() !== '') ? n : null;
  }
  function fix(v, d) {
    return v == null || !isFinite(v) ? '—' : Number(v).toFixed(d === undefined ? 2 : d);
  }
  function pct(v) {
    if (v == null || !isFinite(v)) return '<span class="dim">—</span>';
    var cls = v > 0 ? 'up' : (v < 0 ? 'down' : 'dim');
    return '<span class="' + cls + '">' + (v > 0 ? '+' : '') + Number(v).toFixed(2) + '%</span>';
  }
  function big(v) {
    var n = num(v);
    if (n == null) return '<span class="dim">—</span>';
    if (Math.abs(n) >= 1e4) return fix(n / 1e4, 2) + '亿';
    return fix(n, 0) + '万';
  }
  function api(url) {
    return fetch(url).then(function (r) { return r.json(); });
  }
  function list() {
    var l = read(KEY, []);
    return Array.isArray(l) ? l : [];
  }
  function saveList(l) { write(KEY, l); }
  function dateOf(ts) {
    if (!ts) return '';
    var d = new Date(ts);
    if (isNaN(d.getTime())) return '';
    var m = d.getMonth() + 1, day = d.getDate();
    return d.getFullYear() + '-' + (m < 10 ? '0' : '') + m + '-' + (day < 10 ? '0' : '') + day;
  }

  function openKline(code) {
    var arr = sorted();
    var codes = arr.map(function (it) { return { code: it.code, name: it.name || '' }; });
    var idx = codes.findIndex(function (s) { return s.code === code; });
    sessionStorage.setItem('chartNavCtx', JSON.stringify({ source: 'watch', label: '自选股', codes: codes, index: idx >= 0 ? idx : 0 }));
    sessionStorage.setItem('chartCode', code);
    location.hash = '#/chart';
  }

  // ---------- 单只股票的日线指标 ----------
  function build(it, kl, meta) {
    var v = (meta && meta.v) || {};
    var row = {
      code: it.code, name: it.name || (meta && meta.name) || '', at: it.at || 0,
      v: v, blocks: (meta && meta.blocks) || [], autosel: (meta && meta.autosel) || null,
      close: null, pct: null, chg5: null, chg20: null, chg60: null,
      pos20: null, pos60: null, since: null, base: null, bars: 0, last: ''
    };
    var rows = (kl && kl.ok && kl.rows) || [];
    var head = (kl && kl.head) || [];
    var idx = function (k, fb) { var i = head.indexOf(k); return i >= 0 ? i : fb; };
    var ci = idx('close', 4), hi = idx('high', 2), li = idx('low', 3);
    var n = rows.length;
    row.bars = n;
    if (!n) return row;
    row.last = String(rows[n - 1][0] || '');

    row.close = num(rows[n - 1][ci]);
    if (n >= 2) {
      var prev = num(rows[n - 2][ci]);
      if (prev && row.close != null) row.pct = (row.close / prev - 1) * 100;
    }
    var chgN = function (k) {
      var j = n - 1 - k;
      var b = j >= 0 ? num(rows[j][ci]) : null;
      return (b && row.close != null) ? (row.close / b - 1) * 100 : null;
    };
    row.chg5 = chgN(5); row.chg20 = chgN(20); row.chg60 = chgN(60);

    var posN = function (k) {
      if (row.close == null) return null;
      var lo = Infinity, up = -Infinity;
      rows.slice(Math.max(0, n - k)).forEach(function (r) {
        var a = num(r[li]), b = num(r[hi]);
        if (a && a < lo) lo = a;
        if (b && b > up) up = b;
      });
      return up > lo ? (row.close - lo) / (up - lo) * 100 : null;
    };
    row.pos20 = posN(20); row.pos60 = posN(60);

    // 自选后收益：以加入日（或之前最近一个交易日）收盘为基准
    var jd = dateOf(row.at);
    if (jd && row.close != null) {
      var base = null;
      for (var i = n - 1; i >= 0; i--) {
        if (String(rows[i][0]) <= jd) { base = num(rows[i][ci]); break; }
      }
      if (base) { row.base = base; row.since = (row.close / base - 1) * 100; }
    }
    return row;
  }

  // ---------- 排序 / 筛选 ----------
  function pick(r, k) {
    switch (k) {
      case 'name': return r.name || r.code;
      case 'close': return r.close;
      case 'pct': return r.pct;
      case 'chg5': return r.chg5;
      case 'chg20': return r.chg20;
      case 'chg60': return r.chg60;
      case 'vr': return num(r.v.volume_ratio);
      case 'to': return num(r.v.turnover_rate);
      case 'pos20': return r.pos20;
      case 'blk': return r.blocks.length ? num(r.blocks[0].chg20) : null;
      case 'since': return r.since;
      case 'at': return r.at;
      default: return null;
    }
  }
  function sorted() {
    var arr = S.items.slice();
    var k = S.sort, d = S.dir;
    arr.sort(function (a, b) {
      var va = pick(a, k), vb = pick(b, k);
      if (va == null && vb == null) return (b.at || 0) - (a.at || 0);
      if (va == null) return 1;
      if (vb == null) return -1;
      if (typeof va === 'string' || typeof vb === 'string') return String(va).localeCompare(String(vb)) * d;
      return (va - vb) * d;
    });
    return arr;
  }
  function visible() {
    var kw = S.kw.trim().toLowerCase();
    var f = S.filter;
    return sorted().filter(function (r) {
      if (kw) {
        var hay = (r.code + ' ' + r.name + ' ' + (S.notes[r.code] || '') + ' ' +
          r.blocks.map(function (b) { return b.name; }).join(' ')).toLowerCase();
        if (hay.indexOf(kw) < 0) return false;
      }
      if (f === 'up') return r.pct != null && r.pct > 0;
      if (f === 'down') return r.pct != null && r.pct < 0;
      if (f === 'profit') return r.since != null && r.since > 0;
      if (f === 'loss') return r.since != null && r.since < 0;
      if (f === 'auto') return !!r.autosel;
      return true;
    });
  }

  // ---------- 渲染 ----------
  var COLS = [
    { k: '', t: '#', w: 34 },
    { k: 'name', t: '股票' },
    { k: 'close', t: '现价' },
    { k: 'pct', t: '今日' },
    { k: 'chg5', t: '5日' },
    { k: 'chg20', t: '20日' },
    { k: 'chg60', t: '60日' },
    { k: 'vr', t: '量比' },
    { k: 'to', t: '换手' },
    { k: 'pos20', t: '位置20' },
    { k: 'blk', t: '板块(20日)' },
    { k: 'since', t: '自选后' },
    { k: 'at', t: '加入时间' },
    { k: '', t: '备注' },
    { k: '', t: '操作' }
  ];

  function summaryHtml() {
    var all = S.items;
    var up = 0, dn = 0, flat = 0, sumP = 0, cP = 0, sumS = 0, cS = 0, autoN = 0;
    all.forEach(function (r) {
      if (r.pct != null) { sumP += r.pct; cP++; if (r.pct > 0) up++; else if (r.pct < 0) dn++; else flat++; }
      if (r.since != null) { sumS += r.since; cS++; }
      if (r.autosel) autoN++;
    });
    var h = '<div class="card" style="margin-bottom:10px"><h3>自选组合 <em>共 ' + all.length + ' 只' +
      (S.lastDate ? ' · 日线 ' + esc(S.lastDate) : '') +
      (S.date ? ' · 指标快照 ' + esc(S.date) : '') +
      (S.autoDate ? ' · 自动选股 ' + esc(S.autoDate) : '') +
      '</em></h3><div class="kv">' +
      '<div>今日红绿<b><span class="up">' + up + '</span> / <span class="down">' + dn + '</span>' +
      (flat ? ' / <span class="dim">' + flat + '</span>' : '') + '</b></div>' +
      '<div>平均今日<b>' + pct(cP ? sumP / cP : null) + '</b></div>' +
      '<div>平均自选后<b>' + pct(cS ? sumS / cS : null) + '</b></div>' +
      '<div>今日入选名单<b>' + autoN + ' 只</b></div>' +
      '</div>' +
      (S.staleNote ? '<div class="dim" style="margin-top:6px;color:#d9534f">⚠ ' + esc(S.staleNote) + '</div>' : '') +
      '</div>';
    return h;
  }

  function toolbarHtml() {
    var h = '<div class="card" style="margin-bottom:10px"><div class="kbar" style="margin-bottom:0">';
    h += '<input id="w-kw" class="kinput" style="width:180px" placeholder="搜索 代码/名称/备注/板块" value="' + esc(S.kw) + '">';
    h += '<select id="w-filter" class="kinput" style="width:130px">' +
      [['all', '全部'], ['up', '今日上涨'], ['down', '今日下跌'], ['profit', '自选后盈利'],
        ['loss', '自选后亏损'], ['auto', '今日入选']].map(function (o) {
          return '<option value="' + o[0] + '"' + (S.filter === o[0] ? ' selected' : '') + '>' + o[1] + '</option>';
        }).join('') + '</select>';
    h += '<button class="btn" id="w-refresh">刷新行情</button>';
    h += '<button class="btn" id="w-export">导出 CSV</button>';
    h += '<button class="btn" id="w-clear">清空自选</button>';
    h += '<span class="dim">点表头排序 · 点备注可编辑 · 名称进 K 线</span>';
    if (S.msg) h += '<span class="dim">' + esc(S.msg) + '</span>';
    h += '</div></div>';
    return h;
  }

  function cellStock(r, i) {
    var tags = '';
    if (r.autosel) {
      tags += '<span class="pill" style="border-color:var(--brand);color:var(--brand)">' +
        (r.autosel.kind === 'pick' ? '今选' : '观察') + '</span> ';
    }
    if (Number(r.v.is_limit_up) > 0) tags += '<span class="pill up">涨停</span> ';
    if (Number(r.v.is_limit_down) > 0) tags += '<span class="pill down">跌停</span> ';
    var sig = [];
    if (Number(r.v.sig_macd_gold) > 0) sig.push('MACD金叉');
    if (Number(r.v.sig_kdj_gold) > 0) sig.push('KDJ金叉');
    if (Number(r.v.sig_ma_bull) > 0) sig.push('均线多头');
    if (Number(r.v.sig_vol_surge) > 0) sig.push('放量');
    if (Number(r.v.sig_high20) > 0) sig.push('破20日高');
    if (Number(r.v.sig_break_ma20) > 0) sig.push('破MA20');
    if (Number(r.v.sig_rsi_overbought) > 0) sig.push('RSI超买');
    if (Number(r.v.sig_rsi_oversold) > 0) sig.push('RSI超卖');
    if (sig.length) {
      tags += '<span class="pill" title="' + esc(sig.join(' · ')) + '">' + esc(sig.slice(0, 2).join('/')) +
        (sig.length > 2 ? '+' + (sig.length - 2) : '') + '</span>';
    }
    return '<td><a class="wname" data-c="' + esc(r.code) + '" style="cursor:pointer;color:var(--hi)">' +
      esc(r.name || r.code) + '</a> <span class="dim">' + esc(r.code) + '</span>' +
      (tags ? '<div style="margin-top:2px">' + tags + '</div>' : '') + '</td>';
  }

  function cellBlocks(r) {
    if (!r.blocks.length) return '<td class="dim">—</td>';
    var show = r.blocks.slice(0, 2).map(function (b) {
      return '<span class="pill" title="' + esc(b.name) + '">' + esc(b.name.slice(0, 6)) + ' ' +
        pct(num(b.chg20)) + '</span>';
    }).join(' ');
    if (r.blocks.length > 2) show += ' <span class="dim">+' + (r.blocks.length - 2) + '</span>';
    return '<td>' + show + '</td>';
  }

  function tableHtml() {
    var rows = visible();
    if (!rows.length) {
      return '<div class="card"><div class="empty">' + (S.items.length ? '筛选后没有股票' : '还没有自选股。到「策略选股」「每日自动选股」结果里点「加自选」，会出现在这里。') + '</div></div>';
    }
    var h = '<div class="card"><div style="overflow-x:auto"><table style="min-width:1040px"><thead><tr>';
    COLS.forEach(function (c) {
      var mark = '';
      if (c.k) mark = S.sort === c.k ? (S.dir < 0 ? ' ↓' : ' ↑') : '';
      h += '<th' + (c.k ? ' class="wsort" data-k="' + c.k + '" style="cursor:pointer"' : '') +
        (c.w ? ' style="width:' + c.w + 'px"' : '') + '>' + esc(c.t) + mark + '</th>';
    });
    h += '</tr></thead><tbody>';
    rows.forEach(function (r, i) {
      var note = S.notes[r.code] || '';
      h += '<tr>' +
        '<td class="dim">' + (i + 1) + '</td>' +
        cellStock(r, i) +
        '<td>' + fix(r.close, 2) + '</td>' +
        '<td>' + pct(r.pct) + '</td>' +
        '<td>' + pct(r.chg5) + '</td>' +
        '<td>' + pct(r.chg20) + '</td>' +
        '<td>' + pct(r.chg60) + '</td>' +
        '<td>' + fix(num(r.v.volume_ratio), 2) + '</td>' +
        '<td>' + (num(r.v.turnover_rate) == null ? '—' : fix(num(r.v.turnover_rate), 2) + '%') + '</td>' +
        '<td>' + (r.pos20 == null ? '—' : fix(r.pos20, 0) + '%') + '</td>' +
        cellBlocks(r) +
        '<td>' + pct(r.since) + '<span class="dim" style="font-size:11px"> ' +
        (r.base ? '@' + fix(r.base, 2) : '') + '</span></td>' +
        '<td class="dim">' + esc(r.at ? new Date(r.at).toLocaleString('zh-CN') : '—') + '</td>' +
        '<td class="wnote" data-c="' + esc(r.code) + '" style="cursor:text;color:' + (note ? 'var(--text)' : 'var(--muted)') + '">' +
        (note ? esc(note) : '点击添加') + '</td>' +
        '<td><a class="klink wanaly" data-c="' + esc(r.code) + '" style="cursor:pointer" title="个股综合分析">分析</a>　' +
        '<a class="klink" data-c="' + esc(r.code) + '" style="cursor:pointer">看K线</a>　' +
        '<a class="wdel" data-c="' + esc(r.code) + '" style="cursor:pointer">删除</a></td>' +
        '</tr>';
    });
    h += '</tbody></table></div>';
    h += '<div class="dim" style="margin-top:8px">共 ' + rows.length + ' 只（行情按本地日线收盘价，指标为快照口径；「自选后」以加入日收盘为基准）</div>';
    h += '</div>';
    return h;
  }

  function render() {
    var main = document.getElementById('main');
    if (!main) return;
    if (!list().length && !S.items.length) {
      main.innerHTML = '<div class="page"><div class="card"><h3>自选股 <em>共 0 只</em></h3>' +
        '<div class="empty">还没有自选股。到「策略选股」「每日自动选股」的结果表里点「加自选」，会出现在这里。</div>' +
        '</div></div>';
      return;
    }
    var h = '<div class="page">';
    h += summaryHtml();
    h += toolbarHtml();
    if (S.err) h += '<div class="card"><div class="empty">' + esc(S.err) + '</div></div>';
    else if (S.loading && !S.items.length) h += '<div class="card"><div class="empty">加载行情中…</div></div>';
    else h += tableHtml();
    h += '</div>';
    main.innerHTML = h;
    bind(main);
  }

  // 局部刷新：只重画表格区，避免搜索时整页闪
  function repaint() {
    var main = document.getElementById('main');
    if (!main) return;
    var box = main.querySelector('.page');
    if (!box) { render(); return; }
    box.innerHTML = summaryHtml() + toolbarHtml() +
      (S.err ? '<div class="card"><div class="empty">' + esc(S.err) + '</div></div>' : tableHtml());
    bind(main);
  }

  function bind(main) {
    var kw = main.querySelector('#w-kw');
    if (kw) {
      kw.oninput = function () {
        S.kw = kw.value;
        saveUi();
        var pos = kw.selectionStart;
        repaint();
        var again = document.getElementById('w-kw');
        if (again) { again.focus(); try { again.setSelectionRange(pos, pos); } catch (e) {} }
      };
    }
    var fl = main.querySelector('#w-filter');
    if (fl) fl.onchange = function () { S.filter = fl.value; saveUi(); repaint(); };

    main.onclick = function (e) {
      var th = e.target.closest('.wsort');
      if (th) {
        var k = th.dataset.k;
        if (S.sort === k) S.dir = -S.dir; else { S.sort = k; S.dir = -1; }
        saveUi();
        repaint();
        return;
      }
      if (e.target.id === 'w-refresh') { load(); return; }
      if (e.target.id === 'w-export') { exportCsv(); return; }
      if (e.target.id === 'w-clear') {
        if (!confirm('清空全部自选股？此操作不可撤销。')) return;
        saveList([]);
        S.items = [];
        render();
        return;
      }
      var nm = e.target.closest('.wname');
      if (nm) { openKline(nm.dataset.c); return; }
      var an = e.target.closest('.wanaly');
      if (an) { location.hash = '#/stock?code=' + an.dataset.c; return; }
      var kl = e.target.closest('.klink');
      if (kl) { openKline(kl.dataset.c); return; }
      var del = e.target.closest('.wdel');
      if (del) {
        saveList(list().filter(function (x) { return x.code !== del.dataset.c; }));
        S.items = S.items.filter(function (x) { return x.code !== del.dataset.c; });
        repaint();
        return;
      }
      var td = e.target.closest('.wnote');
      if (td && !td.querySelector('input')) editNote(td);
    };
  }

  function saveUi() {
    write(UI_KEY, { kw: S.kw, filter: S.filter, sort: S.sort, dir: S.dir });
  }

  function editNote(td) {
    var code = td.dataset.c;
    var old = S.notes[code] || '';
    td.innerHTML = '<input class="kinput" style="width:100%;height:20px" value="' + esc(old) + '">';
    var inp = td.querySelector('input');
    inp.focus();
    inp.select();
    var done = function (ok) {
      var v = inp.value.trim();
      if (ok) {
        if (v) S.notes[code] = v; else delete S.notes[code];
        write(NOTE_KEY, S.notes);
      }
      repaint();
    };
    inp.onblur = function () { done(true); };
    inp.onkeydown = function (ev) {
      if (ev.key === 'Enter') { ev.preventDefault(); done(true); }
      if (ev.key === 'Escape') { ev.preventDefault(); done(false); }
    };
  }

  function exportCsv() {
    var rows = visible();
    var head = ['代码', '名称', '现价', '今日%', '5日%', '20日%', '60日%', '量比', '换手%',
      '位置20', '板块', '自选后%', '加入时间', '备注'];
    var lines = [head.join(',')];
    rows.forEach(function (r) {
      var blk = r.blocks.map(function (b) { return b.name; }).join('|');
      lines.push([r.code, r.name, fix(r.close, 2), fix(r.pct, 2), fix(r.chg5, 2), fix(r.chg20, 2),
        fix(r.chg60, 2), fix(num(r.v.volume_ratio), 2), fix(num(r.v.turnover_rate), 2),
        fix(r.pos20, 0), '"' + blk + '"', fix(r.since, 2),
        r.at ? new Date(r.at).toLocaleString('zh-CN') : '',
        '"' + (S.notes[r.code] || '') + '"'].join(','));
    });
    var blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'watchlist_' + (S.date || new Date().toISOString().slice(0, 10)).replace(/-/g, '') + '.csv';
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 500);
  }

  // ---------- 加载 ----------
  function load() {
    var items = list();
    if (!items.length) { S.items = []; render(); return; }
    var cs = items.map(function (x) { return x.code; });
    S.loading = true; S.err = ''; S.msg = ''; render();
    var t0 = Date.now();
    Promise.all([
      api('/api/watch?codes=' + cs.join(',')).catch(function (e) { return { ok: false, error: e.message }; }),
      Promise.all(cs.map(function (c) {
        return api('/api/kline?code=' + c + '&limit=300').catch(function () { return null; });
      }))
    ]).then(function (res) {
      var w = res[0] || {};
      var kls = res[1] || [];
      if (!w.ok) S.err = '指标接口不可用：' + (w.error || '未知错误') + '（仍显示日线口径的涨幅）';
      S.date = w.date || '';
      S.autoDate = w.autosel_date || '';
      var meta = {};
      (w.items || []).forEach(function (x) { meta[x.code] = x; });
      S.items = items.map(function (it, i) { return build(it, kls[i], meta[it.code]); });
      var lastDates = S.items.map(function (r) { return r.last; }).filter(Boolean).sort();
      S.lastDate = lastDates.length ? lastDates[lastDates.length - 1] : '';
      S.staleNote = (S.date && S.lastDate && S.date < S.lastDate)
        ? '指标快照停在 ' + S.date + '，日线已到 ' + S.lastDate +
          '：现价/多周期涨幅/自选后收益按最新日线算，量比、换手、位置20、信号标签是快照日的值（快照随每日更新刷新）。'
        : '';
      S.loading = false;
      S.msg = '更新于 ' + new Date().toTimeString().slice(0, 8) + '（' + ((Date.now() - t0) / 1000).toFixed(1) + 's）';
      render();
    });
  }

  window.pageWatch = function () { load(); };
})();

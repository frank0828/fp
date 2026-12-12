// 复盘平台 · 每日自动选股（L0~L6 流水线结果）
// 后端 /py/autosel/*，数据来自 fupan_platform/autosel_results/。
(function () {
  'use strict';

  var S = { data: null, meta: null, date: '', err: null, ledger: null };

  var STATUS_CN = {
    ok: '正常出单', no_candidate: '无符合条件标的', degraded: '降级输出（只给观察池）',
    aborted: '数据异常中止', skipped: '非交易日跳过'
  };
  var STATUS_COLOR = {
    ok: '#3fb950', no_candidate: '#8b93a7', degraded: '#d29922', aborted: '#f85149', skipped: '#8b93a7'
  };
  var GRADE_CN = { A: 'A级', B: 'B级', C: 'C级', O: '观察' };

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
        // 404 = pyapi 活着但没有这条路由，说明进程还是更新代码之前启的那个
        if (r.status === 404 && d.ok === false) {
          d.error = '接口 404：pyapi 是更新代码之前启动的旧进程（新路由只在启动时注册，热更新无效）。' +
            '请到「运维 → 服务控制」点「重启」，再回来刷新。';
        }
        return d;
      });
    }, function (e) {
      return { ok: false, error: '请求失败（pyapi 未启动？到「运维 → 服务控制」点「启动」）：' + e.message };
    });
  }

  // ---------- 片段 ----------
  function statusBadge(d) {
    var key = d.status || 'unknown';
    return '<span style="display:inline-block;padding:2px 10px;border-radius:12px;font-size:12px;' +
      'background:rgba(255,255,255,.06);color:' + (STATUS_COLOR[key] || '#8b93a7') + '">' +
      esc(STATUS_CN[key] || key) + '</span>';
  }

  function stateCard(d) {
    var s = d.state || {};
    var subs = s.subs || [];
    var h = '<div class="card"><h3>状态卡 · ' + esc(d.trade_date || '') + ' ' + statusBadge(d) + '</h3>';
    h += '<div style="display:flex;flex-wrap:wrap;gap:18px;margin:8px 0">';
    h += '<div><div class="dim">情绪温度分</div><b style="font-size:20px">' + num(s.score, 1) + '</b></div>';
    h += '<div><div class="dim">状态</div><b style="font-size:20px">' + esc(s.state_cn || '—') + '</b></div>';
    h += '<div><div class="dim">3日方向</div><b style="font-size:20px" class="' + sgn(s.direction_3d) + '">' +
      num(s.direction_3d, 1) + '</b></div>';
    h += '<div><div class="dim">置信度</div><b style="font-size:20px">' +
      (s.confidence === 'low' ? 'low（降级）' : 'high') + '</b></div>';
    h += '<div><div class="dim">连板高度</div><b style="font-size:20px">' +
      num((s.ladder || {}).max_height, 0) + '</b></div>';
    h += '<div><div class="dim">涨停/炸板率</div><b style="font-size:20px">' +
      num((s.market || {}).limit_up, 0) + ' / ' + num((s.market || {}).broken_rate, 1) + '%</b></div>';
    h += '</div>';
    h += '<div class="dim">' + esc(s.state_desc || '') + '　可交易名单：' +
      (s.allow_tradeable ? '允许' : '关闭（只更新观察池）') + '</div>';
    if (subs.length) {
      h += '<table style="margin-top:8px"><thead><tr><th>子指标</th><th>权重</th><th>原始值</th>' +
        '<th>250日分位</th></tr></thead><tbody>';
      subs.forEach(function (x) {
        h += '<tr><td>' + esc(x.name) + '</td><td>' + num(x.weight, 2) + '</td><td>' +
          num(x.raw, 2) + '</td><td><div class="pbar" style="width:70px;display:inline-block">' +
          '<i style="width:' + Math.max(0, Math.min(100, Number(x.pct) || 0)) + '%"></i></div> ' +
          num(x.pct, 1) + '</td></tr>';
      });
      h += '</tbody></table>';
    }
    return h + '</div>';
  }

  function pickTable(list, emptyText) {
    if (!list || !list.length) return '<div class="empty">' + esc(emptyText) + '</div>';
    // 12 列在窄窗口下会被压成竖排，给最小宽度 + 双向滚动区
    var h = '<table style="min-width:1180px;white-space:nowrap"><thead><tr><th>级别</th><th>代码</th><th>名称</th><th>总分</th><th>收盘</th>' +
      '<th>涨跌%</th><th>换手%</th><th>额(亿)</th><th>主板块</th><th>五维</th><th>命中公式</th>' +
      '<th>失效条件</th></tr></thead><tbody>';
    list.forEach(function (it) {
      var dims = it.dims || {};
      var five = '趋' + num(dims.trend, 0) + '/量' + num(dims.volume, 0) + '/位' + num(dims.position, 0) +
        '/板' + num(dims.sector, 0) + '/挤' + num(dims.crowd, 0);
      h += '<tr><td><b>' + esc(GRADE_CN[it.grade] || it.grade || '') + '</b></td>';
      h += '<td>' + esc(it.code) + '</td><td>' + esc(it.name) + '</td>';
      h += '<td><b>' + num(it.score, 1) + '</b></td><td>' + num(it.close, 2) + '</td>';
      h += '<td class="' + sgn(it.pct_chg) + '">' + num(it.pct_chg, 2) + '</td>';
      h += '<td>' + num(it.turnover_rate, 1) + '</td><td>' + num(it.amount_yi, 2) + '</td>';
      h += '<td>' + esc(it.sector || '—') + '</td>';
      h += '<td class="dim">' + esc(five) + '</td>';
      h += '<td class="dim">' + esc((it.formulas || []).join('/')) + '</td>';
      h += '<td class="dim">' + esc(it.invalidate_if || '') + '</td></tr>';
    });
    return '<div style="overflow:auto;max-height:540px">' + h + '</tbody></table></div>';
  }

  function poolCard(d, hist) {
    var u = d.universe || {};
    var g = d.sector_gate || {};
    var h = '<div class="card"><h3>候选池</h3>';
    h += '<div class="dim">全市场 ' + num(u.before, 0) + ' 只 → 清洗后 ' + num(u.after, 0) +
      ' 只 → 板块前置门槛 ' + num(g.threshold, 0) + ' 分 → 过筛 ' + num(g.after, 0) +
      ' 只 → 命中公式 ' + num(d.hit_total, 0) + ' 只</div>';
    h += '<div class="dim" style="margin-top:6px">硬排除：' +
      esc(JSON.stringify(u.hard_excluded || {})) + '</div>';
    h += '<div class="dim">软排除：' + esc(JSON.stringify(u.soft_excluded || {})) + '</div>';
    h += '<div class="dim" style="margin-top:6px">本次路由公式：' +
      esc((d.route || []).join(' / ') || '—') + '</div>';
    if (hist && hist.length) {
      h += '<table style="margin-top:10px"><thead><tr><th>日期</th><th>状态</th><th>情绪分</th>' +
        '<th>置信度</th><th>A</th><th>B</th><th>观察池</th></tr></thead><tbody>';
      hist.forEach(function (x) {
        h += '<tr><td>' + esc(x.date) + '</td><td>' + esc(x.state || '—') + '</td><td>' +
          num(x.score, 1) + '</td><td>' + esc(x.confidence || '') + '</td><td>' + num(x.a, 0) +
          '</td><td>' + num(x.b, 0) + '</td><td>' + num(x.watch, 0) + '</td></tr>';
      });
      h += '</tbody></table>';
    }
    return h + '</div>';
  }

  // 公式共振清单：推荐名单里命中「主信号 · 防过热+加速」/「五项共振选股」的票单独拎出来。
  // 这两个公式与「策略选股」页（/xuangu/ 的 PRESETS）是同一套条件，命中口径一致。
  var RESONANCE_NAMES = ['主信号 · 防过热+加速', '五项共振选股'];

  function resonanceGroups(d) {
    var g = { both: [], main: [], five: [] };
    (d.picks || []).forEach(function (it) {
      var f = it.formulas || [];
      var a = f.indexOf(RESONANCE_NAMES[0]) >= 0;
      var b = f.indexOf(RESONANCE_NAMES[1]) >= 0;
      if (a && b) g.both.push(it);
      else if (a) g.main.push(it);
      else if (b) g.five.push(it);
    });
    return g;
  }

  function resonanceCard(d) {
    var picks = d.picks || [];
    var g = resonanceGroups(d);
    var total = g.both.length + g.main.length + g.five.length;
    var route = d.route || [];
    var on = route.indexOf(RESONANCE_NAMES[0]) >= 0 || route.indexOf(RESONANCE_NAMES[1]) >= 0;

    var h = '<div class="card"><h3>公式共振清单<em>' + total + ' 只</em></h3>';
    h += '<div class="dim">口径：从当日推荐名单（' + picks.length + ' 只）里挑出命中「' +
      esc(RESONANCE_NAMES[0]) + '」和/或「' + esc(RESONANCE_NAMES[1]) +
      '」的票。这两个公式与「策略选股」页（/xuangu/）的预设公式同源，两边命中结果天然一致。</div>';

    if (!on) {
      h += '<div class="dim" style="margin-top:6px">本次路由公式为 <b>' +
        esc(route.join(' / ') || '—') + '</b>，不包含这两个公式 —— 它们只在<b>进攻期</b>运行，' +
        '所以今天没有共振清单，属正常。</div></div>';
      return h;
    }
    if (!total) {
      h += '<div class="empty">本次名单里没有命中这两个公式的票。</div></div>';
      return h;
    }

    h += '<div class="dim" style="margin-top:6px">双公式共振 <b>' + g.both.length +
      '</b> 只 ｜ 仅主信号 <b>' + g.main.length + '</b> 只 ｜ 仅五项共振 <b>' +
      g.five.length + '</b> 只</div>';
    h += '<div style="margin-top:12px"><b>① 双公式共振（两个都命中）</b></div>' +
      pickTable(g.both, '无');
    h += '<div style="margin-top:14px"><b>② 仅主信号 · 防过热+加速</b></div>' +
      pickTable(g.main, '无');
    h += '<div style="margin-top:14px"><b>③ 仅五项共振选股</b></div>' +
      pickTable(g.five, '无');
    return h + '</div>';
  }

  function backfillCard(d) {
    var b = d.backfill || {};
    var cal = d.calibration || {};
    var stats = cal.stats || {};
    var overall = stats.overall || null;
    var h = '<div class="card"><h3>回填与校准</h3>';
    h += '<div class="dim">本次回填 ' + num(b.filled, 0) + ' 条，待补 ' + num(b.pending, 0) +
      ' 条｜累计样本 ' + num(stats.sample, 0) + ' 条｜暂停公式：' +
      esc((cal.paused || []).join('、') || '无') + '</div>';
    if (overall) {
      h += '<div class="dim">历史名单次日：胜率 ' + num((overall.win_rate || 0) * 100, 1) +
        '%，平均溢价 ' + num((overall.avg_premium || 0) * 100, 2) + '%，最大回撤 ' +
        num((overall.max_drawdown || 0) * 100, 2) + '%，涨停率 ' +
        num((overall.limit_up_rate || 0) * 100, 1) + '%</div>';
    }
    var by = stats.by_formula || {};
    var names = Object.keys(by);
    if (names.length) {
      h += '<table style="margin-top:8px"><thead><tr><th>公式</th><th>累计命中</th><th>次日胜率</th>' +
        '<th>平均溢价</th><th>近20日胜率</th><th>权重</th></tr></thead><tbody>';
      names.forEach(function (name) {
        var all = by[name].all || {}, w20 = by[name].w20 || {};
        h += '<tr><td>' + esc(name) + '</td><td>' + num(all.n, 0) + '</td><td>' +
          (all.win_rate == null ? '—' : num(all.win_rate * 100, 1) + '%') + '</td><td>' +
          (all.avg_premium == null ? '—' : num(all.avg_premium * 100, 2) + '%') + '</td><td>' +
          (w20.win_rate == null ? '—' : num(w20.win_rate * 100, 1) + '%') + '</td><td>' +
          num((cal.weights || {})[name], 2) + '</td></tr>';
      });
      h += '</tbody></table>';
    }
    h += ledgerTable();
    return h + '</div>';
  }

  function pct(v, sign) {
    if (v === null || v === undefined || v === '') return '—';
    var n = Number(v) * 100;
    if (isNaN(n)) return '—';
    return (sign && n > 0 ? '+' : '') + n.toFixed(2);
  }

  // 样本概览：只数 ≠ 样本量，同一天的名单同涨同跌，必须按交易日算
  function sampleLine(label, rows, stats, color) {
    var daySet = {};
    rows.forEach(function (r) { if (r.date) daySet[r.date] = 1; });
    var nd = Object.keys(daySet).length;
    var filled = rows.filter(function (r) { return r.close_premium != null; }).length;
    var o = (stats || {}).overall || null;
    var h = '<div style="font-size:11.5px;line-height:1.9">' +
      '<b style="color:' + color + '">' + esc(label) + '</b>：台账 ' + rows.length + ' 条，已回填 ' +
      filled + ' 条，覆盖 <b>' + nd + '</b> 个交易日';
    if (o && o.n) {
      h += ' ｜ 胜率 <b>' + num((o.win_rate || 0) * 100, 1) + '%</b>' +
        ' ｜ 平均溢价 <b class="' + sgn(o.avg_premium) + '">' + pct(o.avg_premium, true) + '%</b>' +
        ' ｜ 最大回撤 ' + num((o.max_drawdown || 0) * 100, 2) + '%' +
        ' ｜ 失效率 ' + num((o.invalidate_rate || 0) * 100, 0) + '%';
    }
    if (nd <= 1) {
      h += '<br><span style="color:var(--accent)">只覆盖 1 个交易日——同涨同跌，' +
        '把「只数」当样本量会严重高估可信度。</span>';
    }
    return h + '</div>';
  }

  // 回填明细：实盘 + 回测摆在一张表里，按日期串起来才看得出策略在什么行情下有效
  function ledgerTable() {
    if (!S.ledger) return '<div class="dim" style="margin-top:10px">正在读取台账明细…</div>';
    var live = S.ledger.items || [];
    var bt = (S.ledger.backtest || {}).items || [];
    if (!live.length && !bt.length) {
      return '<div class="dim" style="margin-top:10px">台账为空：还没有跑过选股，或没有历史名单。</div>';
    }

    var rows = [];
    live.forEach(function (r) { rows.push({ src: 'live', r: r }); });
    bt.forEach(function (r) { rows.push({ src: 'bt', r: r }); });
    rows.sort(function (a, b) {
      if (a.r.date !== b.r.date) return a.r.date < b.r.date ? 1 : -1;
      return (b.r.close_premium || 0) - (a.r.close_premium || 0);
    });

    var h = '<div style="margin-top:12px;border-top:1px solid var(--line);padding-top:10px">';
    h += '<div class="dim" style="font-size:11px;line-height:1.9">' +
      '<b>口径</b>：入选价 = 名单当日收盘价；收盘溢价 = T+1 收盘 / 入选价 - 1（≠ 次日开盘买入的收益）；' +
      '开盘溢价 = T+1 开盘 / 入选价 - 1；最高/最低 = T+1 最高/最低 / 入选价 - 1；' +
      '失效 = T+1 收盘跌破 MA20，或较入选价回落 ≥ 5%。</div>';
    h += sampleLine('实盘台账', live, S.ledger.stats, '#3fb950');
    if (bt.length) {
      h += sampleLine('回测台账（--backtest 补跑历史）', bt,
        (S.ledger.backtest || {}).stats, '#d29922');
      var bp = (S.ledger.backtest || {}).paused || [];
      if (bp.length) {
        h += '<div class="dim" style="font-size:11px">回测给出的暂停/降权：' +
          '<b>' + esc(bp.join('、')) + '</b>　<span style="color:var(--accent)">仅供参考，' +
          '不写入实盘权重</span></div>';
      }
    }

    h += '<div style="overflow:auto;max-height:460px;margin-top:8px">';
    h += '<table style="min-width:1310px;white-space:nowrap"><thead><tr>' +
      '<th>来源</th><th>入选日</th><th>代码</th><th>名称</th><th>级别</th><th>总分</th><th>入选价</th>' +
      '<th>开盘%</th><th>收盘%</th><th>最高%</th><th>最低%</th><th>涨停</th><th>失效</th>' +
      '<th>3日%</th><th>5日%</th><th>板块</th><th>命中公式</th></tr></thead><tbody>';
    rows.forEach(function (item) {
      var r = item.r;
      var bg = item.src === 'bt' ? ' style="background:rgba(210,153,34,.06)"' : '';
      h += '<tr' + bg + '><td class="dim">' + (item.src === 'bt' ? '回测' : '实盘') + '</td>' +
        '<td>' + esc(r.date) + '</td><td>' + esc(r.code) + '</td><td>' + esc(r.name) + '</td>' +
        '<td>' + esc(GRADE_CN[r.grade] || r.grade || '') + '</td><td>' + num(r.score, 1) + '</td>' +
        '<td>' + num(r.entry_close, 2) + '</td>' +
        '<td class="' + sgn(r.open_premium) + '">' + pct(r.open_premium) + '</td>' +
        '<td class="' + sgn(r.close_premium) + '"><b>' + pct(r.close_premium) + '</b></td>' +
        '<td class="' + sgn(r.max_gain) + '">' + pct(r.max_gain) + '</td>' +
        '<td class="' + sgn(r.max_dd) + '">' + pct(r.max_dd) + '</td>' +
        '<td>' + (r.limit_up ? '是' : '') + '</td><td>' + (r.invalidated ? '是' : '') + '</td>' +
        '<td class="' + sgn(r.premium_3d) + '">' + pct(r.premium_3d) + '</td>' +
        '<td class="' + sgn(r.premium_5d) + '">' + pct(r.premium_5d) + '</td>' +
        '<td class="dim">' + esc(r.sector || '—') + '</td>' +
        '<td class="dim">' + esc((r.formulas || []).join('/')) + '</td></tr>';
    });
    h += '</tbody></table></div></div>';
    return h;
  }

  function render() {
    var main = document.getElementById('main');
    var d = S.data;
    if (!d) {
      main.innerHTML = '<div class="card"><h3>每日自动选股</h3><div class="empty">' +
        esc(S.err || '加载中…') + '</div></div>';
      return;
    }
    var h = '<div class="page">';
    h += '<div class="card"><h3>每日自动选股 <em>' + esc(d.trade_date || '') + '</em>' +
      '<button class="btn" id="as-refresh" style="float:right">刷新</button></h3>';
    h += '<div class="dim">每日更新数据后自动运行：先判情绪状态，再洗池、板块前置、公式路由、五维打分，' +
      '最后按级别与数量约束出名单（宁可不输出，也不输出错的）。</div>';
    if (S.meta && (S.meta.dates || []).length) {
      h += '<div style="margin-top:8px"><select id="as-date" class="btn">';
      S.meta.dates.slice().reverse().forEach(function (dt) {
        h += '<option value="' + esc(dt) + '"' + (dt === d.trade_date ? ' selected' : '') + '>' +
          esc(dt) + '</option>';
      });
      h += '</select></div>';
    }
    h += '</div>';

    h += stateCard(d);

    var picks = d.picks || [];
    h += '<div class="card"><h3>推荐名单（次日可交易）<em>' + picks.length + ' 只</em></h3>' +
      '<div class="dim" style="margin-bottom:6px">' + esc(d.status_text || '') +
      (d.reason ? '：' + esc(d.reason) : '') + '</div>' +
      pickTable(picks, '本次为空 —— 这是合法结果，不是故障。') + '</div>';

    h += resonanceCard(d);

    var watch = d.watch || [];
    h += '<div class="card"><h3>观察池<em>' + watch.length + ' 只（全部）</em></h3>' +
      pickTable(watch, '观察池为空') + '</div>';

    h += backfillCard(d);
    h += poolCard(d, (S.meta && S.meta.items) || null);

    if ((d.warnings || []).length) {
      h += '<div class="card"><h3>告警</h3>';
      d.warnings.forEach(function (w) { h += '<div class="dim">· ' + esc(w) + '</div>'; });
      h += '</div>';
    }
    if (d.error) {
      h += '<div class="card"><h3>中止原因</h3><div class="dim">' + esc(d.error) + '</div></div>';
    }
    h += '</div>';
    main.innerHTML = h;

    var btn = document.getElementById('as-refresh');
    if (btn) btn.onclick = function () { window.pageAutosel(); };
    var sel = document.getElementById('as-date');
    if (sel) {
      sel.onchange = function () {
        load(sel.value);
      };
    }
  }

  function load(date) {
    var path = date ? '/autosel/day?date=' + encodeURIComponent(date.replace(/-/g, '')) : '/autosel/latest';
    py(path).then(function (d) {
      S.err = d.ok ? null : (d.error || '加载失败');
      if (d.ok) S.data = d;
      render();
      // 明细单独拉：台账坏了也不至于把整页拖黑
      return py('/autosel/ledger').then(function (lg) {
        if (lg && lg.ok) { S.ledger = lg; render(); }
      });
    });
  }

  window.pageAutosel = function () {
    var main = document.getElementById('main');
    main.innerHTML = '<div class="card"><h3>每日自动选股</h3><div class="empty">加载中…</div></div>';
    py('/autosel/meta').then(function (m) {
      if (m.ok) S.meta = m;
      return py('/autosel/history?limit=12');
    }).then(function (h) {
      if (h && h.ok && h.items) {
        if (!S.meta) S.meta = {};
        S.meta.items = h.items;
      }
      load(S.date || null);
    });
  };

  window.disposeAutosel = function () {
    S.data = null;
  };
})();

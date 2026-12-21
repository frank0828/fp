// 复盘平台 · 个股综合分析（超短线 / 打板视角）
// 后端 /py/stock/analyze + /py/stock/ai/providers + POST /py/stock/ai
(function () {
  'use strict';

  var S = {
    data: null,
    loadedCode: '',
    reqId: 0,
    pending: null,
    symbols: null,
    symLoading: false,
    onResize: null,
    ai: { providers: null, mode: 'summary', question: '', busy: false, res: null, err: '', provider: '', provPending: false }
  };
  var RECENT_KEY = 'stockRecent';
  var VERDICT_COLOR = {
    '打板关注': '#ff3b30', '低吸关注': '#e0b050', '观察': '#4e8ff1', '回避': '#8b93a7'
  };
  var KIND_CN = { sw: '申万', ths: '同花顺', concept: '概念' };
  var SRC_CN = {
    daily: '日线', rt: '实时日线', indicators: '指标文件', panel: '面板截面', autosel: '自动选股',
    sectors: '板块截面', bkhot: '板块资金', lhb: '龙虎榜', ratings: '研报评级', announcements: '公告',
    survey: '机构调研', alerts: '预警中心', margin: '两融', unlock: '解禁', repurchase: '回购',
    holdertrade: '增减持', pledge: '质押', spirit: '短线精灵', profile: 'TPO',
    panel_formulas: '策略公式'
  };
  var DIM_CN = { trend: '趋势', volume: '量能', position: '位置', sector: '板块', crowd: '拥挤' };
  var MODE_CN = { summary: '综合点评', plan: '次日操作计划', risk: '风险清单', ask: '追问' };

  // ---------- 工具 ----------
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

  function pct(v, d) {
    if (v === null || v === undefined || v === '') return '—';
    var n = Number(v);
    if (isNaN(n)) return '—';
    return (n > 0 ? '+' : '') + n.toFixed(d === undefined ? 2 : d) + '%';
  }

  function py(path, opts) {
    var o = opts || {};
    return fetch('/py' + path, o).then(function (r) {
      return r.text().then(function (t) {
        var d;
        try { d = JSON.parse(t); } catch (e) {
          d = { ok: false, error: '返回不是 JSON（HTTP ' + r.status + '）：' + t.slice(0, 120) };
        }
        if (d && d.ok === undefined) d.ok = r.ok;
        if (!r.ok && !d.error) d.error = 'HTTP ' + r.status;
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

  function kv2(items) {
    var h = '<div class="st-kv2">';
    items.forEach(function (it) {
      if (!it) return;
      h += '<div>' + esc(it[0]) + '<b' + (it[2] ? ' class="' + it[2] + '"' : '') +
        (it[3] ? ' style="' + it[3] + '"' : '') + '>' + (it[1] == null || it[1] === '' ? '—' : esc(it[1])) + '</b></div>';
    });
    return h + '</div>';
  }

  function bar(label, score, text, color) {
    var w = score == null ? 0 : Math.max(0, Math.min(100, Number(score) || 0));
    return '<div style="display:flex;align-items:center;gap:8px;margin:3px 0">' +
      '<span style="width:132px;color:var(--muted)">' + esc(label) + '</span>' +
      '<span class="pbar" style="flex:1;max-width:220px"><i style="width:' + w + '%' +
      (color ? ';background:' + color : '') + '"></i></span>' +
      '<span style="width:88px;text-align:right;font-variant-numeric:tabular-nums">' +
      (score == null ? '<span class="dim">不可用</span>' : '<b>' + num(score, 1) + '</b>') + '</span>' +
      '<span class="st-mini" style="flex:1;min-width:120px">' + esc(text || '') + '</span></div>';
  }

  // ---------- 迷你 K 线 ----------
  function drawMiniChart() {
    var cv = document.getElementById('stChart');
    if (!cv || !S.data) return;
    var kl = S.data.kline || [];
    if (!kl.length) return;
    var box = cv.parentNode;
    var w = Math.max(320, box.clientWidth || 600);
    var h = 200;
    var dpr = window.devicePixelRatio || 1;
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
    cv.style.width = w + 'px';
    cv.style.height = h + 'px';
    var g = cv.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.fillStyle = '#0c0c0c';
    g.fillRect(0, 0, w, h);
    var padL = 8, padR = 10, padT = 12, padB = 18;
    var plotW = w - padL - padR;
    var plotH = h - padT - padB;
    var vals = [];
    kl.forEach(function (k) {
      vals.push(k.h, k.l);
      if (k.ma5 != null) vals.push(k.ma5);
      if (k.ma20 != null) vals.push(k.ma20);
    });
    var mn = Math.min.apply(null, vals);
    var mx = Math.max.apply(null, vals);
    if (!(mx > mn)) mx = mn + 1;
    var pad = (mx - mn) * 0.04;
    mn -= pad;
    mx += pad;
    function y(v) { return padT + (mx - v) / (mx - mn) * plotH; }
    var n = kl.length;
    var step = plotW / n;
    var bw = Math.max(1.5, Math.min(9, step * 0.62));
    kl.forEach(function (k, i) {
      var cx = padL + step * (i + 0.5);
      var up = k.c >= k.o;
      var col = up ? '#ff3b30' : '#00b050';
      g.strokeStyle = col;
      g.fillStyle = col;
      g.lineWidth = 1;
      g.beginPath();
      g.moveTo(cx, y(k.h));
      g.lineTo(cx, y(k.l));
      g.stroke();
      var yo = y(k.o), yc = y(k.c);
      var top = Math.min(yo, yc);
      g.fillRect(cx - bw / 2, top, bw, Math.max(1, Math.abs(yc - yo)));
    });
    function line(key, color) {
      g.strokeStyle = color;
      g.lineWidth = 1;
      g.beginPath();
      var started = false;
      kl.forEach(function (k, i) {
        var v = k[key];
        if (v == null) return;
        var cx = padL + step * (i + 0.5);
        var yy = y(v);
        if (!started) { g.moveTo(cx, yy); started = true; } else g.lineTo(cx, yy);
      });
      g.stroke();
    }
    line('ma5', '#e0b050');
    line('ma20', '#4e8ff1');
    g.fillStyle = '#7a7a7a';
    g.font = '10px sans-serif';
    g.fillText(num(mx, 2), padL + 2, padT + 9);
    g.fillText(num(mn, 2), padL + 2, h - padB - 2);
    g.fillText(String(kl[0].date || ''), padL + 2, h - 4);
    var last = String(kl[n - 1].date || '');
    g.fillText(last, w - padR - g.measureText(last).width, h - 4);
  }

  // ---------- 结论卡 ----------
  function cardAdvice(d) {
    var b = d.basic || {}, a = d.advice || {}, lim = d.limit || {};
    var vc = VERDICT_COLOR[a.verdict] || '#4e8ff1';
    var h = '<div class="card" style="margin-bottom:10px;border-left:3px solid ' + vc + '">';
    h += '<div class="st-card-h">';
    h += '<div class="st-big">' + esc(b.name) + ' <span class="st-mini">' + esc(b.code) + '</span></div>';
    h += '<div class="st-big ' + sgn(b.pct_chg) + '">' + num(b.close, 2) +
      ' <span style="font-size:14px">' + pct(b.pct_chg) + '</span></div>';
    h += '<div>';
    if (lim.is_limit_up) {
      h += '<span class="st-tag up">' + (lim.boards > 1 ? lim.boards + ' 连板' : '涨停') + '</span>';
    }
    if (lim.broken) h += '<span class="st-tag warn">炸板</span>';
    else if (lim.touched && !lim.is_limit_up) h += '<span class="st-tag warn">曾触涨停</span>';
    if (lim.is_limit_down) h += '<span class="st-tag down">跌停</span>';
    if (b.is_st) h += '<span class="st-tag warn">ST</span>';
    if (b.intraday) h += '<span class="st-tag ok">盘中实时</span>';
    if (d.sources && d.sources.daily && d.sources.daily.stale_vs_market) {
      h += '<span class="st-tag warn">日线落后于全市场</span>';
    }
    h += '<span class="st-tag">数据 ' + esc(b.date || '') + '</span>';
    h += '</div></div>';

    h += '<div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin:10px 0">';
    h += '<span class="st-verdict" style="color:' + vc + ';border-color:' + vc + '">' + esc(a.verdict || '—') + '</span>';
    h += '<div><div class="st-mini">综合评分</div><b class="st-big">' + num(a.score, 1) + '</b><span class="st-mini"> / 100</span></div>';
    h += '<div><div class="st-mini">置信度</div><b>' + esc(a.confidence_cn || a.confidence || '—') + '</b></div>';
    h += '<div><div class="st-mini">风格</div><b>' + esc(a.style || '—') + '</b></div>';
    if (a.weights_used != null && Number(a.weights_used) < 100) {
      h += '<div class="st-mini">可用维度权重 ' + num(a.weights_used, 0) + '%（缺失维度已按剩余权重归一化）</div>';
    }
    h += '</div>';

    // 操作要点
    var bz = a.buy_zone || {}, sl = a.stop_loss || {}, tg = a.target || {};
    h += '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:8px;margin:8px 0">';
    h += '<div style="background:var(--panel2);border:1px solid var(--line);padding:7px 9px"><div class="st-mini">参考买点 / 介入条件</div><div>' +
      esc(bz.text || '—') + '</div></div>';
    h += '<div style="background:var(--panel2);border:1px solid var(--line);padding:7px 9px"><div class="st-mini">止损 / 失效条件</div><div>' +
      esc(sl.text || '—') + '</div></div>';
    h += '<div style="background:var(--panel2);border:1px solid var(--line);padding:7px 9px"><div class="st-mini">目标 / 压力位</div><div>' +
      esc(tg.text || '—') + '</div></div>';
    h += '<div style="background:var(--panel2);border:1px solid var(--line);padding:7px 9px"><div class="st-mini">仓位提示</div><div>' +
      esc(a.position || '—') + '</div></div>';
    h += '</div>';

    // 五维
    h += '<div style="margin-top:8px"><div class="st-mini" style="margin-bottom:2px">五维评分（0~100，缺失维度不参与加权）</div>';
    (a.dims || []).forEach(function (x) {
      var s = x.available ? x.score : null;
      h += bar(x.name + '（' + num(x.weight, 0) + '%）', s, x.available ? '' : (x.note || '数据缺失'), vc);
    });
    h += '</div>';

    // 理由 / 风险 / 失效
    h += '<div class="row" style="margin-top:10px">';
    h += '<div style="flex:1;min-width:260px"><div class="st-mini"><b style="color:var(--hi)">看多 / 关注理由</b></div><ul class="st-ul">' +
      ((a.reasons || []).length ? a.reasons.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') : '<li class="dim">无</li>') + '</ul></div>';
    h += '<div style="flex:1;min-width:260px"><div class="st-mini"><b style="color:var(--hi)">风险提示</b></div><ul class="st-ul st-warn-li">' +
      ((a.risks || []).length ? a.risks.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') : '<li class="dim">无</li>') + '</ul></div>';
    h += '<div style="flex:1;min-width:260px"><div class="st-mini"><b style="color:var(--hi)">失效 / 放弃条件</b></div><ul class="st-ul">' +
      ((a.invalidations || []).length ? a.invalidations.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') : '<li class="dim">无</li>') + '</ul></div>';
    h += '</div>';

    // 次日情景
    h += '<div style="margin-top:10px"><div class="st-mini" style="margin-bottom:4px"><b style="color:var(--hi)">次日情景应对</b>（T+1：当日买入次日才能卖）</div>';
    h += '<table><thead><tr><th style="width:130px">情形</th><th style="text-align:left">应对</th></tr></thead><tbody>';
    (a.next_day || []).forEach(function (x) {
      h += '<tr><td>' + esc(x.label) + '</td><td style="text-align:left">' + esc(x.action) + '</td></tr>';
    });
    h += '</tbody></table></div>';

    h += '<div class="st-mini" style="margin-top:10px;line-height:1.7">' + esc(a.disclaimer || '以上分析不构成投资建议。') + '</div>';
    return h + '</div>';
  }

  // ---------- 市场环境卡 ----------
  function cardMarket(d) {
    var m = d.market || {}, st = m.state || {}, src = (d.sources || {}).autosel || {};
    var fm = ((d.signals || {}).formulas || {}).preset_market || {};
    var h = '<div class="card" style="flex:1;min-width:300px;margin-bottom:10px"><h3>市场环境 <em>情绪模型 · ' + esc(m.trade_date || '—') + '</em></h3>';
    h += kv2([
      ['情绪温度分', num(st.score, 1), sgn(st.direction_3d)],
      ['情绪状态', st.state_cn || '—', '', 'font-size:16px'],
      ['3日方向', num(st.direction_3d, 1), sgn(st.direction_3d)],
      ['置信度', st.confidence === 'low' ? 'low（降级）' : (st.confidence || '—')],
      ['连板高度', num((st.ladder || {}).max_height, 0)],
      ['涨停 / 炸板率', num((st.market || {}).limit_up, 0) + ' / ' + num((st.market || {}).broken_rate, 1) + '%'],
      ['允许开仓', st.allow_tradeable ? '允许' : '关闭（只给观察池）', st.allow_tradeable ? 'up' : 'down'],
      ['出单状态', m.status_text || m.status || '—'],
      ['本次路由公式', (m.route || []).join(' / ') || '—']
    ]);
    if (st.state_desc) h += '<div class="st-mini" style="margin-top:8px">' + esc(st.state_desc) + '</div>';
    if (m.trade_date && d.basic && m.trade_date !== d.basic.date) {
      h += '<div class="st-mini st-alert" style="margin-top:6px">自动选股结果日期 ' + esc(m.trade_date) +
        ' 落后于个股日线 ' + esc(d.basic.date) + '，情绪结论可能滞后。</div>';
    }
    if (src && src.ok === false) h += '<div class="st-mini st-alert">自动选股数据不可用：' + esc(src.error || src.note || '') + '</div>';
    var fk = Object.keys(fm);
    if (fk.length) {
      h += '<div class="st-mini" style="margin-top:8px">全市场预设公式命中（' + esc((d.signals.formulas || {}).preset_date || '') + '）：' +
        fk.map(function (k) { return esc(k) + ' ' + esc(String(fm[k])) + ' 只'; }).join('；') + '</div>';
    }
    return h + '</div>';
  }

  // ---------- 个股强度与板块 ----------
  function cardStrength(d) {
    var st = d.strength || {}, lim = d.limit || {}, sec = d.sector || {}, b = d.basic || {};
    var h = '<div class="card" style="flex:1;min-width:300px;margin-bottom:10px"><h3>个股强度 · 涨停基因 <em>日线现算</em></h3>';
    h += kv2([
      ['连板数', lim.boards || 0, lim.boards > 0 ? 'up' : ''],
      ['今日涨停', lim.is_limit_up ? '是' : '否', lim.is_limit_up ? 'up' : ''],
      ['炸板', lim.broken ? '是' : '否', lim.broken ? 'down' : ''],
      ['距涨停价', pct(lim.dist_limit_up_pct), ''],
      ['涨停幅度', num(lim.limit_pct, 0) + '%'],
      ['次日涨停价', num(lim.next_limit_price, 2)],
      ['近5日涨幅', pct(st.chg5), sgn(st.chg5)],
      ['近10日涨幅', pct(st.chg10), sgn(st.chg10)],
      ['近20日涨幅', pct(st.chg20), sgn(st.chg20)],
      ['近60日涨幅', pct(st.chg60), sgn(st.chg60)],
      ['20日位置', num(st.pos20, 1), '', ''],
      ['60日位置', num(st.pos60, 1)],
      ['距20日高点', pct(st.dist_high20_pct), sgn(st.dist_high20_pct)],
      ['量比', num(st.vol_ratio, 2)],
      ['振幅', num(st.amplitude, 2) + '%'],
      ['换手率', num(b.turnover_rate, 2) + '%'],
      ['相对板块(5日)', pct(st.rel_sector), sgn(st.rel_sector)],
      ['行业内排名', st.rank_in_block ? (st.rank_in_block + '/' + num(st.peers_total, 0)) : '—']
    ]);
    h += '<div class="st-mini" style="margin-top:8px">MA5 ' + num(st.ma5, 2) + ' · MA10 ' + num(st.ma10, 2) +
      ' · MA20 ' + num(st.ma20, 2) + ' · MA60 ' + num(st.ma60, 2) +
      ' · 乖离 MA10 ' + pct(st.dev_ma10) + ' / MA20 ' + pct(st.dev_ma20) + '</div>';

    var p = sec.primary;
    h += '<div style="margin-top:10px;border-top:1px solid var(--line);padding-top:8px">';
    h += '<div class="st-mini"><b style="color:var(--hi)">主板块</b>' +
      (sec.rank_in_block && sec.peers_total ? ' · 板块内涨幅排名 ' + sec.rank_in_block + '/' + sec.peers_total +
        (sec.peers_date ? '（面板 ' + esc(sec.peers_date) + '）' : '') : '') +
      (sec.limit_up_count != null ? ' · 板块内涨停 ' + sec.limit_up_count + ' 家' : '') + '</div>';
    if (p) {
      h += kv2([
        ['主板块', p.name || '—', '', 'font-size:15px'],
        ['板块当日涨幅', pct(p.pct), sgn(p.pct)],
        ['主板块涨幅排名', (p.rank ? p.rank + '/' + p.total + '（所属板块内）' : '—')],
        ['5日 / 20日', pct(p.chg5) + ' / ' + pct(p.chg20)],
        ['板块主力净流入', p.main_net_yi != null ? num(p.main_net_yi, 2) + ' 亿' : '—', sgn(p.main_net_yi)],
        ['资金流排名', p.flow_rank ? ('第 ' + p.flow_rank) : '—'],
        ['板块龙头', p.lead_name ? p.lead_name + ' ' + pct(p.lead_pct) : '—'],
        ['板块内涨停', sec.limit_up_count != null ? (sec.limit_up_count + ' / ' + num(sec.peers_total, 0)) : '—']
      ]);
    } else {
      h += '<div class="st-mini dim">暂无板块归属或板块数据（' + esc(sec.error || sec.sectors_error || 'block_members 缺失') + '）</div>';
    }
    if ((sec.matched || []).length) {
      h += '<div class="st-sec" style="margin-top:6px"><table><thead><tr><th>所属板块</th><th>类型</th><th>涨幅%</th>' +
        '<th>5日%</th><th>20日%</th><th>位置20</th><th>成交额</th></tr></thead><tbody>';
      sec.matched.slice(0, 12).forEach(function (x) {
        h += '<tr><td>' + esc(x.name) + '</td><td class="dim">' + esc(KIND_CN[x.kind] || x.kind || '') + '</td>' +
          '<td class="' + sgn(x.pct) + '">' + num(x.pct, 2) + '</td>' +
          '<td class="' + sgn(x.chg5) + '">' + num(x.chg5, 2) + '</td>' +
          '<td class="' + sgn(x.chg20) + '">' + num(x.chg20, 2) + '</td>' +
          '<td class="dim">' + num(x.pos20, 1) + '</td>' +
          '<td class="dim">' + num(x.amount, 2) + '</td></tr>';
      });
      h += '</tbody></table></div>';
    }
    if ((sec.limit_up_peers || []).length) {
      h += '<div class="st-mini" style="margin-top:8px">板块内涨停标的：' +
        sec.limit_up_peers.map(function (x) {
          return '<a class="klink st-go" data-code="' + esc(x.code) + '">' + esc(x.name) + '</a>';
        }).join('、') + '</div>';
    }
    if ((sec.top_gainers || []).length) {
      h += '<div class="st-mini" style="margin-top:4px">板块内涨幅前排：' +
        sec.top_gainers.map(function (x) {
          return '<a class="klink st-go" data-code="' + esc(x.code) + '">' + esc(x.name) + '</a> ' + pct(x.pct_chg, 1);
        }).join('、') + '</div>';
    }
    if ((sec.blocks || []).length) {
      h += '<details style="margin-top:6px"><summary class="st-mini" style="cursor:pointer">所属概念/指数全部 ' +
        sec.blocks_total + ' 个</summary><div style="margin-top:4px">' +
        sec.blocks.map(function (x) { return '<span class="st-tag">' + esc(x) + '</span>'; }).join('') + '</div></details>';
    }
    h += '</div>';
    return h + '</div>';
  }

  // ---------- 技术面卡 ----------
  function cardTech(d) {
    var sg = d.signals || {}, p = sg.panel || {}, ts = sg.techsel || [], lim = d.limit || {};
    var src = (d.sources || {}).panel || {};
    var h = '<div class="card" style="flex:1;min-width:300px;margin-bottom:10px"><h3>技术面 <em>面板截面 ' +
      esc(sg.panel_date || '—') + (src.stale ? '（落后于日线）' : '') + '</em></h3>';
    if (sg.panel) {
      h += kv2([
        ['MA5 / MA10', num(p.MA5, 2) + ' / ' + num(p.MA10, 2)],
        ['MA20 / MA60', num(p.MA20, 2) + ' / ' + num(p.MA60, 2)],
        ['DIF / DEA', num(p.DIF, 3) + ' / ' + num(p.DEA, 3)],
        ['MACD', num(p.MACD, 3), sgn(p.MACD)],
        ['K / D / J', num(p.K, 1) + ' / ' + num(p.D, 1) + ' / ' + num(p.J, 1)],
        ['面板量比', num(p.volume_ratio, 2)],
        ['面板换手%', num(p.turnover_rate, 2)],
        ['pos20 / pos60', num(p.pos20, 1) + ' / ' + num(p.pos60, 1)],
        ['乖离 MA10 / MA20', pct(p.dev_ma10) + ' / ' + pct(p.dev_ma20)]
      ]);
    } else {
      h += '<div class="st-mini dim">面板截面暂无该股（' + esc((d.sources || {}).panel && d.sources.panel.note || '') + '）</div>';
    }
    if (d.strength && d.strength.macd) {
      h += '<div class="st-mini" style="margin-top:6px">日线现算：MACD DIF ' + num(d.strength.macd.dif, 3) +
        ' / DEA ' + num(d.strength.macd.dea, 3) + ' / 柱 ' + num(d.strength.macd.macd, 3) +
        '；KDJ K ' + num((d.strength.kdj || {}).k, 1) + ' D ' + num((d.strength.kdj || {}).d, 1) +
        ' J ' + num((d.strength.kdj || {}).j, 1) + '</div>';
    }

    var bull = ts.filter(function (x) { return x.bias === 'bull'; });
    var bear = ts.filter(function (x) { return x.bias === 'bear'; });
    var other = ts.filter(function (x) { return x.bias !== 'bull' && x.bias !== 'bear'; });
    h += '<div style="margin-top:10px;border-top:1px solid var(--line);padding-top:8px">';
    h += '<div class="st-mini"><b style="color:var(--hi)">技术信号</b>（共 ' + ts.length + ' 条，鼠标悬停看说明）</div>';
    h += '<div style="margin-top:4px">';
    if (!ts.length) h += '<span class="st-mini dim">当日无命中信号</span>';
    bull.forEach(function (x) {
      h += '<span class="st-signal bull" title="' + esc(x.group + '：' + (x.desc || '')) + '">' + esc(x.name) + '</span>';
    });
    bear.forEach(function (x) {
      h += '<span class="st-signal bear" title="' + esc(x.group + '：' + (x.desc || '')) + '">' + esc(x.name) + '</span>';
    });
    other.forEach(function (x) {
      h += '<span class="st-signal" title="' + esc(x.group + '：' + (x.desc || '')) + '">' + esc(x.name) + '</span>';
    });
    h += '</div>';
    h += '<div class="st-mini" style="margin-top:4px">偏多 ' + bull.length + ' 条 · 偏空 ' + bear.length +
      ' 条 · 其他 ' + other.length + ' 条</div>';
    h += '</div>';

    h += '<div style="margin-top:10px"><div class="st-mini" style="margin-bottom:4px"><b style="color:var(--hi)">近60日K线</b>（红涨绿跌 · 黄线 MA5 · 蓝线 MA20）</div>';
    h += '<div class="kchart" style="height:200px"><canvas id="stChart" height="200"></canvas></div></div>';
    return h + '</div>';
  }

  // ---------- 策略与公式卡 ----------
  function cardStrategy(d) {
    var sg = d.signals || {}, a = sg.autosel, f = sg.formulas || {};
    var h = '<div class="card" style="margin-bottom:10px"><h3>策略与公式 <em>自动选股名单 · 策略公式 · 预设公式</em></h3>';
    if (a) {
      h += '<div class="st-kv2" style="margin-bottom:6px">';
      h += '<div>名单状态<b>' + (a.in_pick ? '推荐（picks）' : (a.in_watch ? '观察（watch）' : '未入名单')) +
        (a.stale ? ' · 滞后' : '') + '</b></div>';
      h += '<div>选股日<b>' + esc(a.trade_date || '—') + '</b></div>';
      h += '<div>级别<b>' + esc(a.grade || '—') + '</b></div>';
      h += '<div>自动选股得分<b>' + num(a.score, 1) + '</b></div>';
      h += '<div>入选价 / 收盘<b>' + num(a.entry_close, 2) + ' / ' + num(a.close, 2) + '</b></div>';
      h += '<div>当日涨跌<b class="' + sgn(a.pct_chg) + '" style="color:inherit">' + pct(a.pct_chg) + '</b></div>';
      h += '<div>换手 / 成交额<b>' + num(a.turnover_rate, 2) + '% / ' + num(a.amount_yi, 2) + ' 亿</b></div>';
      h += '<div>主板块<b>' + esc(a.sector || '—') + (a.sector_score != null ? '（强度 ' + num(a.sector_score, 1) + '）' : '') + '</b></div>';
      h += '<div>命中公式<b>' + esc((a.formulas || []).join(' / ') || '—') + '</b></div>';
      h += '<div>预设公式<b>' + esc((a.preset_hits || []).join(' / ') || '—') + '</b></div>';
      h += '<div>命中数 / 加分<b>' + num(a.hit_count, 0) + ' / ' + num(a.bonus, 1) + '</b></div>';
      h += '</div>';
      var dims = a.dims || {};
      h += '<div class="st-mini" style="margin-bottom:2px">自动选股五维</div>';
      ['trend', 'volume', 'position', 'sector', 'crowd'].forEach(function (k) {
        if (dims[k] != null) h += bar(DIM_CN[k] || k, dims[k], '');
      });
      if ((a.reasons || []).length) {
        h += '<div class="st-mini" style="margin-top:6px"><b style="color:var(--hi)">入选理由</b></div><ul class="st-ul">' +
          a.reasons.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>';
      }
      if (a.invalidate_if) {
        h += '<div class="st-mini" style="margin-top:6px"><b style="color:var(--hi)">失效条件</b>：' + esc(a.invalidate_if) + '</div>';
      }
    } else {
      h += '<div class="st-mini dim">该股未进入当日自动选股 picks / watch 名单。</div>';
    }

    h += '<div style="margin-top:10px;border-top:1px solid var(--line);padding-top:8px">';
    h += '<div class="st-mini"><b style="color:var(--hi)">策略公式命中</b>（共 ' + num(f.total, 0) + ' 条）</div>';
    if ((f.hits || []).length) {
      h += '<div style="margin-top:4px">' + f.hits.map(function (x) {
        return '<span class="st-tag up">' + esc(x.name || x.key) + '</span>';
      }).join('') + '</div>';
    } else {
      h += '<div class="st-mini dim">未命中策略公式</div>';
    }
    h += '<div class="st-mini" style="margin-top:6px"><b style="color:var(--hi)">预设公式命中</b>（' + esc(f.preset_date || '') + '）</div>';
    if ((f.preset || []).length) {
      h += '<div style="margin-top:4px">' + f.preset.map(function (x) {
        return '<span class="st-tag warn">' + esc(x) + '</span>';
      }).join('') + '</div>';
    } else {
      h += '<div class="st-mini dim">未命中预设公式（主信号 / 五项共振）</div>';
    }
    h += '</div>';
    return h + '</div>';
  }

  // ---------- 资金与消息卡 ----------
  function subBlock(title, avail, note, content) {
    var h = '<div style="margin-top:10px;border-top:1px solid var(--line);padding-top:8px">';
    h += '<div class="st-mini"><b style="color:var(--hi)">' + esc(title) + '</b> ' +
      (avail ? '<span class="st-tag ok">可用</span>' : '<span class="st-tag">暂无</span>') + '</div>';
    if (!avail) {
      h += '<div class="st-mini dim" style="margin-top:3px">' + esc(note || '暂无数据') + '</div>';
    } else {
      h += content || '';
    }
    return h + '</div>';
  }

  function cardFunds(d) {
    var fn = d.funds_news || {};
    var h = '<div class="card" style="margin-bottom:10px"><h3>资金与消息 <em>缺失项不影响规则结论</em></h3>';
    var row = '<div class="row">';

    // 龙虎榜
    var lhb = fn.lhb || {};
    var c = '';
    if ((lhb.records || []).length) {
      c += '<div class="st-sec"><table><thead><tr><th>日期</th><th style="text-align:left">上榜原因</th><th>涨跌%</th>' +
        '<th>净买(万)</th><th>换手%</th><th>机构净买(万)</th></tr></thead><tbody>';
      lhb.records.forEach(function (r) {
        c += '<tr><td>' + esc(r.date || '') + '</td><td style="text-align:left">' + esc(r.reason || '') + '</td>' +
          '<td class="' + sgn(r.change_pct) + '">' + num(r.change_pct, 2) + '</td>' +
          '<td class="' + sgn(r.net_buy_wan) + '">' + num(r.net_buy_wan, 0) + '</td>' +
          '<td>' + num(r.turnover_pct, 2) + '</td>' +
          '<td class="' + sgn(r.inst_net_wan) + '">' + num(r.inst_net_wan, 0) + '</td></tr>';
      });
      c += '</tbody></table></div>';
      var r0 = lhb.records[0] || {};
      if ((r0.top_buy || []).length || (r0.top_sell || []).length) {
        c += '<div class="st-mini" style="margin-top:4px">最近 ' + esc(r0.date || '') + ' 买方席位：' +
          (r0.top_buy || []).map(function (x) { return esc(x.name || x); }).join('、') + '</div>';
        c += '<div class="st-mini">卖方席位：' + (r0.top_sell || []).map(function (x) { return esc(x.name || x); }).join('、') + '</div>';
      }
    } else if (lhb.available && lhb.note) {
      c = '<div class="st-mini dim">' + esc(lhb.note) + '</div>';
    }
    row += '<div style="flex:1;min-width:300px">' + subBlock('龙虎榜（近 ' + num(lhb.count, 0) + ' 条）', lhb.available, lhb.note, c) + '</div>';

    // 预警
    var al = fn.alerts || {};
    var ca = '';
    if ((al.items || []).length) {
      ca += '<ul class="st-ul">';
      al.items.forEach(function (x) {
        ca += '<li>' + esc(x.date || '') + ' · ' + esc(x.config_name || x.type || '') + '：' + esc(x.title || x.detail || '') + '</li>';
      });
      ca += '</ul>';
    }
    row += '<div style="flex:1;min-width:300px">' + subBlock('预警中心命中（' + num(al.count, 0) + ' 条）', al.available, al.note, ca) + '</div>';

    // 两融
    var mg = fn.margin || {};
    var cm = extraAvail(mg) ? kv2([
      ['近5日融资净买', mg.netbuy5 != null ? num(mg.netbuy5 / 1e4, 0) + ' 万' : '—', sgn(mg.netbuy5)],
      ['近10日融资净买', mg.netbuy10 != null ? num(mg.netbuy10 / 1e4, 0) + ' 万' : '—', sgn(mg.netbuy10)],
      ['融资余额', mg.rzye != null ? num(mg.rzye / 1e8, 2) + ' 亿' : '—'],
      ['缓存日期', mg.date || '—']
    ]) : '';
    row += '<div style="flex:1;min-width:260px">' + subBlock('融资融券' + (mg.available ? '' : ''), mg.available, mg.note, cm) + '</div>';
    row += '</div>';

    h += row;

    h += '<div class="row">';
    // 研报
    var rtg = fn.ratings || {};
    var cr = '';
    if ((rtg.items || []).length) {
      cr += '<ul class="st-ul">';
      rtg.items.slice(0, 8).forEach(function (x) {
        cr += '<li>' + esc(x.publish_date || '') + ' · ' + esc(x.org || '') + ' · <b>' + esc(x.rating || '') + '</b>' +
          (x.rating_change ? '（' + esc(x.rating_change) + '）' : '') + ' ' + esc(x.title || '') + '</li>';
      });
      cr += '</ul>';
    }
    h += '<div style="flex:1;min-width:300px">' + subBlock('研报评级（' + num(rtg.count, 0) + ' 条）', rtg.available, rtg.note, cr) + '</div>';

    // 公告
    var an = fn.announcements || {};
    var cn = '';
    if ((an.items || []).length) {
      cn += '<ul class="st-ul">';
      an.items.slice(0, 8).forEach(function (x) {
        cn += '<li>' + esc(x.date || '') + ' · ' + esc(x.title || '') +
          ((x.events || []).length ? ' <span class="st-mini">[' + esc(x.events.map(function (e) { return e.name || e; }).join('/')) + ']</span>' : '') + '</li>';
      });
      cn += '</ul>';
    }
    h += '<div style="flex:1;min-width:300px">' + subBlock('公告（' + num(an.count, 0) + ' 条）', an.available, an.note, cn) + '</div>';

    // 调研
    var sv = fn.survey || {};
    var cs = '';
    if ((sv.items || []).length) {
      cs += '<ul class="st-ul">';
      sv.items.slice(0, 8).forEach(function (x) {
        cs += '<li>' + esc(x.date || '') + ' · ' + esc(x.org_type || '') + ' ' + esc(x.org_name || '') +
          '（' + num(x.num_orgs, 0) + ' 家）</li>';
      });
      cs += '</ul>';
    }
    h += '<div style="flex:1;min-width:300px">' + subBlock('机构调研（' + num(sv.count, 0) + ' 条）', sv.available, sv.note, cs) + '</div>';
    h += '</div>';

    h += '<div class="row">';
    // 解禁
    var uk = fn.unlock || {};
    var cuk = '';
    if ((uk.items || []).length) {
      cuk += '<ul class="st-ul">';
      uk.items.slice(0, 8).forEach(function (x) {
        cuk += '<li>' + esc(x.float_date || '') + ' · 解禁 <b>' + num(x.float_share_wan, 0) + '</b> 万股（占总股本 ' +
          num(x.float_ratio, 2) + '%）' +
          (x.holders ? ' <span class="st-mini dim">' + esc(String(x.holders).slice(0, 36)) + '</span>' : '') + '</li>';
      });
      cuk += '</ul>';
    } else if (uk.available) {
      cuk = '<div class="st-mini dim">未来 90 天内无该股解禁记录</div>';
    }
    h += '<div style="flex:1;min-width:300px">' + subBlock('解禁（' + num(uk.count, 0) + ' 条）', uk.available, uk.note, cuk) + '</div>';

    // 回购
    var rp = fn.repurchase || {};
    var crp = '';
    if ((rp.items || []).length) {
      crp += '<ul class="st-ul">';
      rp.items.slice(0, 8).forEach(function (x) {
        crp += '<li>' + esc(x.ann_date || '') + ' · ' + esc(x.proc || '') + ' · 金额 <b>' + num(x.amount_wan, 0) + '</b> 万元' +
          (x.vol ? ' · ' + num(x.vol / 1e4, 1) + ' 万股' : '') + '</li>';
      });
      crp += '</ul>';
    } else if (rp.available) {
      crp = '<div class="st-mini dim">近期无该股回购记录</div>';
    }
    h += '<div style="flex:1;min-width:300px">' + subBlock('回购（' + num(rp.count, 0) + ' 条）', rp.available, rp.note, crp) + '</div>';

    // 增减持
    var ht = fn.holdertrade || {};
    var cht = '';
    if ((ht.items || []).length) {
      cht += '<ul class="st-ul">';
      ht.items.slice(0, 8).forEach(function (x) {
        var isIn = x.in_de === 'IN';
        cht += '<li>' + esc(x.ann_date || '') + ' · <span class="' + (isIn ? 'up' : 'down') + '">' +
          (isIn ? '增持' : '减持') + ' ' + num(Math.abs(Number(x.change_ratio) || 0), 2) + '%</span> · ' +
          esc(x.holder_name || '') + '</li>';
      });
      cht += '</ul>';
    } else if (ht.available) {
      cht = '<div class="st-mini dim">近期无该股股东增减持记录</div>';
    }
    h += '<div style="flex:1;min-width:300px">' + subBlock('股东增减持（' + num(ht.count, 0) + ' 条）', ht.available, ht.note, cht) + '</div>';

    // 质押
    var pg = fn.pledge || {};
    var cpg = '';
    if (pg.item) {
      cpg = kv2([
        ['质押比例', num(pg.item.pledge_ratio, 2) + '%'],
        ['质押笔数', num(pg.item.pledge_count, 0)],
        ['无限售质押(万股)', num(pg.item.unrest_pledge, 0)],
        ['总股本(万股)', num(pg.item.total_share, 0)],
        ['截止日', pg.item.end_date || '—']
      ]);
    } else if (pg.available) {
      cpg = '<div class="st-mini dim">近期无该股质押记录</div>';
    }
    h += '<div style="flex:1;min-width:260px">' + subBlock('质押（' + (pg.item ? '有记录' : '0 条') + '）', pg.available, pg.note, cpg) + '</div>';
    h += '</div>';

    h += '<div class="row">';
    // 短线精灵
    var sp = fn.spirit || {};
    var csp = '';
    if ((sp.events || []).length) {
      var counts = sp.counts || {};
      csp += '<div style="margin-top:3px">' + Object.keys(counts).map(function (k) {
        return '<span class="st-tag">' + esc(k) + ' ' + esc(String(counts[k])) + '</span>';
      }).join('') + '</div>';
      csp += '<div class="st-sec" style="margin-top:4px"><table><thead><tr><th>时间</th><th>类型</th><th>价格</th><th>涨幅%</th><th>说明</th></tr></thead><tbody>';
      sp.events.forEach(function (x) {
        csp += '<tr><td>' + esc(x.time || '') + '</td><td>' + esc(x.type_name || '') + '</td>' +
          '<td>' + num(x.price, 2) + '</td><td class="' + sgn(x.pct1) + '">' + num(x.pct1, 2) + '</td>' +
          '<td class="dim" style="text-align:left">' + esc(x.detail || '') + '</td></tr>';
      });
      csp += '</tbody></table></div>';
    }
    h += '<div style="flex:1;min-width:300px">' + subBlock('短线精灵异动（' + num(sp.count, 0) + ' 条）', sp.available, sp.note, csp) + '</div>';

    // TPO
    var pf = fn.profile || {};
    var cpf = extraAvail(pf) ? kv2([
      ['POC', num(pf.poc, 2)],
      ['价值区', num(pf.val, 2) + ' ~ ' + num(pf.vah, 2)],
      ['初始平衡', num(pf.ib_low, 2) + ' ~ ' + num(pf.ib_high, 2)],
      ['日内区间', num(pf.price_low, 2) + ' ~ ' + num(pf.price_high, 2)],
      ['向上/向下扩展', num(pf.ext_up, 2) + ' / ' + num(pf.ext_down, 2)],
      ['总 TPO', num(pf.total_tpo, 0)]
    ]) : '';
    h += '<div style="flex:1;min-width:260px">' + subBlock('四度空间 TPO' + (pf.date ? '（' + pf.date + '）' : ''), extraAvail(pf), pf.note, cpf) + '</div>';
    h += '</div>';

    return h + '</div>';
  }

  function extraAvail(x) {
    if (!x || !x.available) return false;
    return Object.keys(x).some(function (k) {
      return ['available', 'note', 'date'].indexOf(k) === -1 && x[k] != null;
    });
  }

  // ---------- 数据源状态卡 ----------
  function cardSources(d) {
    var src = d.sources || {};
    var h = '<div class="card" style="margin-bottom:10px"><h3>数据源状态 <em>缺失项已降级，不影响结论输出</em></h3><div>';
    var missing = [];
    Object.keys(SRC_CN).forEach(function (k) {
      var s = src[k];
      if (!s) return;
      var ok = !!s.ok;
      var label = SRC_CN[k];
      var date = s.date || s.trade_date || '';
      if (ok) {
        h += '<span class="st-tag ok" title="' + esc(date) + '">' + esc(label) + (date ? ' ' + esc(date) : '') + '</span>';
      } else {
        h += '<span class="st-tag warn" title="' + esc(s.note || s.error || '') + '">' + esc(label) + ' 缺失</span>';
        if (s.note || s.error) missing.push(label + '：' + (s.note || s.error));
      }
    });
    h += '</div>';
    if (missing.length) {
      h += '<ul class="st-ul st-mini">';
      missing.forEach(function (x) { h += '<li>' + esc(x) + '</li>'; });
      h += '</ul>';
    }
    return h + '</div>';
  }

  // ---------- AI 点评卡 ----------
  function aiCardInner() {
    var ai = S.ai;
    var h = '';
    var prov = ai.providers;
    if (!prov) {
      h += '<div class="st-mini dim">正在读取 AI 配置…</div>';
    } else if (!prov.ok) {
      h += '<div class="st-mini st-alert">读取 AI 配置失败：' + esc(prov.error || '') + '</div>';
    } else if (!(prov.configured || []).length) {
      h += '<div class="st-mini" style="line-height:1.8">未配置 AI 供应商（不影响上方规则结论）。<br>' +
        '<a class="klink" href="#/aiconfig">前往「AI 配置」页面</a>填写 API Key（保存后立即生效，无需重启 pyapi）。<br>' +
        '支持供应商：' +
        ((prov.missing || []).map(function (m) { return '<span class="st-tag">' + esc(m.label) + ' · ' + esc(m.key_env) + '</span>'; }).join('')) +
        (prov.hint ? '<br><span class="dim">' + esc(prov.hint) + '</span>' : '') + '</div>';
    } else {
      h += '<div class="st-bar" style="margin-bottom:6px">';
      h += '<label class="st-mini">供应商 <select id="stAiProv" class="kinput" style="width:auto;height:26px">';
      prov.configured.forEach(function (p) {
        h += '<option value="' + esc(p.name) + '"' + (ai.provider === p.name ? ' selected' : '') + '>' +
          esc(p.label || p.name) + ' · ' + esc(p.model || '') + '</option>';
      });
      h += '</select></label>';
      ['summary', 'plan', 'risk'].forEach(function (m) {
        h += '<button class="btn' + (ai.mode === m ? ' on' : '') + '" data-ai-mode="' + m + '"' + (ai.busy ? ' disabled' : '') + '>' +
          esc(MODE_CN[m]) + '</button>';
      });
      h += '<span class="ksep"></span>';
      h += '<input class="kinput" id="stAiQ" style="width:260px;height:26px" placeholder="追问，例如：明天竞价怎么应对？" value="' + esc(ai.question) + '"' + (ai.busy ? ' disabled' : '') + '>';
      h += '<button class="btn" id="stAiAsk"' + (ai.busy ? ' disabled' : '') + '>追问</button>';
      h += '</div>';
      h += '<div class="st-mini">仅把上方结构化数据发给所选大模型（不联网检索、不落盘），结论需自行甄别。</div>';
      if (ai.busy) {
        h += '<div class="st-mini st-alert" style="margin-top:8px">AI 生成中…（通常 5~25 秒，取决于供应商）</div>';
      }
      if (ai.err) {
        h += '<div class="st-mini st-alert" style="margin-top:8px">' + esc(ai.err) +
          '（AI 调用失败不影响上方规则结论）</div>';
      }
      if (ai.res) {
        h += '<div style="margin-top:8px">';
        h += '<div class="st-mini">' + esc(ai.res.provider_label || ai.res.provider || '') + ' · ' + esc(ai.res.model || '') +
          ' · ' + esc(MODE_CN[ai.res.mode] || ai.res.mode || '') +
          ' · 耗时 ' + num(ai.res.elapsed, 1) + 's' +
          (ai.res.usage && ai.res.usage.total_tokens ? ' · tokens ' + esc(String(ai.res.usage.total_tokens)) : '') + '</div>';
        h += '<div class="st-ai-text" style="margin-top:4px">' + esc(ai.res.text || '') + '</div>';
        if (ai.res.disclaimer) h += '<div class="st-mini" style="margin-top:4px">' + esc(ai.res.disclaimer) + '</div>';
        h += '</div>';
      }
    }
    return h;
  }

  function renderOnlyAI() {
    var card = document.getElementById('stAiCard');
    if (!card) return;
    card.innerHTML = '<h3>AI 点评 <em>可选 · 基于上方结构化数据</em><a class="klink st-mini" href="#/aiconfig" style="margin-left:auto">AI 配置</a></h3>' + aiCardInner();
    bindAI();
  }

  function bindAI() {
    var box = document.getElementById('stAiCard');
    if (!box) return;
    var sel = document.getElementById('stAiProv');
    if (sel) {
      sel.onchange = function () { S.ai.provider = sel.value; };
      if (!S.ai.provider) S.ai.provider = sel.value;
    }
    var q = document.getElementById('stAiQ');
    if (q) q.oninput = function () { S.ai.question = q.value; };
    Array.prototype.forEach.call(box.querySelectorAll('[data-ai-mode]'), function (b) {
      b.onclick = function () {
        if (S.ai.busy) return;
        S.ai.mode = b.dataset.aiMode;
        runAI(b.dataset.aiMode);
      };
    });
    var ask = document.getElementById('stAiAsk');
    if (ask) {
      ask.onclick = function () {
        if (S.ai.busy) return;
        var inp = document.getElementById('stAiQ');
        S.ai.question = inp ? inp.value.trim() : '';
        if (!S.ai.question) { S.ai.err = '请输入要追问的问题'; renderOnlyAI(); return; }
        S.ai.mode = 'ask';
        runAI('ask');
      };
    }
  }

  function runAI(mode) {
    var d = S.data;
    if (!d || S.ai.busy) return;
    S.ai.busy = true;
    S.ai.err = '';
    S.ai.res = null;
    S.ai.pendingMode = mode;
    renderOnlyAI();
    var body = { code: d.basic.code, mode: mode };
    if (S.ai.provider) body.provider = S.ai.provider;
    if (mode === 'ask') body.question = S.ai.question;
    py('/stock/ai', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (r) {
      S.ai.busy = false;
      if (r && r.ok) {
        S.ai.res = r;
        S.ai.err = '';
      } else {
        S.ai.err = (r && r.error) || 'AI 调用失败';
        if (r && r.hint) S.ai.err += '。' + r.hint;
      }
      renderOnlyAI();
    });
  }

  function loadProviders(force) {
    if (S.ai.provPending) return;
    if (!force && S.ai.providers) return;
    S.ai.provPending = true;
    py('/stock/ai/providers').then(function (d) {
      S.ai.provPending = false;
      S.ai.providers = d && d.ok ? d : { ok: false, error: (d && d.error) || '读取失败', configured: [], missing: [], hint: '' };
      renderOnlyAI();
    });
  }

  // ---------- 组装页面 ----------
  function renderBody() {
    var d = S.data;
    if (!d) return;
    var body = document.getElementById('stBody');
    if (!body) return;
    var h = '';
    h += cardAdvice(d);
    h += '<div class="row" style="align-items:stretch">' + cardMarket(d) + cardStrength(d) + '</div>';
    h += '<div class="row" style="align-items:stretch">' + cardTech(d) + '</div>';
    h += cardStrategy(d);
    h += cardFunds(d);
    h += '<div class="card" id="stAiCard" style="margin-bottom:10px"><h3>AI 点评 <em>可选 · 基于上方结构化数据</em><a class="klink st-mini" href="#/aiconfig" style="margin-left:auto">AI 配置</a></h3>' + aiCardInner() + '</div>';
    h += cardSources(d);
    body.innerHTML = h;
    drawMiniChart();
    bindAI();
    body.onclick = function (e) {
      var a = e.target.closest('.st-go');
      if (!a) return;
      var code = a.dataset.code;
      if (code) loadStock(code);
    };
  }

  function recentList() {
    try {
      var arr = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]');
      return Array.isArray(arr) ? arr : [];
    } catch (e) {
      return [];
    }
  }

  function pushRecent(b) {
    if (!b || !b.code) return;
    var arr = recentList().filter(function (x) { return x.code !== b.code; });
    arr.unshift({ code: b.code, name: b.name || '' });
    try { localStorage.setItem(RECENT_KEY, JSON.stringify(arr.slice(0, 10))); } catch (e) { /* ignore */ }
  }

  function renderRecent() {
    var box = document.getElementById('stRecent');
    if (!box) return;
    var arr = recentList();
    if (!arr.length) {
      box.innerHTML = '<span class="st-mini">最近查询：暂无</span>';
      return;
    }
    box.innerHTML = '<span class="st-mini" style="line-height:20px">最近查询</span>' + arr.map(function (x) {
      return '<span class="st-chip" data-code="' + esc(x.code) + '">' + esc(x.name || x.code) + ' ' + esc(x.code) + '</span>';
    }).join('');
    box.onclick = function (e) {
      var c = e.target.closest('.st-chip');
      if (!c) return;
      loadStock(c.dataset.code);
    };
  }

  function renderShell(code) {
    var main = document.getElementById('main');
    if (!main) return;
    main.innerHTML = '<div class="page" id="stPage">' +
      '<div class="card" style="margin-bottom:10px">' +
      '<div class="st-bar">' +
      '<input class="kinput" id="stCode" list="stSyms" autocomplete="off" placeholder="输入 6 位代码或名称，例：600267 海正药业" value="' + esc(code || '') + '">' +
      '<datalist id="stSyms"></datalist>' +
      '<button class="btn" id="stGo">分析</button>' +
      '<span class="ksep"></span>' +
      '<button class="btn" id="stKline">打开 K 线看盘</button>' +
      '<span class="st-mini">超短线 / 打板视角 · 规则结论 + 可选 AI 点评 · 不构成投资建议</span>' +
      '</div>' +
      '<div class="st-recent" id="stRecent"></div>' +
      '</div>' +
      '<div id="stBody"></div>' +
      '</div>';
    var inp = document.getElementById('stCode');
    var go = document.getElementById('stGo');
    var kl = document.getElementById('stKline');
    if (inp) inp.onkeydown = function (e) { if (e.key === 'Enter') resolveInput(); };
    if (inp) inp.oninput = function () { fillSymbolOptions(inp.value); };
    if (go) go.onclick = resolveInput;
    if (kl) kl.onclick = openKline;
    renderRecent();
    loadSymbols();
  }

  function loadSymbols() {
    if (S.symbols || S.symLoading) return;
    S.symLoading = true;
    fetch('/api/chart/symbols').then(function (r) { return r.json(); }).then(function (d) {
      S.symLoading = false;
      if (d && d.ok && Array.isArray(d.symbols)) {
        S.symbols = d.symbols;
        var inp = document.getElementById('stCode');
        if (inp) fillSymbolOptions(inp.value);
      }
    }).catch(function () { S.symLoading = false; });
  }

  function fillSymbolOptions(q) {
    var dl = document.getElementById('stSyms');
    if (!dl || !S.symbols) return;
    var query = String(q || '').trim();
    var opts = S.symbols.filter(function (s) {
      if (!query) return false;
      return s.code.indexOf(query) !== -1 || String(s.name || '').indexOf(query) !== -1;
    }).slice(0, 40).map(function (s) {
      return '<option value="' + esc(s.code + ' ' + s.name) + '"></option>';
    }).join('');
    dl.innerHTML = opts;
  }

  function resolveInput() {
    var inp = document.getElementById('stCode');
    if (!inp) return;
    var v = String(inp.value || '').trim();
    if (!v) return;
    var m = v.match(/^\d{6}/);
    if (m) { loadStock(m[0]); return; }
    if (S.symbols) {
      var exact = S.symbols.filter(function (s) { return s.name === v; })[0];
      var part = S.symbols.filter(function (s) { return String(s.name || '').indexOf(v) !== -1; })[0];
      var hit = exact || part;
      if (hit) { loadStock(hit.code); return; }
    }
    var box = document.getElementById('stBody');
    if (box) box.innerHTML = '<div class="card"><div class="empty">未找到匹配「' + esc(v) + '」的股票，请输入 6 位代码或完整名称。</div></div>';
  }

  function openKline() {
    var code = S.data && S.data.basic ? S.data.basic.code : '';
    var inp = document.getElementById('stCode');
    if (inp) {
      var m = String(inp.value || '').trim().match(/^\d{6}/);
      if (m) code = m[0];
    }
    if (!code) return;
    var name = (S.data && S.data.basic && S.data.basic.code === code) ? (S.data.basic.name || '') : '';
    sessionStorage.setItem('chartNavCtx', JSON.stringify({ source: 'stock', label: '个股分析', codes: [{ code: code, name: name }], index: 0 }));
    sessionStorage.setItem('chartCode', code);
    location.hash = '#/chart';
  }

  function loadStock(code, force) {
    if (!/^\d{6}$/.test(String(code || ''))) return;
    code = String(code);
    S.pending = { code: code, force: !!force };
    var target = '#/stock?code=' + code;
    if (location.hash !== target) {
      location.hash = target;
      return;
    }
    doLoad(code, force);
  }

  function doLoad(code, force) {
    S.reqId++;
    var rid = S.reqId;
    var body = document.getElementById('stBody');
    if (body) {
      body.innerHTML = '<div class="card"><div class="empty">正在分析 ' + esc(code) +
        ' …<br><span class="st-mini">首次约 2~5 秒（日线 + 面板 + 板块 + 资金消息）</span></div></div>';
      body.onclick = null;
    }
    var inp = document.getElementById('stCode');
    if (inp) inp.value = code;
    py('/stock/analyze?code=' + encodeURIComponent(code)).then(function (d) {
      if (rid !== S.reqId) return;
      if (!d || !d.ok) {
        if (body) {
          body.innerHTML = '<div class="card"><div class="empty">' + esc((d && d.error) || '分析失败') + '</div></div>';
        }
        return;
      }
      S.data = d;
      S.loadedCode = d.basic.code;
      S.ai.res = null;
      S.ai.err = '';
      S.ai.busy = false;
      pushRecent(d.basic);
      renderRecent();
      renderBody();
      if (S.ai.providers) renderOnlyAI();
      loadProviders();
    });
  }

  window.pageStock = function (query) {
    var code = (query && query.code) ? String(query.code).trim() : '';
    var force = false;
    if (code && S.pending && S.pending.code === code) {
      force = !!S.pending.force;
      S.pending = null;
    }
    renderShell(code || (S.data ? S.loadedCode : ''));
    loadProviders(true);
    if (!code) {
      if (S.data) {
        renderBody();
        if (S.ai.providers) renderOnlyAI();
        return;
      }
      var body = document.getElementById('stBody');
      if (body) {
        body.innerHTML = '<div class="card"><div class="empty">输入 6 位代码或股票名称开始分析<br>' +
          '<span class="st-mini">例如：600267、海正药业；可从自选股 / 自动选股 / K 线页直接跳转过来</span></div></div>';
      }
      return;
    }
    if (!force && S.data && S.loadedCode === code) {
      renderBody();
      if (S.ai.providers) renderOnlyAI();
      else loadProviders();
      return;
    }
    doLoad(code, force);
  };

  window.disposeStock = function () {
    S.reqId++;
    if (S.onResize) {
      window.removeEventListener('resize', S.onResize);
      S.onResize = null;
    }
  };

  // 窗口尺寸变化时重绘迷你图
  var _origPageStock = window.pageStock;
  window.pageStock = function (query) {
    _origPageStock(query);
    if (!S.onResize) {
      S.onResize = function () {
        if (document.getElementById('stChart')) drawMiniChart();
      };
      window.addEventListener('resize', S.onResize);
    }
  };
})();

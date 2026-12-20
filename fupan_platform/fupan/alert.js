// 复盘平台 · 预警中心（技术面 / 盘中 / 龙虎榜 / 基本面 / 消息面）
// 后端 /py/alert/*，支持配置 CRUD、未读数、标记已读、移除与启用禁用。
// 无原生实时推送通道：registerAlertPush 以前端轮询未读徽章近似。触发源全部本地真实数据/抓取快照。
(function () {
  'use strict';

  var S = {
    tab: 'configs',        // configs | results | data
    meta: null,
    blocks: null,          // 来自 /py/starsky/meta（板块名列表，用于 universe=block）
    configs: [],
    results: [],
    resultCount: 0,
    unread: 0,
    filter: { type: '', config_id: '', unread_only: false },
    dialog: null,          // {mode,id,name,type,params,universe,enabled}
    runProg: null,
    fetchProg: null,
    timer: null,           // 运行轮询
    ftimer: null,          // 数据更新轮询
    badgeTimer: null,      // 未读徽章轮询
    err: null
  };

  var TABS = [['configs', '预警配置'], ['results', '预警结果'], ['data', '数据源']];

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
  function typeName(id) {
    var t = ((S.meta && S.meta.types) || []).filter(function (x) { return x.id === id; })[0];
    return t ? t.name : id;
  }
  function typeSource(id) {
    var t = ((S.meta && S.meta.types) || []).filter(function (x) { return x.id === id; })[0];
    return t ? t.source : 'local';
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
    return py(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(obj || {}) });
  }
  function put(path, obj) {
    return py(path, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(obj || {}) });
  }
  function del(path) {
    return py(path, { method: 'DELETE' });
  }

  // ---------- 骨架 ----------
  function shell() {
    var h = '<div class="page">';
    h += '<div class="card" style="margin-bottom:10px"><h3>预警中心' +
      '<em>配置CRUD / 未读 / 已读 / 移除 / 启用禁用</em>' +
      '<span class="pill" id="al-badge" style="margin-left:auto">未读 0</span></h3>';
    h += '<div class="kbar">';
    TABS.forEach(function (t) {
      h += '<button class="btn' + (S.tab === t[0] ? ' on' : '') + '" data-tab="' + t[0] + '">' + t[1] + '</button>';
    });
    h += '<span class="ksep"></span>';
    h += '<button class="btn on" id="al-run">运行预警</button>';
    h += '<div class="prog" id="al-runprog" style="display:none"><div class="pbar"><i style="width:0"></i></div><span></span></div>';
    h += '</div></div>';
    h += '<div id="al-body"></div>';
    h += '</div>';
    return h;
  }

  function setBadge() {
    var b = document.getElementById('al-badge');
    if (!b) return;
    b.textContent = '未读 ' + S.unread;
    b.style.color = S.unread > 0 ? 'var(--accent)' : 'var(--muted)';
    b.style.borderColor = S.unread > 0 ? 'var(--accent)' : 'var(--line2)';
  }

  function setRunProg(p) {
    var box = document.getElementById('al-runprog');
    var btn = document.getElementById('al-run');
    if (btn) btn.disabled = !!(p && p.running);
    if (!box) return;
    if (!p) { box.style.display = 'none'; return; }
    box.style.display = 'flex';
    box.className = 'prog' + (p.error ? ' err' : '');
    box.querySelector('i').style.width = (p.percent || 0) + '%';
    var txt = (p.running ? '评估中　' : '已完成　') + (p.percent || 0) + '%　' +
      (p.done || 0) + '/' + (p.total || 0) + '　已用 ' + (p.elapsed_seconds || 0) + 's';
    if (p.label) txt += '　' + p.label;
    if (p.summary && !p.running) {
      txt += '　命中' + p.summary.hits + ' 新增' + p.summary.added + ' 未读' + p.summary.unread;
    }
    if (p.error) txt = p.error;
    box.querySelector('span').textContent = txt;
  }

  // ---------- 配置 tab ----------
  function summarize(c) {
    var p = c.params || {};
    if (c.type === 'tech') {
      var names = (p.cond_ids || []).map(function (id) {
        var hit = null;
        ((S.meta && S.meta.tech_groups) || []).forEach(function (g) {
          g.conditions.forEach(function (x) { if (x.id === id) hit = x.name; });
        });
        return hit || id;
      });
      return (p.match_all ? '全部命中' : '任一命中') + '：' + names.join('、');
    }
    if (c.type === 'intraday') {
      var m = ((S.meta && S.meta.intraday_metrics) || []).filter(function (x) { return x.id === p.metric; })[0];
      return (m ? m.name : p.metric) + ' ' + num(p.threshold) + (m ? m.unit : '') + ' · ' + (p.period || '5min');
    }
    if (c.type === 'lhb') {
      var lm = ((S.meta && S.meta.lhb_modes) || []).filter(function (x) { return x.id === p.mode; })[0];
      var s = lm ? lm.name : p.mode;
      if (p.mode === 'net_buy') s += ' ≥' + num(p.min_net_wan, 0) + '万';
      if (p.mode === 'famous' && p.seat) s += '：' + p.seat;
      if (p.date) s += ' · ' + p.date;
      return s;
    }
    if (c.type === 'rating') return '评级：' + (p.ratings || []).join('、');
    if (c.type === 'news') {
      var en = (p.events || []).map(function (id) {
        var e = ((S.meta && S.meta.news_events) || []).filter(function (x) { return x.id === id; })[0];
        return e ? e.name : id;
      });
      return '事件：' + en.join('、');
    }
    if (c.type === 'survey') {
      var sm = ((S.meta && S.meta.survey_modes) || []).filter(function (x) { return x.id === p.mode; })[0];
      var t = sm ? sm.name : p.mode;
      if (p.mode === 'cluster') t += ' ≥' + (p.min_orgs || 0) + '家';
      return t;
    }
    if (c.type === 'unlock') {
      return '未来' + (p.days || 30) + '天内解禁 ≥' + num(p.min_ratio, 2) + '%';
    }
    if (c.type === 'repurchase') {
      var rm = ((S.meta && S.meta.repurchase_modes) || []).filter(function (x) { return x.id === p.mode; })[0];
      var rs = rm ? rm.name : p.mode;
      if (p.mode !== 'done') rs += ' ≥' + num(p.min_amount_wan, 0) + '万';
      return rs + ' · 近' + (p.days || 30) + '天';
    }
    if (c.type === 'holder_trade') {
      var hm = ((S.meta && S.meta.holdertrade_modes) || []).filter(function (x) { return x.id === p.mode; })[0];
      var hs = hm ? hm.name : p.mode;
      return hs + ' ≥' + num(p.min_ratio, 2) + '% · 近' + (p.days || 30) + '天';
    }
    return '';
  }
  function universeText(u) {
    u = u || { mode: 'all' };
    if (u.mode === 'codes') return '指定 ' + (u.codes || []).length + ' 只';
    if (u.mode === 'block') return '板块：' + (u.block || '');
    return '全市场';
  }

  function configListHtml() {
    if (!S.configs.length) return '<div class="card"><div class="empty">暂无预警配置，点「+ 新建预警」</div></div>';
    var h = '';
    S.configs.forEach(function (c) {
      var src = typeSource(c.type);
      h += '<div class="card" style="margin-bottom:8px">';
      h += '<h3><span style="color:' + (c.enabled ? 'var(--hi)' : 'var(--muted)') + '">' + esc(c.name) + '</span>' +
        '<span class="pill">' + esc(typeName(c.type)) + '</span>' +
        '<span class="pill">' + (src === 'fetch' ? '抓取快照' : '本地数据') + '</span>' +
        '<em>' + esc(universeText(c.universe)) + '</em>' +
        '<span style="margin-left:auto;display:flex;gap:4px;align-items:center">' +
        '<button class="btn' + (c.enabled ? ' on' : '') + '" data-toggle="' + esc(c.id) + '">' + (c.enabled ? '已启用' : '已禁用') + '</button>' +
        '<button class="btn" data-runone="' + esc(c.id) + '">运行</button>' +
        '<button class="btn" data-edit="' + esc(c.id) + '">编辑</button>' +
        '<button class="btn" data-del="' + esc(c.id) + '">删除</button>' +
        '</span></h3>';
      h += '<div class="dim">' + esc(summarize(c)) + '</div>';
      h += '</div>';
    });
    return h;
  }

  function renderConfigs() {
    var body = document.getElementById('al-body');
    var enabled = S.configs.filter(function (c) { return c.enabled; }).length;
    var h = '<div class="card" style="margin-bottom:10px"><div class="kbar">' +
      '<button class="btn on" id="al-new">+ 新建预警</button>' +
      '<span class="dim">共 ' + S.configs.length + ' 条 · 启用 ' + enabled + ' 条。「运行预警」默认跑全部启用配置。</span>' +
      '</div></div>';
    h += '<div id="al-dlg"></div>';
    h += '<div id="al-list">' + configListHtml() + '</div>';
    body.innerHTML = h;
    document.getElementById('al-new').onclick = function () { openDialog('create'); };
    renderDialog();
    bindConfigList();
  }

  function bindConfigList() {
    var list = document.getElementById('al-list');
    if (!list) return;
    Array.prototype.forEach.call(list.querySelectorAll('[data-toggle]'), function (b) {
      b.onclick = function () {
        var c = S.configs.filter(function (x) { return x.id === b.dataset.toggle; })[0];
        if (!c) return;
        post('/alert/config/' + c.id + '/toggle', { enabled: !c.enabled }).then(function () { loadConfigs(); });
      };
    });
    Array.prototype.forEach.call(list.querySelectorAll('[data-edit]'), function (b) {
      b.onclick = function () { openDialog('edit', b.dataset.edit); };
    });
    Array.prototype.forEach.call(list.querySelectorAll('[data-del]'), function (b) {
      b.onclick = function () {
        var c = S.configs.filter(function (x) { return x.id === b.dataset.del; })[0];
        if (!c) return;
        if (!window.confirm('删除预警「' + c.name + '」？（已产生的结果保留）')) return;
        del('/alert/config/' + c.id).then(function () { loadConfigs(); });
      };
    });
    Array.prototype.forEach.call(list.querySelectorAll('[data-runone]'), function (b) {
      b.onclick = function () { run([b.dataset.runone]); };
    });
  }

  // ---------- 新建/编辑 对话框 ----------
  function defaultParams(type) {
    var d = ((S.meta && S.meta.defaults) || {})[type] || {};
    return JSON.parse(JSON.stringify(d));
  }
  function openDialog(mode, cid) {
    if (mode === 'edit') {
      var c = S.configs.filter(function (x) { return x.id === cid; })[0];
      if (!c) return;
      S.dialog = {
        mode: 'edit', id: c.id, name: c.name, type: c.type,
        params: JSON.parse(JSON.stringify(c.params || {})),
        universe: { mode: (c.universe || {}).mode || 'all', codes: ((c.universe || {}).codes || []).join(','), block: (c.universe || {}).block || '' },
        enabled: c.enabled
      };
    } else {
      S.dialog = {
        mode: 'create', id: null, name: '', type: 'tech',
        params: defaultParams('tech'), universe: { mode: 'all', codes: '', block: '' }, enabled: true
      };
    }
    renderDialog();
    var el = document.getElementById('al-dlg');
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
  function closeDialog() { S.dialog = null; renderDialog(); }

  function paramsHtml() {
    var d = S.dialog, p = d.params, h = '';
    if (d.type === 'tech') {
      ((S.meta && S.meta.tech_groups) || []).forEach(function (g) {
        h += '<div style="margin-bottom:5px"><span class="dim" style="display:inline-block;width:70px">' + esc(g.group) + '</span>';
        g.conditions.forEach(function (c) {
          var on = (p.cond_ids || []).indexOf(c.id) >= 0;
          h += '<label class="btn' + (on ? ' on' : '') + '" style="margin:0 4px 4px 0;cursor:pointer" title="' + esc(c.desc) + '">' +
            '<input type="checkbox" data-cond="' + esc(c.id) + '"' + (on ? ' checked' : '') + ' style="vertical-align:middle;margin-right:4px">' + esc(c.name) + '</label>';
        });
        h += '</div>';
      });
      h += '<div class="kbar"><label><input type="radio" name="al-match" value="1"' + (p.match_all ? ' checked' : '') + '> 全部命中</label>' +
        '<label><input type="radio" name="al-match" value="0"' + (!p.match_all ? ' checked' : '') + '> 任一命中</label></div>';
    } else if (d.type === 'intraday') {
      h += '<div class="kbar"><label>指标 <select id="al-metric" class="kinput">' +
        ((S.meta && S.meta.intraday_metrics) || []).map(function (m) {
          return '<option value="' + m.id + '"' + (p.metric === m.id ? ' selected' : '') + '>' + esc(m.name) + '</option>';
        }).join('') + '</select></label>';
      h += '<label>阈值 <input id="al-threshold" class="kinput ksmall" value="' + esc(p.threshold) + '"></label>';
      h += '<label>周期 <select id="al-period" class="kinput ksmall">' +
        ['5min', '1min'].map(function (x) { return '<option value="' + x + '"' + (p.period === x ? ' selected' : '') + '>' + x + '</option>'; }).join('') +
        '</select></label></div>';
      var mm = ((S.meta && S.meta.intraday_metrics) || []).filter(function (x) { return x.id === p.metric; })[0];
      if (mm) h += '<div class="dim">' + esc(mm.desc) + '（历史分钟回放，非实时）</div>';
    } else if (d.type === 'lhb') {
      h += '<div class="kbar"><label>模式 <select id="al-lhbmode" class="kinput">' +
        ((S.meta && S.meta.lhb_modes) || []).map(function (m) {
          return '<option value="' + m.id + '"' + (p.mode === m.id ? ' selected' : '') + '>' + esc(m.name) + '</option>';
        }).join('') + '</select></label>';
      if (p.mode === 'net_buy') h += '<label>净买≥ <input id="al-minnet" class="kinput ksmall" value="' + esc(p.min_net_wan) + '"> 万</label>';
      if (p.mode === 'famous') {
        h += '<label>席位 <select id="al-seat" class="kinput" style="width:280px"><option value="">全部知名游资</option>' +
          ((S.meta && S.meta.famous_seats) || []).map(function (s) {
            return '<option value="' + esc(s.name) + '"' + (p.seat === s.name ? ' selected' : '') + '>' + esc(s.name) + '</option>';
          }).join('') + '</select></label>';
      }
      var lhbFr = ((S.meta && S.meta.freshness) || []).filter(function (f) { return f.id === 'lhb'; })[0];
      var dates = (lhbFr && lhbFr.available_dates) || [];
      h += '<label>交易日 <select id="al-date" class="kinput"><option value="">最新</option>' +
        dates.map(function (dt) { return '<option value="' + esc(dt) + '"' + (p.date === dt ? ' selected' : '') + '>' + esc(dt) + '</option>'; }).join('') +
        '</select></label></div>';
      var lm = ((S.meta && S.meta.lhb_modes) || []).filter(function (x) { return x.id === p.mode; })[0];
      if (lm) h += '<div class="dim">' + esc(lm.desc) + '</div>';
    } else if (d.type === 'rating') {
      h += '<div class="kbar">';
      ((S.meta && S.meta.rating_options) || []).forEach(function (r) {
        var on = (p.ratings || []).indexOf(r) >= 0;
        h += '<label class="btn' + (on ? ' on' : '') + '" style="cursor:pointer"><input type="checkbox" data-rating="' + esc(r) + '"' + (on ? ' checked' : '') + ' style="vertical-align:middle;margin-right:4px">' + esc(r) + '</label>';
      });
      h += '</div>';
    } else if (d.type === 'news') {
      h += '<div class="kbar">';
      ((S.meta && S.meta.news_events) || []).forEach(function (e) {
        var on = (p.events || []).indexOf(e.id) >= 0;
        h += '<label class="btn' + (on ? ' on' : '') + '" style="cursor:pointer" title="' + esc((e.keywords || []).join('/')) + '"><input type="checkbox" data-event="' + esc(e.id) + '"' + (on ? ' checked' : '') + ' style="vertical-align:middle;margin-right:4px">' + esc(e.name) + '</label>';
      });
      h += '</div><div class="dim">按巨潮公告标题关键词匹配（推断口径）。</div>';
    } else if (d.type === 'survey') {
      h += '<div class="kbar"><label>模式 <select id="al-survmode" class="kinput">' +
        ((S.meta && S.meta.survey_modes) || []).map(function (m) {
          return '<option value="' + m.id + '"' + (p.mode === m.id ? ' selected' : '') + '>' + esc(m.name) + '</option>';
        }).join('') + '</select></label>';
      if (p.mode === 'cluster') h += '<label>家数≥ <input id="al-minorgs" class="kinput ksmall" value="' + esc(p.min_orgs) + '"></label>';
      h += '</div>';
      var sm = ((S.meta && S.meta.survey_modes) || []).filter(function (x) { return x.id === p.mode; })[0];
      if (sm) h += '<div class="dim">' + esc(sm.desc) + '（每股取最强一条）</div>';
    } else if (d.type === 'unlock') {
      h += '<div class="kbar"><label>未来 <input id="al-unlockdays" class="kinput ksmall" value="' + esc(p.days) + '"> 天</label>' +
        '<label>解禁占比≥ <input id="al-minratio" class="kinput ksmall" value="' + esc(p.min_ratio) + '"> %</label></div>';
      h += '<div class="dim">解禁股数占总股本比例 ≥ 阈值；数据来自 Tushare share_float 未来窗口快照。</div>';
    } else if (d.type === 'repurchase') {
      h += '<div class="kbar"><label>模式 <select id="al-rpmode" class="kinput">' +
        ((S.meta && S.meta.repurchase_modes) || []).map(function (m) {
          return '<option value="' + m.id + '"' + (p.mode === m.id ? ' selected' : '') + '>' + esc(m.name) + '</option>';
        }).join('') + '</select></label>';
      if (p.mode !== 'done') h += '<label>金额≥ <input id="al-minamount" class="kinput ksmall" value="' + esc(p.min_amount_wan) + '"> 万</label>';
      h += '<label>公告近 <input id="al-rpdays" class="kinput ksmall" value="' + esc(p.days) + '"> 天</label></div>';
      var rm = ((S.meta && S.meta.repurchase_modes) || []).filter(function (x) { return x.id === p.mode; })[0];
      if (rm) h += '<div class="dim">' + esc(rm.desc) + '（每股取最新一条）</div>';
    } else if (d.type === 'holder_trade') {
      h += '<div class="kbar"><label>模式 <select id="al-htmode" class="kinput">' +
        ((S.meta && S.meta.holdertrade_modes) || []).map(function (m) {
          return '<option value="' + m.id + '"' + (p.mode === m.id ? ' selected' : '') + '>' + esc(m.name) + '</option>';
        }).join('') + '</select></label>' +
        '<label>变动比例≥ <input id="al-htratio" class="kinput ksmall" value="' + esc(p.min_ratio) + '"> %</label>' +
        '<label>公告近 <input id="al-htdays" class="kinput ksmall" value="' + esc(p.days) + '"> 天</label></div>';
      var hm = ((S.meta && S.meta.holdertrade_modes) || []).filter(function (x) { return x.id === p.mode; })[0];
      if (hm) h += '<div class="dim">' + esc(hm.desc) + '（每股取变动比例最大一条）</div>';
    }
    return h;
  }

  function universeHtml() {
    var u = S.dialog.universe;
    var h = '<div class="kbar" style="margin-top:6px"><span class="dim" style="width:70px;display:inline-block">触发范围</span>';
    [['all', '全市场'], ['codes', '指定代码'], ['block', '板块']].forEach(function (m) {
      h += '<label><input type="radio" name="al-umode" value="' + m[0] + '"' + (u.mode === m[0] ? ' checked' : '') + '> ' + m[1] + '</label>';
    });
    if (u.mode === 'codes') {
      h += '<input id="al-ucodes" class="kinput" style="flex:1;min-width:160px" value="' + esc(u.codes) + '" placeholder="000001,600519">';
    } else if (u.mode === 'block') {
      var opts = (S.blocks || []).map(function (b) {
        return '<option value="' + esc(b.name) + '"' + (u.block === b.name ? ' selected' : '') + '>' + esc(b.name) + '（' + b.count + '）</option>';
      }).join('');
      h += '<select id="al-ublock" class="kinput" style="width:260px"><option value="">选择板块</option>' + opts + '</select>';
    }
    h += '</div>';
    if (typeSource(S.dialog.type) === 'fetch') {
      h += '<div class="dim">注：抓取快照类（龙虎榜/评级/消息/调研/解禁/回购/增减持）按全市场数据评估，触发范围仅对本地类（技术面/盘中）生效。</div>';
    }
    return h;
  }

  function dialogHtml() {
    var d = S.dialog;
    var h = '<div class="card" style="margin-bottom:10px;border-color:var(--maroon)">';
    h += '<h3>' + (d.mode === 'edit' ? '编辑预警' : '新建预警') + '<em>保存后写入 configs.json</em></h3>';
    h += '<div class="kbar"><label style="flex:1;display:flex;align-items:center;gap:5px">名称 <input id="al-name" class="kinput" style="flex:1;min-width:160px" value="' + esc(d.name) + '" placeholder="如：机构买入雷达"></label>';
    h += '<label>类型 <select id="al-type" class="kinput">' + ((S.meta && S.meta.types) || []).map(function (t) {
      return '<option value="' + t.id + '"' + (d.type === t.id ? ' selected' : '') + '>' + esc(t.name) + '</option>';
    }).join('') + '</select></label>';
    h += '<label><input type="checkbox" id="al-enabled"' + (d.enabled ? ' checked' : '') + '> 启用</label></div>';
    var tt = ((S.meta && S.meta.types) || []).filter(function (x) { return x.id === d.type; })[0];
    if (tt) h += '<div class="dim" style="margin-bottom:6px">' + esc(tt.desc) + '</div>';
    h += '<div id="al-params">' + paramsHtml() + '</div>';
    h += universeHtml();
    h += '<div class="kbar" style="margin-top:8px"><button class="btn on" id="al-save">保存</button>' +
      '<button class="btn" id="al-cancel">取消</button><span class="dim" id="al-dlgerr"></span></div>';
    h += '</div>';
    return h;
  }

  function renderDialog() {
    var box = document.getElementById('al-dlg');
    if (!box) return;
    if (!S.dialog) { box.innerHTML = ''; return; }
    box.innerHTML = dialogHtml();
    bindDialog();
  }

  function bindDialog() {
    var d = S.dialog;
    document.getElementById('al-type').onchange = function () {
      collectDialog();
      d.type = this.value;
      d.params = defaultParams(d.type);
      renderDialog();
    };
    document.getElementById('al-cancel').onclick = closeDialog;
    document.getElementById('al-save').onclick = saveConfig;
    // 动态子控件变化时重渲染参数区（lhb/survey/intraday 模式切换）
    ['al-lhbmode', 'al-survmode', 'al-metric', 'al-rpmode', 'al-htmode'].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.onchange = function () { collectDialog(); renderDialog(); };
    });
    Array.prototype.forEach.call(document.querySelectorAll('input[name="al-umode"]'), function (rb) {
      rb.onchange = function () { if (rb.checked) { collectDialog(); renderDialog(); } };
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-cond]'), function (cb) {
      cb.onchange = function () {
        var i = d.params.cond_ids.indexOf(cb.dataset.cond);
        if (cb.checked && i < 0) d.params.cond_ids.push(cb.dataset.cond);
        if (!cb.checked && i >= 0) d.params.cond_ids.splice(i, 1);
        cb.parentNode.classList.toggle('on', cb.checked);
      };
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-rating]'), function (cb) {
      cb.onchange = function () {
        var i = d.params.ratings.indexOf(cb.dataset.rating);
        if (cb.checked && i < 0) d.params.ratings.push(cb.dataset.rating);
        if (!cb.checked && i >= 0) d.params.ratings.splice(i, 1);
        cb.parentNode.classList.toggle('on', cb.checked);
      };
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-event]'), function (cb) {
      cb.onchange = function () {
        var i = d.params.events.indexOf(cb.dataset.event);
        if (cb.checked && i < 0) d.params.events.push(cb.dataset.event);
        if (!cb.checked && i >= 0) d.params.events.splice(i, 1);
        cb.parentNode.classList.toggle('on', cb.checked);
      };
    });
  }

  function collectDialog() {
    var d = S.dialog;
    if (!d) return;
    var g = function (id) { var e = document.getElementById(id); return e ? e.value : null; };
    var nm = g('al-name'); if (nm !== null) d.name = nm;
    var en = document.getElementById('al-enabled'); if (en) d.enabled = en.checked;
    var p = d.params;
    if (d.type === 'tech') {
      var m = document.querySelector('input[name="al-match"]:checked'); if (m) p.match_all = m.value === '1';
    } else if (d.type === 'intraday') {
      if (g('al-metric') !== null) p.metric = g('al-metric');
      if (g('al-threshold') !== null) p.threshold = g('al-threshold');
      if (g('al-period') !== null) p.period = g('al-period');
    } else if (d.type === 'lhb') {
      if (g('al-lhbmode') !== null) p.mode = g('al-lhbmode');
      if (g('al-minnet') !== null) p.min_net_wan = g('al-minnet');
      if (g('al-seat') !== null) p.seat = g('al-seat');
      if (g('al-date') !== null) p.date = g('al-date');
    } else if (d.type === 'survey') {
      if (g('al-survmode') !== null) p.mode = g('al-survmode');
      if (g('al-minorgs') !== null) p.min_orgs = g('al-minorgs');
    } else if (d.type === 'unlock') {
      if (g('al-unlockdays') !== null) p.days = g('al-unlockdays');
      if (g('al-minratio') !== null) p.min_ratio = g('al-minratio');
    } else if (d.type === 'repurchase') {
      if (g('al-rpmode') !== null) p.mode = g('al-rpmode');
      if (g('al-minamount') !== null) p.min_amount_wan = g('al-minamount');
      if (g('al-rpdays') !== null) p.days = g('al-rpdays');
    } else if (d.type === 'holder_trade') {
      if (g('al-htmode') !== null) p.mode = g('al-htmode');
      if (g('al-htratio') !== null) p.min_ratio = g('al-htratio');
      if (g('al-htdays') !== null) p.days = g('al-htdays');
    }
    var um = document.querySelector('input[name="al-umode"]:checked');
    if (um) d.universe.mode = um.value;
    if (g('al-ucodes') !== null) d.universe.codes = g('al-ucodes');
    if (g('al-ublock') !== null) d.universe.block = g('al-ublock');
  }

  function saveConfig() {
    collectDialog();
    var d = S.dialog;
    var errEl = document.getElementById('al-dlgerr');
    if (!d.name.trim()) { if (errEl) errEl.textContent = '请填写名称'; return; }
    var universe = { mode: d.universe.mode };
    if (d.universe.mode === 'codes') {
      universe.codes = d.universe.codes.split(/[,，\s]+/).filter(Boolean);
    } else if (d.universe.mode === 'block') {
      universe.block = d.universe.block;
    }
    var payload = { name: d.name.trim(), type: d.type, params: d.params, universe: universe, enabled: d.enabled };
    var req = d.mode === 'edit' ? put('/alert/config/' + d.id, payload) : post('/alert/configs', payload);
    req.then(function (res) {
      if (!res.ok) { if (errEl) errEl.textContent = res.error || '保存失败'; return; }
      S.dialog = null;
      loadConfigs();
    });
  }

  // ---------- 结果 tab ----------
  function renderResults() {
    var body = document.getElementById('al-body');
    var h = '<div class="card" style="margin-bottom:10px"><div class="kbar">';
    h += '<label>类型 <select id="al-ftype" class="kinput"><option value="">全部</option>' +
      ((S.meta && S.meta.types) || []).map(function (t) {
        return '<option value="' + t.id + '"' + (S.filter.type === t.id ? ' selected' : '') + '>' + esc(t.name) + '</option>';
      }).join('') + '</select></label>';
    h += '<label>配置 <select id="al-fcfg" class="kinput" style="width:180px"><option value="">全部</option>' +
      S.configs.map(function (c) {
        return '<option value="' + esc(c.id) + '"' + (S.filter.config_id === c.id ? ' selected' : '') + '>' + esc(c.name) + '</option>';
      }).join('') + '</select></label>';
    h += '<label><input type="checkbox" id="al-funread"' + (S.filter.unread_only ? ' checked' : '') + '> 仅未读</label>';
    h += '<span class="ksep"></span>';
    h += '<button class="btn" id="al-readall">全部已读</button>';
    h += '<button class="btn" id="al-clear">清空结果</button>';
    h += '<span class="dim">共 ' + S.resultCount + ' 条 · 未读 ' + S.unread + '</span>';
    h += '</div></div>';
    h += '<div class="card" id="al-rlist">' + resultsTableHtml() + '</div>';
    body.innerHTML = h;
    document.getElementById('al-ftype').onchange = function () { S.filter.type = this.value; loadResults(); };
    document.getElementById('al-fcfg').onchange = function () { S.filter.config_id = this.value; loadResults(); };
    document.getElementById('al-funread').onchange = function () { S.filter.unread_only = this.checked; loadResults(); };
    document.getElementById('al-readall').onclick = function () {
      post('/alert/read', {}).then(function () { loadResults(); loadUnread(); });
    };
    document.getElementById('al-clear').onclick = function () {
      if (!window.confirm('清空全部预警结果？')) return;
      post('/alert/remove', {}).then(function () { loadResults(); loadUnread(); });
    };
    bindResults();
  }

  function resultsTableHtml() {
    if (S.err) return '<div class="empty">' + esc(S.err) + '</div>';
    var rows = S.results;
    if (!rows.length) return '<div class="empty">暂无预警结果，点「运行预警」</div>';
    var h = '<table><thead><tr><th>#</th><th>代码</th><th>名称</th><th>类型</th>' +
      '<th style="text-align:left">预警内容</th><th>日期</th><th>状态</th><th>操作</th></tr></thead><tbody>';
    rows.forEach(function (r, i) {
      var unread = !r.read;
      var link = '<a class="klink" data-c="' + esc(r.code) + '">' + esc(r.code) + '</a>';
      h += '<tr' + (unread ? ' style="background:var(--maroon-bg)"' : '') + '>' +
        '<td class="dim">' + (i + 1) + '</td>' +
        '<td>' + link + '</td>' +
        '<td><a class="klink" data-c="' + esc(r.code) + '">' + esc(r.name) + '</a></td>' +
        '<td class="dim">' + esc(typeName(r.type)) + '</td>' +
        '<td style="text-align:left"><b style="color:' + (unread ? 'var(--hi)' : 'var(--text)') + '">' + esc(r.title) + '</b>' +
        (r.detail ? '<div class="dim" style="font-size:11px">' + esc(r.detail) + '</div>' : '') + '</td>' +
        '<td class="dim">' + esc(r.date) + '</td>' +
        '<td>' + (unread ? '<span style="color:var(--accent)">● 未读</span>' : '<span class="dim">已读</span>') + '</td>' +
        '<td style="white-space:nowrap">' +
        (unread ? '<button class="btn" data-read="' + esc(r.id) + '">已读</button> ' : '') +
        '<button class="btn" data-rm="' + esc(r.id) + '">移除</button></td>' +
        '</tr>';
    });
    return h + '</tbody></table>';
  }

  function bindResults() {
    var box = document.getElementById('al-rlist');
    if (!box) return;
    Array.prototype.forEach.call(box.querySelectorAll('[data-read]'), function (b) {
      b.onclick = function () { post('/alert/read', { ids: [b.dataset.read] }).then(function () { loadResults(); loadUnread(); }); };
    });
    Array.prototype.forEach.call(box.querySelectorAll('[data-rm]'), function (b) {
      b.onclick = function () { post('/alert/remove', { ids: [b.dataset.rm] }).then(function () { loadResults(); loadUnread(); }); };
    });
    box.onclick = function (e) {
      var a = e.target.closest('.klink');
      if (!a) return;
      var code = a.dataset.c;
      var codes = S.results.map(function (r) { return { code: r.code, name: r.name || '' }; });
      var idx = codes.findIndex(function (x) { return x.code === code; });
      sessionStorage.setItem('chartNavCtx', JSON.stringify({
        source: 'alert', label: '预警中心', codes: codes, index: idx >= 0 ? idx : 0
      }));
      sessionStorage.setItem('chartCode', code);
      location.hash = '#/chart';
    };
  }

  // ---------- 数据源 tab ----------
  function renderData() {
    var body = document.getElementById('al-body');
    var fr = (S.meta && S.meta.freshness) || [];
    var h = '<div class="card" style="margin-bottom:10px"><div class="kbar">' +
      '<button class="btn on" id="al-fetchall">全部更新</button>' +
      '<div class="prog" id="al-fetchprog" style="display:none"><div class="pbar"><i style="width:0"></i></div><span></span></div>' +
      '<span class="dim">抓取真实数据快照存数据目录（非实时推送）；日更会自动刷新龙虎榜/两融/解禁等参考数据，这里可手动单独更新。本地类（技术面/盘中）无需更新。</span>' +
      '</div></div>';
    fr.forEach(function (f) {
      h += '<div class="card" style="margin-bottom:8px"><h3>' + esc(f.name) +
        '<span class="pill" style="color:' + (f.available ? 'var(--ok)' : 'var(--accent)') + '">' + (f.available ? '已抓取' : '未抓取') + '</span>' +
        '<span style="margin-left:auto"><button class="btn" data-fetch="' + esc(f.id) + '">更新</button></span></h3>';
      h += '<div class="dim" style="margin-bottom:4px">' + esc(f.desc) + '</div>';
      if (f.available) {
        h += '<div class="kv"><div>条数<b>' + (f.count == null ? '—' : f.count) + '</b></div>' +
          '<div>日期<b>' + esc(f.date || '—') + '</b></div>' +
          '<div>抓取时间<b style="font-size:12px">' + esc(f.fetch_time || '—') + '</b></div></div>';
        if (f.window) h += '<div class="dim">窗口 ' + esc(f.window.from) + ' ~ ' + esc(f.window.to) + '</div>';
        if (f.available_dates && f.available_dates.length) h += '<div class="dim">可用交易日：' + esc(f.available_dates.join('、')) + '</div>';
      }
      h += '</div>';
    });
    h += '<div class="card"><h3>口径说明</h3><div class="dim">' + esc((S.meta && S.meta.note) || '') + '</div></div>';
    body.innerHTML = h;
    document.getElementById('al-fetchall').onclick = function () { fetchSource('all'); };
    Array.prototype.forEach.call(body.querySelectorAll('[data-fetch]'), function (b) {
      b.onclick = function () { fetchSource(b.dataset.fetch); };
    });
    setFetchProg(S.fetchProg);
  }

  function setFetchProg(p) {
    var box = document.getElementById('al-fetchprog');
    if (!box) return;
    if (!p) { box.style.display = 'none'; return; }
    box.style.display = 'flex';
    box.className = 'prog' + (p.error ? ' err' : '');
    box.querySelector('i').style.width = (p.percent || 0) + '%';
    var txt = (p.running ? '更新中　' : '已完成　') + (p.done || 0) + '/' + (p.total || 0);
    if (p.label) txt += '　' + p.label;
    if (p.sub && p.running) txt += '　' + p.sub.label + ' ' + p.sub.done + '/' + p.sub.total;
    if (p.error) txt = p.error;
    box.querySelector('span').textContent = txt;
  }

  // ---------- 运行 / 更新 ----------
  function run(ids) {
    setRunProg({ percent: 0, done: 0, total: 0, elapsed_seconds: 0, running: true });
    post('/alert/run', ids ? { config_ids: ids } : {}).then(function (d) {
      if (!d.ok) { setRunProg({ percent: 100, error: d.error || '启动失败' }); return; }
      pollRun();
    });
  }
  function pollRun() {
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      py('/alert/progress').then(function (p) {
        if (!p.ok) { clearInterval(S.timer); S.timer = null; return; }
        S.runProg = p; setRunProg(p);
        if (!p.running) {
          clearInterval(S.timer); S.timer = null;
          S.tab = 'results';
          loadUnread();
          loadResults(function () { render(); });
        }
      });
    }, 800);
  }

  function fetchSource(src) {
    setFetchProg({ percent: 0, done: 0, total: 0, running: true, label: '' });
    post('/alert/fetch', { source: src }).then(function (d) {
      if (!d.ok) { setFetchProg({ percent: 100, error: d.error || '启动失败' }); return; }
      pollFetch();
    });
  }
  function pollFetch() {
    if (S.ftimer) clearInterval(S.ftimer);
    S.ftimer = setInterval(function () {
      py('/alert/fetch/progress').then(function (p) {
        if (!p.ok) { clearInterval(S.ftimer); S.ftimer = null; return; }
        S.fetchProg = p; setFetchProg(p);
        if (!p.running) {
          clearInterval(S.ftimer); S.ftimer = null;
          loadMeta(function () { if (S.tab === 'data') renderData(); });
        }
      });
    }, 800);
  }

  // ---------- 数据加载 ----------
  function loadConfigs(cb) {
    py('/alert/configs').then(function (d) {
      if (d.ok) S.configs = d.configs || [];
      if (cb) cb(); else if (S.tab === 'configs') renderConfigs();
    });
  }
  function loadResults(cb) {
    var q = '/alert/results?limit=1000';
    if (S.filter.type) q += '&type=' + encodeURIComponent(S.filter.type);
    if (S.filter.config_id) q += '&config_id=' + encodeURIComponent(S.filter.config_id);
    if (S.filter.unread_only) q += '&unread_only=1';
    py(q).then(function (d) {
      if (d.ok) { S.results = d.results || []; S.resultCount = d.count || 0; S.unread = d.unread_count || 0; S.err = null; }
      else S.err = d.error || '读取结果失败';
      setBadge();
      if (cb) cb(); else if (S.tab === 'results') renderResults();
    });
  }
  function loadUnread() {
    py('/alert/unread').then(function (d) {
      if (d.ok) { S.unread = d.count || 0; setBadge(); }
    });
  }
  function loadMeta(cb) {
    py('/alert/meta').then(function (d) {
      if (d.ok) S.meta = d;
      if (cb) cb();
    });
  }
  function loadBlocks() {
    if (S.blocks) return;
    py('/starsky/meta').then(function (d) { if (d.ok) S.blocks = d.blocks || []; });
  }

  // ---------- 渲染 dispatch ----------
  function render() {
    renderNavTabs();
    if (S.tab === 'configs') renderConfigs();
    else if (S.tab === 'results') renderResults();
    else renderData();
    setBadge();
    setRunProg(S.runProg);
  }
  function renderNavTabs() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-tab]'), function (b) {
      b.classList.toggle('on', b.dataset.tab === S.tab);
      b.onclick = function () {
        S.tab = b.dataset.tab;
        if (S.tab === 'results') loadResults(function () { render(); });
        else if (S.tab === 'configs') loadConfigs(function () { render(); });
        else render();
      };
    });
    var runBtn = document.getElementById('al-run');
    if (runBtn) runBtn.onclick = function () { run(null); };
  }

  function restore() {
    py('/alert/progress').then(function (p) {
      if (p.ok && p.running) { S.runProg = p; setRunProg(p); pollRun(); }
      else if (p.ok && p.total) { S.runProg = p; setRunProg(p); }
    });
    py('/alert/fetch/progress').then(function (p) {
      if (p.ok && p.running) { S.fetchProg = p; pollFetch(); }
    });
  }

  // ---------- 入口 ----------
  window.pageAlert = function () {
    document.getElementById('main').innerHTML = shell();
    renderNavTabs();
    document.getElementById('al-body').innerHTML = '<div class="card"><div class="empty">加载中…</div></div>';
    loadBlocks();
    var ready = function () {
      loadConfigs(function () {
        loadResults(function () {
          loadUnread();
          render();
          restore();
        });
      });
    };
    if (S.meta) ready();
    else loadMeta(ready);
    if (S.badgeTimer) clearInterval(S.badgeTimer);
    S.badgeTimer = setInterval(loadUnread, 5000);
  };

  window.disposeAlert = function () {
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
    if (S.ftimer) { clearInterval(S.ftimer); S.ftimer = null; }
    if (S.badgeTimer) { clearInterval(S.badgeTimer); S.badgeTimer = null; }
  };
})();
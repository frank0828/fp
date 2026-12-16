// 复盘平台 · AI 配置（供应商 API Key / Base URL / Model；保存回写 .env 立即生效）
// 后端：GET/POST /py/stock/ai/config、POST /py/stock/ai/test
(function () {
  'use strict';

  var S = { cfg: null, err: '', msg: '', busy: false, addOpen: false };
  var active = false;

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function post(path, body) {
    return fetch('/py' + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(function (r) {
      return r.text().then(function (t) {
        var d;
        try { d = JSON.parse(t); } catch (e) {
          d = { ok: false, error: '返回不是 JSON（HTTP ' + r.status + '）：' + t.slice(0, 120) };
        }
        if (d && d.ok === undefined) d.ok = r.ok;
        if (!r.ok && !d.error) d.error = 'HTTP ' + r.status;
        if (r.status === 404 && d.ok === false) {
          d.error = '接口 404：pyapi 是更新代码之前启动的旧进程（新路由只在启动时注册）。' +
            '请到「运维 → 服务控制」点「重启」，再回来刷新。';
        }
        return d;
      });
    }, function (e) {
      return { ok: false, error: '请求失败（pyapi 未启动？到「运维 → 服务控制」点「启动」）：' + e.message };
    });
  }

  function get(path) {
    return fetch('/py' + path).then(function (r) {
      return r.text().then(function (t) {
        var d;
        try { d = JSON.parse(t); } catch (e) {
          d = { ok: false, error: '返回不是 JSON（HTTP ' + r.status + '）：' + t.slice(0, 120) };
        }
        if (d && d.ok === undefined) d.ok = r.ok;
        if (!r.ok && !d.error) d.error = 'HTTP ' + r.status;
        if (r.status === 404 && d.ok === false) {
          d.error = '接口 404：pyapi 是旧进程（新路由只在启动时注册）。请到「运维 → 服务控制」点「重启」。';
        }
        return d;
      });
    }, function (e) {
      return { ok: false, error: '请求失败（pyapi 未启动？到「运维 → 服务控制」点「启动」）：' + e.message };
    });
  }

  function findProvider(name) {
    var arr = (S.cfg && S.cfg.providers) || [];
    for (var i = 0; i < arr.length; i++) {
      if (arr[i].name === name) return arr[i];
    }
    return null;
  }

  function setMsg(txt) {
    S.msg = txt || '';
    var el = document.getElementById('aiMsg');
    if (el) el.textContent = S.msg;
  }

  // ---------- 页面骨架 ----------
  function shell() {
    var h = '<div class="page">';
    h += '<div class="card" style="margin-bottom:10px">';
    h += '<h3>AI 配置 <em>个股分析 · AI 点评 · 保存即时生效</em></h3>';
    h += '<div class="st-mini" style="line-height:1.85">' +
      '配置写入服务器 <code>fupan_platform/.env</code>（<span id="aiEnvPath" class="dim">…</span>），' +
      'API Key 只保存在服务端，页面仅显示脱敏值。<br>' +
      '支持 <b>DeepSeek</b>、<b>MiniMax</b> 与<b>任意 OpenAI 兼容接口</b>（可新增多个供应商）；' +
      '点「保存」立即生效，<b>无需重启 pyapi</b>；「测试连接」会发一条极短请求验证 Key / Base URL / Model 是否可用。</div>';
    h += '<div class="kbar" style="margin-top:8px;margin-bottom:0">' +
      '<button class="btn" id="aiRefresh">刷新</button>' +
      '<a class="klink st-mini" href="#/stock" style="margin-left:4px">← 返回个股分析</a>' +
      '<span class="st-mini st-alert" id="aiMsg" style="font-size:11px"></span>' +
      '</div>';
    h += '</div>';
    h += '<div id="aiList"><div class="card"><div class="empty">加载中…</div></div></div>';
    h += '</div>';
    return h;
  }

  function field(label, inputHtml) {
    return '<label><span>' + esc(label) + '</span>' + inputHtml + '</label>';
  }

  function cardHtml(p) {
    var configured = !!p.configured;
    var tag = configured
      ? '<span class="st-tag ok">已配置' + (p.key_masked ? ' · ' + esc(p.key_masked) : '') + '</span>'
      : '<span class="st-tag warn">未配置</span>';
    var phKey = configured
      ? ('已配置（' + (p.key_masked || '') + '），留空保持不变')
      : '粘贴 API Key';
    var phBase = p.default_base_url ? ('留空用默认 ' + p.default_base_url) : '如 https://xxx/v1';
    var phModel = p.default_model ? ('留空用默认 ' + p.default_model) : '如 deepseek-chat';

    var h = '<div class="card ai-card" data-name="' + esc(p.name) + '" style="margin-bottom:10px">';
    h += '<div class="ai-head"><b>' + esc(p.label || p.name) + '</b>' +
      '<span class="pill">' + esc(p.name) + '</span>' + tag +
      (p.builtin ? '' : '<span class="pill">自定义</span>') +
      '<span class="st-mini">Key 环境变量：' + esc(p.key_env || '—') + '</span></div>';
    h += '<div class="ai-grid">' +
      field('API Key', '<input class="kinput ai-key" type="password" autocomplete="new-password" placeholder="' + esc(phKey) + '">') +
      field('Base URL', '<input class="kinput ai-base" value="' + esc(p.base_url || '') + '" placeholder="' + esc(phBase) + '">') +
      field('Model', '<input class="kinput ai-model" value="' + esc(p.model || '') + '" placeholder="' + esc(phModel) + '">') +
      '</div>';
    h += '<div class="ai-actions">' +
      '<button class="btn ai-save">保存</button>' +
      '<button class="btn ai-test">测试连接</button>' +
      (configured ? '<button class="btn ai-clear">清除 Key</button>' : '') +
      (p.builtin ? '' : '<button class="btn ai-del">删除</button>') +
      '<span class="ai-res st-mini dim"></span>' +
      '</div>';
    return h + '</div>';
  }

  function addCardHtml() {
    var h = '<div class="card ai-new" style="margin-bottom:10px">';
    h += '<h3>新增 OpenAI 兼容供应商 <em>写入 .env 的 LLM_PROVIDERS</em></h3>';
    h += '<div class="ai-grid">' +
      field('标识 name（字母开头，可含数字/_/-）', '<input class="kinput" id="aiNewName" placeholder="如 qwen">') +
      field('显示名 label', '<input class="kinput" id="aiNewLabel" placeholder="如 通义千问">') +
      field('Key 环境变量（可留空自动生成）', '<input class="kinput" id="aiNewKeyEnv" placeholder="留空自动：QWEN_API_KEY">') +
      field('Base URL（必填）', '<input class="kinput" id="aiNewBase" placeholder="https://dashscope.aliyuncs.com/compatible-mode/v1">') +
      field('Model（必填）', '<input class="kinput" id="aiNewModel" placeholder="qwen-plus">') +
      field('API Key', '<input class="kinput" id="aiNewKey" type="password" autocomplete="new-password" placeholder="sk-...">') +
      '</div>';
    h += '<div class="ai-actions">' +
      '<button class="btn" id="aiAddSave">新增并保存</button>' +
      '<button class="btn" id="aiAddCancel">取消</button>' +
      '<span class="st-mini st-alert" id="aiAddRes"></span>' +
      '</div>';
    return h + '</div>';
  }

  // ---------- 单卡片交互 ----------
  function setRes(card, txt, ok) {
    var el = card.querySelector('.ai-res');
    if (!el) return;
    el.className = 'ai-res st-mini ' + (ok === true ? '' : (ok === false ? 'st-alert' : 'dim'));
    el.style.color = ok === true ? 'var(--ok)' : '';
    el.textContent = txt || '';
  }

  function bindCard(card) {
    var name = card.dataset.name;
    var p = findProvider(name);
    if (!p) return;
    var keyEl = card.querySelector('.ai-key');
    var baseEl = card.querySelector('.ai-base');
    var modelEl = card.querySelector('.ai-model');

    function body(extra) {
      var o = {
        action: 'save', name: name,
        base_url: baseEl ? baseEl.value.trim() : '',
        model: modelEl ? modelEl.value.trim() : ''
      };
      var k = keyEl ? keyEl.value.trim() : '';
      if (k) o.api_key = k;
      if (extra) Object.keys(extra).forEach(function (x) { o[x] = extra[x]; });
      return o;
    }

    function replaceCard(cfg) {
      S.cfg = cfg;
      var np = findProvider(name) || p;
      var tmp = document.createElement('div');
      tmp.innerHTML = cardHtml(np);
      var fresh = tmp.firstChild;
      card.parentNode.replaceChild(fresh, card);
      bindCard(fresh);
      return fresh;
    }

    var saveBtn = card.querySelector('.ai-save');
    if (saveBtn) saveBtn.onclick = function () {
      if (S.busy) return;
      S.busy = true;
      setRes(card, '保存中…');
      post('/stock/ai/config', body()).then(function (d) {
        S.busy = false;
        if (d && d.ok && d.providers) {
          var fresh = replaceCard(d);
          setRes(fresh, '已保存，立即生效', true);
          setMsg('已保存：' + ((findProvider(name) || p).label || name) + '（无需重启 pyapi）');
        } else {
          setRes(card, '保存失败：' + ((d && d.error) || '未知错误'), false);
        }
      });
    };

    var testBtn = card.querySelector('.ai-test');
    if (testBtn) testBtn.onclick = function () {
      if (S.busy) return;
      S.busy = true;
      setRes(card, '测试中…');
      post('/stock/ai/test', body({ action: undefined })).then(function (d) {
        S.busy = false;
        if (d && d.ok) {
          setRes(card, '测试通过 · ' + (d.model || '') + ' · 耗时 ' + (d.elapsed != null ? d.elapsed + 's' : '—') +
            (d.text ? ' · 回复「' + d.text + '」' : ''), true);
        } else {
          setRes(card, '测试失败：' + ((d && d.error) || '未知错误'), false);
        }
      });
    };

    var clearBtn = card.querySelector('.ai-clear');
    if (clearBtn) clearBtn.onclick = function () {
      if (!window.confirm('清除 ' + (p.label || name) + ' 已保存的 API Key？（.env 中置空）')) return;
      if (S.busy) return;
      S.busy = true;
      setRes(card, '清除中…');
      post('/stock/ai/config', body({ clear_key: true })).then(function (d) {
        S.busy = false;
        if (d && d.ok && d.providers) {
          var fresh = replaceCard(d);
          setRes(fresh, 'Key 已清除', true);
          setMsg('已清除 ' + (p.label || name) + ' 的 API Key');
        } else {
          setRes(card, '清除失败：' + ((d && d.error) || '未知错误'), false);
        }
      });
    };

    var delBtn = card.querySelector('.ai-del');
    if (delBtn) delBtn.onclick = function () {
      if (!window.confirm('删除自定义供应商「' + (p.label || name) + '」？\n会从 .env 的 LLM_PROVIDERS 中移除，并删除它的 Key 环境变量（若未被其他供应商共用）。')) return;
      if (S.busy) return;
      S.busy = true;
      setRes(card, '删除中…');
      post('/stock/ai/config', { action: 'delete', name: name }).then(function (d) {
        S.busy = false;
        if (d && d.ok && d.providers) {
          S.cfg = d;
          if (card.parentNode) card.parentNode.removeChild(card);
          setMsg('已删除自定义供应商：' + (p.label || name));
        } else {
          setRes(card, '删除失败：' + ((d && d.error) || '未知错误'), false);
        }
      });
    };
  }

  // ---------- 新增表单 ----------
  function bindAdd() {
    var save = document.getElementById('aiAddSave');
    var cancel = document.getElementById('aiAddCancel');
    var res = document.getElementById('aiAddRes');
    if (cancel) cancel.onclick = function () {
      S.addOpen = false;
      renderList();
    };
    if (!save) return;
    save.onclick = function () {
      if (S.busy) return;
      var g = function (id) {
        var el = document.getElementById(id);
        return el ? el.value.trim() : '';
      };
      var payload = {
        action: 'add',
        name: g('aiNewName'),
        label: g('aiNewLabel'),
        key_env: g('aiNewKeyEnv'),
        base_url: g('aiNewBase'),
        model: g('aiNewModel'),
        api_key: g('aiNewKey')
      };
      if (res) { res.className = 'st-mini st-alert'; res.textContent = '保存中…'; }
      S.busy = true;
      post('/stock/ai/config', payload).then(function (d) {
        S.busy = false;
        if (d && d.ok && d.providers) {
          S.cfg = d;
          S.addOpen = false;
          renderList();
          setMsg('已新增自定义供应商：' + (payload.label || payload.name) + '（立即生效）');
        } else if (res) {
          res.textContent = '新增失败：' + ((d && d.error) || '未知错误');
        }
      });
    };
  }

  // ---------- 列表渲染 ----------
  function renderList() {
    var box = document.getElementById('aiList');
    if (!box) return;
    var envEl = document.getElementById('aiEnvPath');
    if (envEl && S.cfg) envEl.textContent = S.cfg.env_path || '';

    if (S.err && !S.cfg) {
      box.innerHTML = '<div class="card"><div class="empty">读取 AI 配置失败：' + esc(S.err) + '</div></div>';
      return;
    }
    if (!S.cfg) {
      box.innerHTML = '<div class="card"><div class="empty">加载中…</div></div>';
      return;
    }
    var arr = S.cfg.providers || [];
    var h = '';
    arr.forEach(function (p) { h += cardHtml(p); });
    if (S.addOpen) {
      h += addCardHtml();
    } else {
      h += '<div class="card" style="margin-bottom:10px"><button class="btn" id="aiAddOpen">＋ 新增 OpenAI 兼容供应商</button>' +
        '<span class="st-mini dim" style="margin-left:8px">写入 .env 的 LLM_PROVIDERS（自定义供应商同样支持测试与保存）</span></div>';
    }
    box.innerHTML = h;

    Array.prototype.forEach.call(box.querySelectorAll('.ai-card'), function (card) { bindCard(card); });
    var open = document.getElementById('aiAddOpen');
    if (open) open.onclick = function () { S.addOpen = true; renderList(); };
    bindAdd();
  }

  function load() {
    S.err = '';
    return get('/stock/ai/config').then(function (d) {
      if (d && d.ok && d.providers) {
        S.cfg = d;
      } else {
        S.cfg = null;
        S.err = (d && d.error) || '读取失败';
      }
      if (active) renderList();
    });
  }

  // ---------- 页面入口 ----------
  window.pageAIConfig = function () {
    active = true;
    S.busy = false;
    S.addOpen = false;
    S.msg = '';
    var main = document.getElementById('main');
    if (!main) return;
    main.innerHTML = shell();
    var refresh = document.getElementById('aiRefresh');
    if (refresh) refresh.onclick = function () { S.msg = ''; setMsg(''); load(); };
    load();
  };

  window.disposeAIConfig = function () {
    active = false;
  };
})();

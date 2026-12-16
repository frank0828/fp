// 复盘平台 · K 线看盘（统一页）
// 周期、主图叠加、副图、缩放平移与悬停由 chart.js 统一提供。
(function () {
  'use strict';

  var S = {
    code: '000001',
    period: 'day',
    limit: 250,
    ma: true,
    boll: false,
    td9: false,
    hp: false,
    golden: false,
    subs: [{ id: 'volume', params: [5, 10] }, { id: 'macd', params: [12, 26, 9] }, { id: 'kdj', params: [9, 3, 3] }],
    candleStyle: 'solid',
    mainHeight: 360,
    subHeight: 150,
    maPeriods: [5, 10, 20, 60],
    bollParams: [20, 2],
    data: null,
  };

  var chartHandle = null;
  var requestId = 0, controller = null, active = false, symbols = [];
  var navCtx = null; // { source, label, codes: [{code,name}], index }
  var PERIOD_LABEL = { day: '日线', week: '周线', month: '月线', quarter: '季线', year: '年线', '1min': '1 分钟', '2min': '2 分钟', '5min': '5 分钟', '15min': '15 分钟', '30min': '30 分钟', '60min': '60 分钟', '120min': '120 分钟' };
  var SUBS = {
    volume: { name: '成交量', defaults: [5, 10], hint: '量均线周期' },
    amount: { name: '成交额', defaults: [5, 10], hint: '额均线周期' },
    macd: { name: 'MACD', defaults: [12, 26, 9], hint: '快线,慢线,信号线' },
    kdj: { name: 'KDJ', defaults: [9, 3, 3], hint: 'RSV周期,K平滑,D平滑' },
    rsi: { name: 'RSI', defaults: [6, 12, 24], hint: '三条RSI周期' },
    wr: { name: 'WR', defaults: [10, 6], hint: '两条威廉指标周期' },
    cci: { name: 'CCI', defaults: [14], hint: '典型价窗口周期' },
    bias: { name: 'BIAS', defaults: [6, 12, 24], hint: '三条乖离率周期' },
    obv: { name: 'OBV', defaults: [30], hint: 'OBV均线周期' },
    atr: { name: 'ATR', defaults: [14], hint: '真实波幅Wilder平滑周期' },
    bbgap: { name: '牛熊线·快慢差%', defaults: [39, 99], hint: '决策线/慢线的 EMA 周期' },
    gsgap: { name: 'GS·乖离%', defaults: [3, 7, 13, 27], hint: '四条均线周期' },
    radar: { name: '主力雷达', defaults: [7, 11], hint: '主力线/散户线的均线周期' },
    trendradar: { name: '趋势雷达', defaults: [10, 25], hint: '区间低点/高点周期' },
    orgact: { name: '机构活跃度', defaults: [1], hint: '无需参数（占位，不参与计算）' },
  };
  var LINE_COLORS = ['#e8ce63', '#7fb5ff', '#cf8aff', '#55d6be'];
  function validParams(id, values) {
    return SUBS[id] && Array.isArray(values) && values.length === SUBS[id].defaults.length &&
      values.every(function (v) { return Number.isInteger(v) && v >= 1 && v <= 500; }) &&
      (id !== 'macd' || values[0] < values[1]);
  }
  try {
    var saved = JSON.parse(localStorage.getItem('fupan_chart_settings_v2') || 'null');
    if (saved) {
      if (PERIOD_LABEL[saved.period]) S.period = saved.period;
      if ([120, 250, 500, 1000, 0].includes(saved.limit)) S.limit = saved.limit;
      if (Array.isArray(saved.subs) && saved.subs.length <= 8 && saved.subs.every(function (s) { return validParams(s.id, s.params); })) S.subs = saved.subs;
      ['ma', 'boll', 'td9', 'hp', 'golden'].forEach(function (k) { if (typeof saved[k] === 'boolean') S[k] = saved[k]; });
      if (['solid', 'hollow'].includes(saved.candleStyle)) S.candleStyle = saved.candleStyle;
      if ([300, 360, 440, 520].includes(saved.mainHeight)) S.mainHeight = saved.mainHeight;
      if ([120, 150, 180, 220].includes(saved.subHeight)) S.subHeight = saved.subHeight;
      if (Array.isArray(saved.maPeriods) && saved.maPeriods.length >= 1 && saved.maPeriods.length <= 8 && saved.maPeriods.every(function (v) { return Number.isInteger(v) && v > 0 && v <= 500; })) S.maPeriods = saved.maPeriods;
      if (Array.isArray(saved.bollParams) && saved.bollParams.length === 2 && Number.isInteger(saved.bollParams[0]) && saved.bollParams[0] >= 2 && saved.bollParams[0] <= 500 && saved.bollParams[1] > 0 && saved.bollParams[1] <= 10) S.bollParams = saved.bollParams;
    }
  } catch (e) { /* 损坏的界面偏好不影响行情读取 */ }
  function saveSettings() {
    try { var prefs = Object.assign({}, S); delete prefs.data; localStorage.setItem('fupan_chart_settings_v2', JSON.stringify(prefs)); } catch (e) { /* 本地存储不可用时仍允许浏览 */ }
  }

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function num(v, d) {
    if (v === null || v === undefined || Number.isNaN(v)) return '—';
    return Number(v).toFixed(d === undefined ? 2 : d);
  }

  // ---------- 指标 ----------
  function ma(arr, n) {
    var out = new Array(arr.length).fill(null);
    var sum = 0;
    for (var i = 0; i < arr.length; i++) {
      sum += arr[i];
      if (i >= n) sum -= arr[i - n];
      if (i >= n - 1) out[i] = sum / n;
    }
    return out;
  }

  function ema(arr, n) {
    var out = new Array(arr.length);
    var k = 2 / (n + 1);
    out[0] = arr[0];
    for (var i = 1; i < arr.length; i++) out[i] = arr[i] * k + out[i - 1] * (1 - k);
    return out;
  }

  // 跳过 null 的 EMA：从第一个有效值开始递推，之前的保持 null（与 Python 侧 _ema_series 一致）
  function emaSkipNull(arr, n) {
    var out = new Array(arr.length).fill(null);
    var k = 2 / (n + 1), prev = null;
    for (var i = 0; i < arr.length; i++) {
      var v = arr[i];
      if (v === null || v === undefined || !isFinite(v)) continue;
      prev = prev === null ? v : v * k + prev * (1 - k);
      out[i] = prev;
    }
    return out;
  }

  // 滚动极值：LLV / HHV（含当日）
  function rollingExt(arr, n, wantMax) {
    var out = new Array(arr.length);
    for (var i = 0; i < arr.length; i++) {
      var s = Math.max(0, i - n + 1), v = arr[s];
      for (var j = s + 1; j <= i; j++) v = wantMax ? Math.max(v, arr[j]) : Math.min(v, arr[j]);
      out[i] = v;
    }
    return out;
  }

  function boll(arr, n, width) {
    var mid = ma(arr, n);
    var up = new Array(arr.length).fill(null);
    var low = new Array(arr.length).fill(null);
    for (var i = 0; i < arr.length; i++) {
      if (mid[i] === null) continue;
      var s = 0;
      for (var j = i - n + 1; j <= i; j++) s += (arr[j] - mid[i]) * (arr[j] - mid[i]);
      var sd = Math.sqrt(s / n);
      up[i] = mid[i] + width * sd;
      low[i] = mid[i] - width * sd;
    }
    return { mid: mid, up: up, low: low };
  }

  function macd(arr, fast, slow, signal) {
    var f = ema(arr, fast), s = ema(arr, slow);
    var dif = arr.map(function (_, i) { return f[i] - s[i]; });
    var dea = ema(dif, signal);
    var bar = dif.map(function (v, i) { return (v - dea[i]) * 2; });
    return { dif: dif, dea: dea, bar: bar };
  }

  function kdj(bars, n1, n2, n3) {
    var K = new Array(bars.length).fill(null);
    var D = new Array(bars.length).fill(null);
    var J = new Array(bars.length).fill(null);
    var k = 50, d = 50;
    for (var i = 0; i < bars.length; i++) {
      if (i < n1 - 1) continue;
      var hi = -Infinity, lo = Infinity;
      for (var j = i - n1 + 1; j <= i; j++) {
        if (bars[j].h > hi) hi = bars[j].h;
        if (bars[j].l < lo) lo = bars[j].l;
      }
      var rsv = hi === lo ? 50 : (bars[i].c - lo) / (hi - lo) * 100;
      k = ((n2 - 1) * k + rsv) / n2;
      d = ((n3 - 1) * d + k) / n3;
      K[i] = k; D[i] = d; J[i] = 3 * k - 2 * d;
    }
    return { K: K, D: D, J: J };
  }

  function rsi(closes, n) {
    var out = new Array(closes.length).fill(null);
    var au = null, ad = null;
    for (var i = 1; i < closes.length; i++) {
      var diff = closes[i] - closes[i - 1];
      var u = diff > 0 ? diff : 0;
      var dn = diff < 0 ? -diff : 0;
      if (au === null) {
        if (i < n) continue;
        var su = 0, sd = 0;
        for (var j = 1; j <= n; j++) {
          var dd = closes[j] - closes[j - 1];
          su += dd > 0 ? dd : 0;
          sd += dd < 0 ? -dd : 0;
        }
        au = su / n; ad = sd / n;
      } else {
        au = (au * (n - 1) + u) / n;
        ad = (ad * (n - 1) + dn) / n;
      }
      out[i] = ad === 0 ? 100 : 100 - 100 / (1 + au / ad);
    }
    return out;
  }

  function extraIndicator(id, bars, closes, params) {
    var lines = [], guides = [], min, max;
    function add(name, series) { lines.push({ name: name, series: series, color: LINE_COLORS[lines.length % 4] }); }
    if (id === 'wr') {
      min = 0; max = 100; guides = [20, 80];
      params.forEach(function (n) {
        add('WR' + n, bars.map(function (b, i) {
          if (i < n - 1) return null;
          var hi = -Infinity, lo = Infinity;
          for (var j = i - n + 1; j <= i; j++) { hi = Math.max(hi, bars[j].h); lo = Math.min(lo, bars[j].l); }
          return hi === lo ? null : (hi - b.c) / (hi - lo) * 100;
        }));
      });
    } else if (id === 'bias') {
      guides = [0];
      params.forEach(function (n) { var avg = ma(closes, n); add('BIAS' + n, closes.map(function (c, i) { return avg[i] > 0 ? (c / avg[i] - 1) * 100 : null; })); });
    } else if (id === 'cci') {
      guides = [-100, 0, 100]; var n = params[0];
      var tp = bars.map(function (b) { return (b.h + b.l + b.c) / 3; }), avg = ma(tp, n);
      add('CCI' + n, tp.map(function (v, i) {
        if (avg[i] == null) return null;
        var md = 0; for (var j = i - n + 1; j <= i; j++) md += Math.abs(tp[j] - avg[i]);
        return md ? (v - avg[i]) / (0.015 * md / n) : null;
      }));
    } else if (id === 'obv') {
      var sum = 0, obv = bars.map(function (b, i) { if (i) sum += b.c > bars[i - 1].c ? b.v : (b.c < bars[i - 1].c ? -b.v : 0); return sum; });
      add('OBV(手)', obv); add('MA' + params[0], ma(obv, params[0]));
    } else if (id === 'atr') {
      var n = params[0], tr = bars.map(function (b, i) { return i ? Math.max(b.h - b.l, Math.abs(b.h - bars[i - 1].c), Math.abs(b.l - bars[i - 1].c)) : b.h - b.l; });
      var atr = new Array(bars.length).fill(null), total = 0;
      tr.forEach(function (v, i) { if (i < n) total += v; if (i === n - 1) atr[i] = total / n; else if (i >= n) atr[i] = (atr[i - 1] * (n - 1) + v) / n; });
      add('ATR' + n, atr);
    } else if (id === 'bbgap') {
      // 牛熊线快慢差% = (EMA(加权价,39) / EMA(加权价,99) - 1) × 100
      guides = [0];
      var jcx = bars.map(function (b) { return (b.h + b.l + b.o + 2 * b.c) / 5; });
      var bf = ema(jcx, params[0]), bs = ema(jcx, params[1]);
      add('快慢差%', jcx.map(function (_, i) { return bs[i] ? (bf[i] / bs[i] - 1) * 100 : null; }));
    } else if (id === 'gsgap') {
      // GS乖离% = (加权价 / 四均线均值 - 1) × 100
      guides = [0];
      var ga = bars.map(function (b) { return (b.h + b.l + 2 * b.o + 6 * b.c) / 10; });
      var gmas = params.map(function (n) { return ma(closes, n); });
      var gbb = closes.map(function (_, i) {
        var sum = 0;
        for (var j = 0; j < gmas.length; j++) {
          if (gmas[j][i] === null || gmas[j][i] === undefined) return null;
          sum += gmas[j][i];
        }
        return sum / gmas.length;
      });
      add('乖离%', ga.map(function (v, i) { return gbb[i] ? (v / gbb[i] - 1) * 100 : null; }));
    } else if (id === 'radar') {
      // 主力雷达：EMA((C-MA7)/MA7*480,2)*5 与 EMA((C-MA11)/MA11*480,7)*5
      guides = [0];
      var rm1 = ma(closes, params[0]), rm2 = ma(closes, params[1]);
      var rd1 = closes.map(function (c, i) { return rm1[i] ? (c - rm1[i]) / rm1[i] * 480 : null; });
      var rd2 = closes.map(function (c, i) { return rm2[i] ? (c - rm2[i]) / rm2[i] * 480 : null; });
      add('主力线', emaSkipNull(rd1, 2).map(function (v) { return v === null ? null : v * 5; }));
      add('散户线', emaSkipNull(rd2, 7).map(function (v) { return v === null ? null : v * 5; }));
    } else if (id === 'trendradar') {
      // 趋势雷达：EMA(EMA((C-LLV10)/(HHV25-LLV10)*4,4),3)
      var tl = rollingExt(bars.map(function (b) { return b.l; }), params[0], false);
      var th = rollingExt(bars.map(function (b) { return b.h; }), params[1], true);
      var bdx = closes.map(function (c, i) {
        var span = th[i] - tl[i];
        return span ? (c - tl[i]) / (span + 1e-4) * 4 : null;
      });
      var wave = emaSkipNull(bdx, 4);
      add('波动线', wave);
      add('平均线', emaSkipNull(wave, 3));
      guides = [0.5, 1.75, 3.2];
    } else if (id === 'orgact') {
      // 机构活跃度：七种振幅取最大 × 1.2
      guides = [1.56, 3, 6];
      add('MX', bars.map(function (b, i) {
        var mc = Math.max(b.c, b.o), mo = Math.min(b.c, b.o);
        var sy = (b.h - mc) / mc * 100;
        var xy = b.l ? (mo - b.l) / b.l * 100 : 0;
        var pc = i ? bars[i - 1].c : b.o;
        var ft = i ? (b.c - pc) / pc * 100 : 0;
        var gk = i ? (b.o - pc) / pc * 100 : 0;
        var yt = b.o ? (b.c - b.o) / b.o * 100 : 0;
        return Math.max(sy + xy, ft, yt + xy, yt + sy, xy, sy, gk) * 1.2;
      }));
    }
    return { type: 'indicator', min: min, max: max, guides: guides, lines: lines };
  }

  // ---------- 页面 ----------
  function shell() {
    var h = '<div class="page chart-page">';
    h += '<div class="card chart-workspace" id="cworkspace" style="margin-bottom:10px">';
    h += '<h3>K 线看盘 <em id="cmeta">输入代码后加载</em></h3>';

    h += '<div class="kbar">';
    h += '<input id="ccode" class="kinput" list="csymbols" aria-label="股票代码或名称" placeholder="代码 / 名称" value="' + esc(S.code) + '"><datalist id="csymbols"></datalist>';
        h += '<button class="btn" id="cgo">加载</button><button class="btn" id="cprev" title="上一只 (PageUp)">上一只</button><button class="btn" id="cnext" title="下一只 (PageDown)">下一只</button>';
        h += '<button class="btn" id="canalyze" title="个股综合分析（超短线/打板视角）">综合分析</button>';
    h += '<span id="cnavctx" class="dim" style="margin-left:8px;font-size:12px"></span>';
    h += '<span class="ksep"></span><span class="dim">周期</span>';
    Object.keys(PERIOD_LABEL).forEach(function (p) {
      h += '<button class="btn' + (S.period === p ? ' on' : '') + '" data-period="' + p + '">' + PERIOD_LABEL[p] + '</button>';
    });
    h += '</div><div class="kbar"><span class="dim">可见范围</span>';
    [120, 250, 500, 1000, 0].forEach(function (v) {
      h += '<button class="btn' + (S.limit === v ? ' on' : '') + '" data-limit="' + v + '">' + (v ? v + ' 根' : '全部历史') + '</button>';
    });
    h += '</div>';

    h += '<div class="kbar">';
    h += '<span class="dim">主图</span>';
    h += '<button class="btn' + (S.ma ? ' on' : '') + '" data-k="ma">MA</button>';
    h += '<button class="btn' + (S.boll ? ' on' : '') + '" data-k="boll">BOLL</button>';
    h += '<button class="btn' + (S.td9 ? ' on' : '') + '" data-k="td9" title="神奇九转（TD9，推断口径）">九转</button>';
    h += '<button class="btn' + (S.hp ? ' on' : '') + '" data-k="hp" title="撑压解读（热键70，日线口径）">撑压</button>';
    h += '<button class="btn' + (S.golden ? ' on' : '') + '" data-k="golden" title="黄金分割（热键71，日线口径）">黄金分割</button>';
    h += '<span class="ksep"></span><button class="btn" id="cvp" title="价量分布（热键F2）">价量分布</button>';
    h += '<button class="btn" id="cprofile" title="四度空间 Market Profile/TPO（热键F3，分钟近似推断）">四度空间</button>';
    h += '<button class="btn" id="csim" title="未来预演：假想K线重算指标（日线口径）">未来预演</button>';
    h += '<span class="ksep"></span><label>副图数量 <select id="ccount">';
    for (var count = 0; count <= 8; count++) h += '<option value="' + count + '"' + (count === S.subs.length ? ' selected' : '') + '>' + count + ' 个</option>';
    h += '</select></label><button class="btn" id="cfocus">专注看盘</button></div>';
    h += '<div id="csubsettings" class="kbar"></div>';
    h += '<details class="chart-settings"><summary>主图参数与布局</summary><div class="kbar">';
    h += '<label>MA周期 <input id="cmaparams" class="kinput" value="' + S.maPeriods.join(',') + '"></label>';
    h += '<label>BOLL周期,倍数 <input id="cbollparams" class="kinput" value="' + S.bollParams.join(',') + '"></label>';
    h += '<label>K线样式 <select id="cstyle"><option value="solid">实心</option><option value="hollow"' + (S.candleStyle === 'hollow' ? ' selected' : '') + '>阳线空心</option></select></label>';
    h += '<label>主图高度 <select id="cmainheight">' + heightOptions([300, 360, 440, 520], S.mainHeight) + '</select></label>';
    h += '<label>副图高度 <select id="csubheight">' + heightOptions([120, 150, 180, 220], S.subHeight) + '</select></label>';
    h += '<button class="btn" id="capplyparams">应用参数</button></div></details>';
    h += '<div class="kbar"><button class="btn" id="czoomout">− 缩小</button><button class="btn" id="czoomin">＋ 放大</button>';
    h += '<button class="btn" id="cback">← 前移</button><button class="btn" id="cforward">后移 →</button><button class="btn" id="clatest">回到最新</button>';
    h += '<label>日期定位 <input type="date" id="cdate"></label><button class="btn" id="clocate">定位</button>';
    h += '<label>区间 <input type="date" id="cfrom"></label><span>—</span><input type="date" id="cto" aria-label="结束日期"><button class="btn" id="crange">查看区间</button><button class="btn" id="crangestat" title="对起止日期做区间统计（也可在图上右键拖选）">区间统计</button><button class="btn" id="cpattern" title="把框选K线走势作为模板，全市场相似度匹配（仅日线）">形态选股</button></div>';
    h += '<div id="cquote" class="chart-quote" aria-live="off">等待行情</div>';
    h += '<div class="kchart"><canvas id="cc"></canvas></div>';
    h += '<div class="chart-navigation"><span id="cview"></span><input id="cscroll" type="range" min="0" max="1" value="1" aria-label="历史平移滑块"></div>';
    h += '<div id="cstatus" role="status" class="chart-status"></div>';
    h += '<div class="klegend" id="clegend"></div>';
    h += '<div class="dim" id="cnote" style="margin-top:6px;font-size:11px"></div>';
    h += '</div>';

    h += '<div class="card" id="crangecard" style="display:none;margin-bottom:10px"><h3>区间统计 <em id="crangemeta"></em><button class="btn" id="crangecpattern" style="margin-left:auto" title="以此区间K线走势为模板做形态选股">形态选股</button><button class="btn" id="crangeclose">关闭</button></h3><div id="crangebody"></div></div>';

    h += '<div class="card" id="clevelcard" style="display:none;margin-bottom:10px"><h3>撑压 / 黄金分割 <em id="clevelmeta"></em><button class="btn" id="clevelclose" style="margin-left:auto">关闭</button></h3><div id="clevelbody"></div></div>';

    h += '<div class="card" id="cvpcard" style="display:none;margin-bottom:10px"><h3>价量分布 <em id="cvpmeta"></em><button class="btn" id="cvpclose" style="margin-left:auto">关闭</button></h3>';
    h += '<div class="kbar"><span class="dim">统计窗口</span><select id="cvpwin"><option value="view">可见区间</option><option value="60">近 60 根</option><option value="120">近 120 根</option><option value="250">近 250 根</option></select></div>';
    h += '<div id="cvpbody"></div></div>';

    h += '<div class="card" id="cprofilecard" style="display:none;margin-bottom:10px"><h3>四度空间 <em id="cprofilemeta"></em><button class="btn" id="cprofileclose" style="margin-left:auto">关闭</button></h3>';
    h += '<div class="kbar"><label>交易日 <select id="cprofiledate" class="kinput"></select></label><span class="dim" id="cprofileinfo"></span></div>';
    h += '<div id="cprofilebody"></div></div>';

    h += '<div class="card" id="csimcard" style="display:none;margin-bottom:10px"><h3>未来预演 <em>假想情景推演 · 非真实数据</em><button class="btn" id="csimclose" style="margin-left:auto">关闭</button></h3>';
    h += '<div id="csimrows"></div>';
    h += '<div class="kbar" style="margin-top:6px"><button class="btn" id="csimadd">＋添加一天</button><button class="btn" id="csimapply">应用预演</button><button class="btn" id="csimexit">退出预演</button></div>';
    h += '<div class="dim" style="margin-top:6px;font-size:11px">口径：开=前收，收=前收×(1+涨跌幅%)，高/低=开收的较大/较小者（无影线），量=输入值，额≈收×量；日期顺延跳过周末（不含节假日）。预演仅重算 MA/BOLL 与副图指标；撑压/黄金分割/九转/区间统计/价量分布仍基于真实K线。仅日线周期。</div></div>';

    h += '<details class="card"><summary>可见区间末 20 根 · OHLCV 明细</summary><div id="ctable"><div class="empty">暂无</div></div></details>';
    h += '</div>';
    return h;
  }

  function heightOptions(values, selected) { return values.map(function (v) { return '<option' + (v === selected ? ' selected' : '') + '>' + v + '</option>'; }).join(''); }
  function subSettings() {
    var el = document.getElementById('csubsettings');
    el.innerHTML = S.subs.map(function (s, i) {
      return '<div class="chart-sub-setting"><label>副图' + (i + 1) + ' <select data-sub-index="' + i + '">' + Object.keys(SUBS).map(function (id) { return '<option value="' + id + '"' + (s.id === id ? ' selected' : '') + '>' + SUBS[id].name + '</option>'; }).join('') +
        '</select></label><input class="kinput" data-sub-params="' + i + '" aria-label="副图' + (i + 1) + '参数" title="' + SUBS[s.id].hint + '（1~500，用逗号分隔，回车或失焦应用）" value="' + s.params.join(',') + '">' +
        '<button class="btn" data-move-sub="' + i + '" title="上移">↑</button><button class="btn" data-remove-sub="' + i + '" title="移除此副图">×</button></div>';
    }).join('');
  }

  function subPane(bars, closes, s) {
    if (s.id === 'macd') {
      var m = macd(closes, s.params[0], s.params[1], s.params[2]);
      return {
        type: 'macd', ratio: 0.3, bar: m.bar,
        lines: [
          { name: 'DIF', series: m.dif, color: 'accent', width: 1.2 },
          { name: 'DEA', series: m.dea, color: 'muted', width: 1.2, dash: [3, 2] },
        ],
      };
    }
    if (s.id === 'kdj') {
      var k = kdj(bars, s.params[0], s.params[1], s.params[2]);
      return {
        type: 'indicator', ratio: 0.3, min: 0, max: 100, expand: true, guides: [20, 80],
        lines: [
          { name: 'K', series: k.K, color: 'accent', width: 1.3 },
          { name: 'D', series: k.D, color: 'up', width: 1.1 },
          { name: 'J', series: k.J, color: 'down', width: 1.1, dash: [4, 3] },
        ],
      };
    }
    if (s.id === 'rsi') return {
      type: 'indicator', min: 0, max: 100, guides: [30, 70],
      lines: s.params.map(function (n, i) { return { name: 'RSI' + n, series: rsi(closes, n), color: LINE_COLORS[i] }; }),
    };
    if (s.id === 'volume' || s.id === 'amount') {
      var values = bars.map(function (b) { return s.id === 'volume' ? b.v : b.a / 1e8; });
      return { type: 'volume', values: values, unit: s.id === 'volume' ? '手' : '亿', lines: s.params.map(function (n, i) { return { name: 'MA' + n, series: ma(values, n), color: LINE_COLORS[i] }; }) };
    }
    return extraIndicator(s.id, bars, closes, s.params);
  }

  function draw(resetView) {
    if (!active || !S.data) return;
    var simBars = sim && sim.bars ? sim.bars : [];
    var raw = S.data.bars.concat(simBars);
    var realN = S.data.bars.length;
    var n = raw.length;
    if (!n) return;
    var host = document.getElementById('main');
    host = host ? host.querySelector('.kchart') : null;
    if (!host || !window.KChart) return;

    // 日线成交量单位是股，统一换算成手；分钟数据本来就是手
    var bars = raw.map(function (b) {
      return {
        date: b.date, o: b.o, h: b.h, l: b.l, c: b.c,
        v: S.data.volumeUnit === '股' ? (b.v || 0) / 100 : (b.v || 0),
        a: b.a || 0, prev: b.prev, pct: b.pct, startDate: b.startDate, partial: b.partial, sim: b.sim,
      };
    });
    // 撑压/黄金分割/九转只基于真实K线，预演K线不参与
    var realBars = simBars.length ? bars.slice(0, realN) : bars;
    var closes = bars.map(function (b) { return b.c; });
    var overlays = [];
    var markers = [];
    var hlines = [];
    var td9arr = S.td9 ? td9(realBars) : null;

    if (S.td9 && td9arr) {
      td9arr.forEach(function (t, i) {
        if (!t) return;
        markers.push({ idx: i, price: t.dir > 0 ? bars[i].h : bars[i].l, dir: t.dir > 0 ? 'above' : 'below', color: t.dir > 0 ? 'up' : 'down', text: String(t.count), textOnly: true, size: t.count === 9 ? 13 : 9 });
      });
    }
    if (S.period === 'day' && S.hp) {
      var lv = swingLevels(realBars);
      hlines.push({ price: lv.press, color: 'up', label: '压力 ' + num(lv.press), width: hpSel === 1 ? 2 : 1, dash: hpSel === 1 ? [] : [5, 4] });
      hlines.push({ price: lv.hold, color: 'down', label: '支撑 ' + num(lv.hold), width: hpSel === 2 ? 2 : 1, dash: hpSel === 2 ? [] : [5, 4] });
    }
    if (S.period === 'day' && S.golden) {
      var gi = goldenInfo(realBars);
      gi.levels.forEach(function (p, i) {
        hlines.push({ price: p, color: 'accent', label: GOLDEN_RATIOS[i] + ' ' + num(p), width: goldenSel === i ? 2 : 1, dash: goldenSel === i ? [] : [5, 4] });
      });
    }

    if (S.ma) {
      S.maPeriods.forEach(function (period, i) {
        overlays.push({ name: 'MA' + period, series: ma(closes, period), color: LINE_COLORS[i % 4], width: 1.2 });
      });
    }
    if (S.boll) {
      var bb = boll(closes, S.bollParams[0], S.bollParams[1]);
      overlays.push({ name: 'BOLL中', series: bb.mid, color: '#cf8aff', width: 1.2 });
      overlays.push({ name: 'BOLL上', series: bb.up, color: '#7fb5ff', width: 1, dash: [3, 3] });
      overlays.push({ name: 'BOLL下', series: bb.low, color: '#55d6be', width: 1, dash: [3, 3] });
    }

    var d = S.data;
    var panes = [{ type: 'price', title: PERIOD_LABEL[S.period] + ' · 不复权', ratio: S.mainHeight, overlays: overlays, markers: markers, hlines: hlines }];
    S.subs.forEach(function (s, i) {
      var pane = subPane(bars, closes, s);
      pane.title = (i + 1) + ' · ' + SUBS[s.id].name + '(' + s.params.join(',') + ')';
      pane.ratio = S.subHeight;
      (pane.lines || []).forEach(function (l, j) { l.color = LINE_COLORS[j % 4]; });
      panes.push(pane);
    });
    var priorView = !resetView && chartHandle ? chartHandle.view() : null;
    chartHandle = KChart.render(host, {
      bars: bars,
      height: S.mainHeight + S.subHeight * S.subs.length + 34 + 8 * S.subs.length,
      visible: S.limit || n,
      view: priorView && priorView.n === n ? priorView : null,
      candleStyle: S.candleStyle,
      panes: panes,
      onHover: function (i) { showQuote(i); },
      onRangeSelect: function (s, e) {
        var b = S.data.bars;
        if (e >= b.length) { status('预演K线为假想数据，不参与区间统计'); return; }
        var from = (b[s].startDate || b[s].date).slice(0, 10), to = b[e].date.slice(0, 10);
        document.getElementById('cfrom').value = from;
        document.getElementById('cto').value = to;
        if (S.period === 'day') rangeStat(from, to);
        else showRangeCard(from, to, renderRangeStat(localRangeStats(b.slice(s, e + 1))));
      },
      onViewChange: function (v) {
        if (!active) return;
        document.getElementById('cview').textContent = bars[v.start].date + ' — ' + bars[v.end].date + ' · 可见 ' + (v.end - v.start + 1) + ' / ' + n + ' 根';
        var slider = document.getElementById('cscroll');
        slider.max = n - (v.end - v.start + 1); slider.value = v.start;
        document.getElementById('ctable').innerHTML = renderTable(v);
        renderVp();
      },
      tip: function (i) {
        var b = bars[i];
        var pct = b.pct;
        var rows = ['<b>' + esc(b.startDate !== b.date ? b.startDate + ' — ' + b.date : b.date) + '</b>'];
        if (b.sim) rows.push('预演K线（假想情景，非真实数据）');
        if (b.partial) rows.push('此周期基础分钟K线不足，未填补缺失数据');
        rows.push('开 ' + num(b.o) + ' 高 ' + num(b.h) + ' 低 ' + num(b.l) + ' 收 ' + num(b.c) + ' 涨跌 ' + num(pct) + '%');
        rows.push('量 ' + num(b.v, 0) + ' 手　额 ' + num((b.a || 0) / 1e8) + ' 亿');
        if (overlays.length) rows.push(overlays.map(function (l) { return esc(l.name) + ' ' + num(l.series[i], 3); }).join('　'));
        if (td9arr && td9arr[i]) rows.push('九转 ' + (td9arr[i].dir > 0 ? '上涨计数 ' : '下跌计数 ') + td9arr[i].count + (td9arr[i].count === 9 ? '（转向信号，推断口径）' : ''));
        panes.slice(1).forEach(function (p) {
          var values = (p.lines || []).map(function (l) { return esc(l.name) + ' ' + num(l.series[i], 3); });
          if (p.bar) values.unshift('MACD ' + num(p.bar[i], 3));
          rows.push(esc(p.title) + '　' + values.join('　'));
        });
        return rows.join('<br>');
      },
    });
    renderVp();
    syncProfileCode();
  }

  function renderLegend() {
    var el = document.getElementById('clegend');
    var h = '<span class="dim">' + PERIOD_LABEL[S.period] + '</span>';
    if (S.ma) h += '<span>MA(' + S.maPeriods.join('/') + ')</span>';
    if (S.boll) h += '<span>BOLL(' + S.bollParams.join(',') + ')</span>';
    if (S.td9) h += '<span><i class="kdot kdot-up"></i>九转·上涨计数</span><span><i class="kdot kdot-down"></i>九转·下跌计数</span>';
    if (S.hp) h += '<span><i class="kdot kdot-up"></i>压力</span><span><i class="kdot kdot-down"></i>支撑</span>';
    if (S.golden) h += '<span><i class="kdot kdot-zig"></i>黄金分割</span>';
    if (sim && sim.bars) h += '<span style="color:var(--accent)">预演中 · ' + sim.bars.length + ' 根假想K线（金色空心，非真实数据）</span>';
    h += '<span class="dim">滚轮/↑↓缩放 · 拖动平移 · 双击全历史 · 右键拖选=区间统计 · F8周期 · Tab均线 · 31-39/310周期 · 70撑压 71黄金分割 · F2价量分布 F3四度空间 · 敲指标名换副图 · Insert/Delete自选</span>';
    el.innerHTML = h;
  }

  function showQuote(i) {
    var el = document.getElementById('cquote');
    if (!el || !S.data) return;
    var b = S.data.bars[i] || (sim && sim.bars ? sim.bars[i - S.data.bars.length] : null);
    if (!b) return;
    var pct = b.pct;
    var cls = pct > 0 ? 'up' : pct < 0 ? 'down' : '';
    el.innerHTML = '<strong>' + esc(S.data.code + ' ' + S.data.name) + '</strong>' + (b.sim ? '<span style="color:var(--accent)">预演</span>' : '') + '<b class="quote-price ' + cls + '">' + num(b.c) + '</b>' +
      '<b class="' + cls + '">' + (pct > 0 ? '+' : '') + num(pct) + '%</b><span>' + esc(b.date) + '</span>' +
      '<span>开 ' + num(b.o) + '　高 ' + num(b.h) + '　低 ' + num(b.l) + '　前收 ' + num(b.prev) + '</span>' +
      '<span>量 ' + num(b.v / (S.data.volumeUnit === '股' ? 100 : 1) / 1e4) + ' 万手　额 ' + num(b.a / 1e8) + ' 亿</span>' +
      '<span class="dim">' + (S.period === 'day' ? '涨跌相对前收' : '涨跌相对上根K线收盘') + '</span>';
  }
  function renderTable(view) {
    var d = S.data;
    if (!d || !d.bars.length) return '<div class="empty">暂无</div>';
    var all = d.bars.concat(sim && sim.bars ? sim.bars : []);
    var end = view ? view.end + 1 : all.length;
    var bars = all.slice(Math.max(view ? view.start : 0, end - 20), end).reverse();
    var h = '<table><thead><tr><th>日期</th><th>开</th><th>高</th><th>低</th><th>收</th><th>涨跌%</th><th>量(手)</th><th>额(亿)</th></tr></thead><tbody>';
    bars.forEach(function (b) {
      var pct = b.pct;
      var cls = pct > 0 ? 'up' : (pct < 0 ? 'down' : '');
      var vol = d.volumeUnit === '股' ? (b.v || 0) / 100 : (b.v || 0);
      h += '<tr><td>' + esc(b.date) + (b.sim ? ' <span style="color:var(--accent)">预演</span>' : '') + '</td>' +
        '<td>' + num(b.o) + '</td><td>' + num(b.h) + '</td><td>' + num(b.l) + '</td>' +
        '<td>' + num(b.c) + '</td>' +
        '<td class="' + cls + '">' + num(pct) + '</td>' +
        '<td class="dim">' + num(vol, 0) + '</td>' +
        '<td class="dim">' + num((b.a || 0) / 1e8) + '</td></tr>';
    });
    return h + '</tbody></table>';
  }

  function status(message) { var el = document.getElementById('cstatus'); if (el) el.textContent = message || ''; }

  // ---------- 区间统计（右键拖选 / 手动起止日期） ----------
  var rangeReq = 0;

  function showRangeCard(from, to, html) {
    var card = document.getElementById('crangecard');
    if (!card) return;
    card.style.display = '';
    document.getElementById('crangemeta').textContent = S.code + ' ' + (S.data && S.data.name || '') + ' · ' + from + ' — ' + to;
    document.getElementById('crangebody').innerHTML = html;
  }

  function closeRangeCard() {
    var card = document.getElementById('crangecard');
    if (card) card.style.display = 'none';
    rangeReq++;
  }

  // 形态选股 A12：把当前起止日期（右键框选会自动填入）内的日线收盘价作为模板，
  // 存 sessionStorage.patternTemplate 后跳转 #/pattern 做全市场相似度匹配。
  function patternFromRange() {
    if (!S.data) return;
    if (S.period !== 'day') { status('形态选股仅支持日线周期，请切换到日线'); return; }
    var from = document.getElementById('cfrom').value, to = document.getElementById('cto').value;
    if (!from || !to || from > to) { status('请先在图上右键框选一段K线，或填写起止日期'); return; }
    var sel = S.data.bars.filter(function (b) {
      var d = (b.startDate || b.date).slice(0, 10);
      return d >= from && d <= to && !b.sim;
    });
    if (sel.length < 3) { status('形态模板至少需要 3 根真实K线'); return; }
    if (sel.length > 250) { status('形态模板最多 250 根K线'); return; }
    var closes = sel.map(function (b) { return Math.round(b.c * 1000) / 1000; });
    sessionStorage.setItem('patternTemplate', JSON.stringify({
      code: S.code, name: S.data.name || '', closes: closes,
      from: (sel[0].startDate || sel[0].date).slice(0, 10),
      to: sel[sel.length - 1].date.slice(0, 10)
    }));
    location.hash = '#/pattern';
  }

  function rangeStat(from, to) {
    if (!S.data) return;
    if (S.period !== 'day') {
      var bars = S.data.bars;
      var s = bars.findIndex(function (b) { return (b.startDate || b.date).slice(0, 10) >= from; }), e = -1;
      for (var i = 0; i < bars.length; i++) if (bars[i].date.slice(0, 10) <= to) e = i;
      if (s < 0 || e < s) { showRangeCard(from, to, '<div class="empty">该区间没有K线</div>'); return; }
      showRangeCard(from, to, renderRangeStat(localRangeStats(bars.slice(s, e + 1))));
      return;
    }
    showRangeCard(from, to, '<div class="empty">统计中…</div>');
    var token = ++rangeReq;
    fetch('/api/rangestat?code=' + S.code + '&from=' + from + '&to=' + to).then(function (r) { return r.json(); }).then(function (d) {
      if (!active || token !== rangeReq) return;
      if (!d.ok) { showRangeCard(from, to, '<div class="empty">' + esc(d.error || '统计失败') + '</div>'); return; }
      showRangeCard(from, to, renderRangeStat(d));
      if (rankState.from !== from || rankState.to !== to) { rankState.readyFrom = null; rankState.readyTo = null; }
      rankState.from = from; rankState.to = to;
      loadRangeMargin(from, to, token);
    }).catch(function (e) {
      if (active && token === rangeReq) showRangeCard(from, to, '<div class="empty">' + esc(e.message) + '</div>');
    });
  }

  // 分钟等非日线周期：对所选K线本地统计（换手/大盘/行业对比只有日线口径，不提供）
  function localRangeStats(rows) {
    var first = rows[0], last = rows[rows.length - 1];
    var high = -Infinity, low = Infinity, hands = 0, amt = 0, up = 0, down = 0, flat = 0;
    var toHands = S.data.volumeUnit === '股' ? 0.01 : 1;
    rows.forEach(function (b) {
      if (b.h > high) high = b.h;
      if (b.l < low) low = b.l;
      hands += (b.v || 0) * toHands;
      amt += b.a || 0;
      if (b.c > b.o) up++; else if (b.c < b.o) down++; else flat++;
    });
    var change = last.c - first.c;
    return {
      days: rows.length, startPrice: first.c, endPrice: last.c, high: high, low: low,
      avgPrice: hands > 0 ? amt / (hands * 100) : null,
      change: change, pct: first.c > 0 ? change / first.c * 100 : null,
      amplitude: first.c > 0 ? (high - low) / first.c * 100 : null,
      hands: hands, amount: amt, turnover: null,
      upDays: up, downDays: down, flatDays: flat, index: null, industry: null,
      note: '口径：对所选 ' + PERIOD_LABEL[S.period] + ' K线统计，涨跌幅=(末收-首收)/首收；换手与大盘/行业对比仅日线周期提供。本地历史数据，不复权。',
    };
  }

  function renderRangeStat(d) {
    var pctCls = d.pct > 0 ? 'up' : (d.pct < 0 ? 'down' : '');
    function pair(label, val, c) { return '<div>' + label + '<b class="' + (c || '') + '">' + val + '</b></div>'; }
    var h = '<div class="kv" style="row-gap:6px">';
    h += pair('起始价', num(d.startPrice));
    h += pair('终止价', num(d.endPrice));
    h += pair('涨跌值', (d.change > 0 ? '+' : '') + num(d.change), pctCls);
    h += pair('涨跌幅', (d.pct > 0 ? '+' : '') + num(d.pct) + '%', pctCls);
    h += pair('振幅', num(d.amplitude) + '%');
    h += pair('最高', num(d.high));
    h += pair('最低', num(d.low));
    h += pair('均价', num(d.avgPrice));
    h += pair('周期数', d.days);
    h += pair('阳线', d.upDays, 'up');
    h += pair('阴线', d.downDays, 'down');
    h += pair('平线', d.flatDays);
    h += pair('总手', num(d.hands, 0));
    h += pair('金额', num(d.amount / 1e8) + ' 亿');
    h += pair('换手', d.turnover == null ? '—' : num(d.turnover) + '%');
    h += '</div>';
    if (d.index || d.industry) {
      h += '<table style="margin-top:8px"><thead><tr><th>对比</th><th>区间</th><th>涨跌幅%</th><th>个股超额%</th></tr></thead><tbody>';
      [d.index ? ['大盘 · ' + d.index.name, d.index] : null, d.industry ? ['行业 · ' + d.industry.name, d.industry] : null].forEach(function (it) {
        if (!it) return;
        var x = it[1], excess = d.pct != null && x.pct != null ? d.pct - x.pct : null;
        var xc = x.pct > 0 ? 'up' : (x.pct < 0 ? 'down' : '');
        var ec = excess > 0 ? 'up' : (excess < 0 ? 'down' : '');
        h += '<tr><td>' + esc(it[0]) + '</td><td class="dim">' + esc(x.from) + ' — ' + esc(x.to) + '</td>' +
          '<td class="' + xc + '">' + (x.pct > 0 ? '+' : '') + num(x.pct) + '</td>' +
          '<td class="' + ec + '">' + (excess > 0 ? '+' : '') + num(excess) + '</td></tr>';
      });
      h += '</tbody></table>';
    }
    // B3 资金扩展 + 全市场区间排名（仅日线；非日线 localRangeStats 无 northbound 字段）
    if (d.northbound !== undefined) {
      var nb = d.northbound, nbVal = '—', nbCls = 'dim', nbText;
      if (!nb) { nbText = '陆股通持股数据缺失'; }
      else if (!nb.overlap) { nbText = nb.reason; }
      else {
        nbText = nb.quarter + ' 全季持股差分×季度VWAP（推断，非区间精确值）';
        if (nb.netbuy_yi != null) {
          nbVal = (nb.netbuy_yi > 0 ? '+' : '') + num(nb.netbuy_yi) + ' 亿';
          nbCls = nb.netbuy_yi > 0 ? 'up' : (nb.netbuy_yi < 0 ? 'down' : '');
        }
      }
      h += '<table style="margin-top:8px"><thead><tr><th>资金 · 区间</th><th>净买入</th><th>口径</th></tr></thead><tbody>';
      h += '<tr><td>陆股通</td><td class="' + nbCls + '"' + (nb && nb.note ? ' title="' + esc(nb.note) + '"' : '') + '>' + nbVal + '</td><td class="dim" style="font-size:11px">' + esc(nbText) + '</td></tr>';
      h += '<tr><td>融资</td><td id="crangemargin" class="dim">加载中…</td><td class="dim" style="font-size:11px">融资净买入额=Σ区间内每日官方净买额（买入-偿还），东财日频 · <span id="crangemargindays"></span></td></tr>';
      h += '</tbody></table>';
      h += '<div class="kbar" style="margin-top:8px"><span class="dim">全市场区间排名</span>' +
        '<button class="btn" data-rank="amount" title="区间成交额合计排名">资金(成交额)</button>' +
        '<button class="btn" data-rank="turnover" title="区间逐日换手合计排名">换手率</button>' +
        '<button class="btn" data-rank="pct" title="区间涨跌幅排名">涨跌幅</button>' +
        '<span class="dim" style="font-size:11px">仅日线 · 与本股同口径</span></div>';
      h += '<div id="crangerank"></div>';
    }
    h += '<div class="dim" style="margin-top:6px;font-size:11px">' + esc(d.note || '') + '</div>';
    return h;
  }

  // ---------- B3 资金扩展：融资净买入（异步填充） ----------
  function loadRangeMargin(from, to, token) {
    fetch('/py/margin/interval?code=' + S.code + '&from=' + from + '&to=' + to).then(function (r) { return r.json(); }).then(function (d) {
      if (!active || token !== rangeReq) return;
      var el = document.getElementById('crangemargin');
      if (!el) return;
      if (!d.ok) { el.textContent = '—'; el.className = 'dim'; el.title = d.error || '抓取失败'; return; }
      if (!d.eligible) { el.textContent = '非两融标的'; el.className = 'dim'; el.title = d.note || ''; return; }
      var v = d.netbuy_yi;
      el.textContent = (v > 0 ? '+' : '') + num(v) + ' 亿';
      el.className = v > 0 ? 'up' : (v < 0 ? 'down' : '');
      el.title = (d.note || '') + (d.warning ? ' ⚠ ' + d.warning : '') + ' 数据范围 ' + d.data_first + ' ~ ' + d.data_last;
      var days = document.getElementById('crangemargindays');
      if (days) days.textContent = '区间 ' + d.days + ' 个交易日';
    }).catch(function (e) {
      if (!active || token !== rangeReq) return;
      var el = document.getElementById('crangemargin');
      if (el) { el.textContent = '—'; el.className = 'dim'; el.title = e.message; }
    });
  }

  // ---------- B3 全市场区间排名（仅日线、个股） ----------
  var rankState = { from: null, to: null, metric: null, readyFrom: null, readyTo: null, timer: null };

  function rankClick(metric) {
    if (!rankState.from || !rankState.to) { status('请先执行区间统计'); return; }
    rankState.metric = metric;
    Array.prototype.forEach.call(document.querySelectorAll('[data-rank]'), function (b) {
      b.classList.toggle('on', b.dataset.rank === metric);
    });
    var box = document.getElementById('crangerank');
    if (!box) return;
    if (rankState.readyFrom === rankState.from && rankState.readyTo === rankState.to) { fetchRank(metric); return; }
    box.innerHTML = '<div class="prog"><div class="pbar" id="crankpbar" style="width:0%"></div></div><div class="dim" id="crankmsg">启动全市场区间扫描…</div>';
    startRankScan();
  }

  function startRankScan() {
    fetch('/py/interval/start', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ from: rankState.from, to: rankState.to })
    }).then(function (r) { return r.json().then(function (d) { return { status: r.status, d: d }; }); }).then(function (x) {
      if (!active) return;
      if (x.status === 409 || x.d.ok) { pollRank(); return; }
      var box = document.getElementById('crangerank');
      if (box) box.innerHTML = '<div class="empty">' + esc(x.d.error || '启动失败') + '</div>';
    }).catch(function (e) {
      var box = document.getElementById('crangerank');
      if (box) box.innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
    });
  }

  function pollRank() {
    if (rankState.timer) clearTimeout(rankState.timer);
    if (!document.getElementById('crangerank')) return;
    fetch('/py/interval/progress').then(function (r) { return r.json(); }).then(function (p) {
      if (!active || !document.getElementById('crangerank')) return;
      var box = document.getElementById('crangerank');
      if (p.error) { box.innerHTML = '<div class="empty">' + esc(p.error) + '</div>'; return; }
      if (p.running) {
        var bar = document.getElementById('crankpbar'), msg = document.getElementById('crankmsg');
        if (bar) bar.style.width = p.percent + '%';
        if (msg) msg.textContent = '扫描全市场 ' + p.done + ' / ' + p.total + '（' + p.percent + '%）· ' + p.elapsed_seconds + 's';
        rankState.timer = setTimeout(pollRank, 1000);
        return;
      }
      if (!p.total) { box.innerHTML = '<div class="empty">暂无扫描结果，请重新点击排名按钮</div>'; return; }
      rankState.readyFrom = rankState.from; rankState.readyTo = rankState.to;
      fetchRank(rankState.metric || 'amount');
    }).catch(function (e) {
      var box = document.getElementById('crangerank');
      if (box) box.innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
    });
  }

  function fetchRank(metric) {
    var box = document.getElementById('crangerank');
    if (!box) return;
    box.innerHTML = '<div class="empty">排名加载中…</div>';
    fetch('/py/interval/rank?metric=' + metric + '&top=50&code=' + S.code).then(function (r) { return r.json(); }).then(function (d) {
      if (!active) return;
      if (!d.ok) { box.innerHTML = '<div class="empty">' + esc(d.error || '排名失败') + '</div>'; return; }
      renderRank(d);
    }).catch(function (e) {
      if (box) box.innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
    });
  }

  function renderRank(d) {
    var box = document.getElementById('crangerank');
    if (!box) return;
    var h = '';
    if (d.self) {
      var r = d.self.ranks, t = d.self.totals;
      function chip(label, m) { return label + ' ' + (r[m] == null ? '—' : '#' + r[m] + ' / ' + t[m]); }
      h += '<div class="kbar" style="margin:6px 0"><span class="dim">本股区间排名</span><b>' + chip('资金', 'amount') + '</b><b>' + chip('换手', 'turnover') + '</b><b>' + chip('涨跌幅', 'pct') + '</b></div>';
    }
    h += '<table><thead><tr><th>排名</th><th>代码</th><th>名称</th><th>成交额(亿)</th><th>换手率%</th><th>涨跌幅%</th><th>天数</th></tr></thead><tbody>';
    d.results.forEach(function (r) {
      var isSelf = d.self && r.code === d.self.code;
      var pc = r.pct > 0 ? 'up' : (r.pct < 0 ? 'down' : '');
      h += '<tr data-rankcode="' + r.code + '" data-rankname="' + esc(r.name) + '" style="cursor:pointer' + (isSelf ? ';background:var(--maroon-bg)' : '') + '">' +
        '<td>' + r.rank + '</td><td>' + r.code + '</td><td>' + esc(r.name) + (isSelf ? ' ←' : '') + '</td>' +
        '<td>' + num(r.amount / 1e8) + '</td><td>' + (r.turnover == null ? '—' : num(r.turnover)) + '</td>' +
        '<td class="' + pc + '">' + (r.pct > 0 ? '+' : '') + num(r.pct) + '</td><td class="dim">' + r.days + '</td></tr>';
    });
    h += '</tbody></table>';
    h += '<div class="dim" style="margin-top:6px;font-size:11px">口径：涨跌幅=(区间末收-首收)/首收；资金=区间成交额合计；换手=Σ日成交量/当日流通股本。扫描 ' + d.total_stocks + ' 只，区间有数据 ' + d.rankable + ' 只 · ' + esc(d.scan_time) + ' · 本地历史数据，不复权。点击行跳转K线，PageUp/Down 在本排名内导航。</div>';
    box.innerHTML = h;
  }

  function rankNavigate(code, name) {
    var rows = Array.prototype.slice.call(document.querySelectorAll('#crangerank [data-rankcode]'));
    var codes = rows.map(function (x) { return { code: x.dataset.rankcode, name: x.dataset.rankname || '' }; });
    var idx = codes.findIndex(function (x) { return x.code === code; });
    var ctx = { source: 'interval', label: '区间排名', codes: codes, index: idx >= 0 ? idx : 0 };
    sessionStorage.setItem('chartNavCtx', JSON.stringify(ctx));
    sessionStorage.setItem('chartCode', code);
    navCtx = ctx;
    closeRangeCard();
    document.getElementById('ccode').value = code;
    load();
    renderNavCtx();
  }
  // ---------- 撑压解读 / 黄金分割 / 神奇九转 ----------
  // 撑压使用波段枢轴，分割使用标准黄金比例，九转使用 TD Sequential Setup。
  var HP_TEMPLATES = [
    '该股目前压力位在（$press$元）附近，近期股价整体在压力位上方运行，意味着该股突破压制，当前正处于较为强势的格局，短期建议可持乐观态度。',
    '该股的支撑在（$hold$元）附近，但近期股价跌破支撑位，意味着短期进入弱势格局，支撑位（$hold$元）附近将逐步转变为压力，如不能有效站回此价位，后期应当持谨慎态度对待。',
    '该股距压力位（$press$元）有$pressSpace$%的上涨空间，距支撑位（$hold$元）有$holdSpace$%的下跌空间。上涨空间小于下跌空间，持股的投资者建议注意及时止盈，锁定收益；持币的投资者在此位置不建议建仓，避免在高位套牢的风险。',
    '该股距压力位（$press$元）有$pressSpace$%的上涨空间，距支撑位（$hold$元）有$holdSpace$%的下跌空间。上涨空间大于下跌空间，持股的投资者建议在没有触及止损位的前提下，耐心持股；持币的投资者在盘中可以逢低积极参与，在止损位上方耐心持有。',
    '该股目前压力位和支撑位都在（$press$元）附近，近期股价处在相对拐点位置，时刻关注股价变化，如果突破当前压力位，说明该股突破压制，短期建议可持乐观态度，如果跌破当前支撑，则建议谨慎对待。',
    '该股距压力位（$press$元）有$pressSpace$%的上涨空间，支撑位在（$hold$元）有$holdSpace$%的下跌空间。当前上涨空间等于下跌空间，建议投资者耐心观望拐点变化，如果上涨空间大于下跌空间时，建议可逢低参与或继续持股，如果上涨空间小于下跌空间时，则不建议建仓或锁定收益操作。'
  ];
  var GOLDEN_TEMPLATES = [
    '该股目前压力位在（$press$元）附近，上行空间还有$pressSpace$%。该压力位附近如不能有效突破，可以考虑减仓卖出，锁定收益。而该股支撑位则在（$hold$元）附近，距离支撑位有$holdSpace$%的空间。如回落在支撑位附近可以逢低关注。',
    '该股刚创出阶段历史新高，中期来看打开上升空间，暂无明显的压力位。上涨节奏寻找支撑，遇到有效支撑可以逢低关注。根据黄金比例分割线，目前支撑位在（$hold$元）附近，距离支撑位还有$holdSpace$%的空间。',
    '该股刚创出阶段历史新低，中期来看存在一定风险。该股的支撑位在（$hold$元）附近，但下跌节奏当中往往支撑位会显得格外脆弱，而压力位会更加突出，目前该股压力位在（$press$元）附近，距离压力位有+$pressSpace$%的空间，如反弹至压力位附近不能有效突破，建议保持谨慎态度。'
  ];
  var GOLDEN_RATIOS = [0, 0.191, 0.236, 0.382, 0.5, 0.618, 0.809, 1];
  var hpSel = 0, goldenSel = -1;

  function signed(v) { var x = Number(v.toFixed(2)); return (x > 0 ? '+' : '') + x; }
  function round2(v) { return Math.round(v * 100) / 100; }

  // 波段枢轴撑压：近120根内7K分型（严格高于/低于左右各3根），上方最近枢轴高点=压力、
  // 下方最近枢轴低点=支撑；无枢轴时回退250日高/低。
  function swingLevels(bars) {
    var n = bars.length, now = round2(bars[n - 1].c);
    var highs = [], lows = [];
    for (var i = Math.max(3, n - 120); i < n - 3; i++) {
      var isH = true, isL = true;
      for (var j = i - 3; j <= i + 3; j++) {
        if (j === i) continue;
        if (bars[j].h >= bars[i].h) isH = false;
        if (bars[j].l <= bars[i].l) isL = false;
      }
      if (isH) highs.push(bars[i].h);
      if (isL) lows.push(bars[i].l);
    }
    var win = bars.slice(Math.max(0, n - 250));
    var hh = -Infinity, ll = Infinity;
    win.forEach(function (b) { if (b.h > hh) hh = b.h; if (b.l < ll) ll = b.l; });
    var press = hh, hold = ll;
    highs.forEach(function (p) { if (p > now && p < press) press = p; });
    lows.forEach(function (p) { if (p < now && p > hold) hold = p; });
    return { press: round2(press), hold: round2(hold), now: now };
  }

  function fillTemplate(t, press, hold, now) {
    return t.replace(/\$press\$/g, press.toFixed(2))
      .replace(/\$pressSpace\$/g, signed((press - now) / now * 100))
      .replace(/\$hold\$/g, hold.toFixed(2))
      .replace(/\$holdSpace\$/g, signed((hold - now) / now * 100));
  }

  function hpText(press, hold, now) {
    var t;
    if (press < now) t = HP_TEMPLATES[0];
    else if (hold > now) t = HP_TEMPLATES[1];
    else if (press - now < now - hold) t = HP_TEMPLATES[2];
    else if (press - now > now - hold) t = HP_TEMPLATES[3];
    else if (press === hold) t = HP_TEMPLATES[4];
    else t = HP_TEMPLATES[5];
    return fillTemplate(t, press, hold, now);
  }

  // 黄金分割：250日窗口不含最新交易日（使「阶段新高/新低」分支可达）；
  // 最新已完成交易日充当比较基准；档位降序，压力=上方最近档、支撑=下方最近档，
  // 现价超出档位区间时钳制到端点档。
  function goldenInfo(bars) {
    var n = bars.length, last = bars[n - 1];
    var win = bars.slice(Math.max(0, n - 251), n - 1);
    var high = -Infinity, low = Infinity;
    win.forEach(function (b) { if (b.h > high) high = b.h; if (b.l < low) low = b.l; });
    var levels = GOLDEN_RATIOS.map(function (r) { return round2(high - (high - low) * r); });
    var now = round2(last.c), press = null, hold = null;
    levels.forEach(function (p) {
      if (p > now && (press === null || p < press)) press = p;
      if (p < now && (hold === null || p > hold)) hold = p;
    });
    if (press === null) press = levels[0];
    if (hold === null) hold = levels[levels.length - 1];
    var branch = last.h > high ? 1 : (last.l < low ? 2 : 0);
    return { levels: levels, press: press, hold: hold, now: now, high: high, low: low, branch: branch, text: fillTemplate(GOLDEN_TEMPLATES[branch], press, hold, now) };
  }

  // 神奇九转（推断为 TD Sequential Setup）：收盘价连续高于/低于4根前收盘价计数1~9，
  // 中断或走平归零，满9后若条件延续则重新从1计数。上涨计数=见顶风险（红），下跌计数=见底可能（绿）。
  function td9(bars) {
    var out = new Array(bars.length).fill(null);
    var up = 0, down = 0;
    for (var i = 4; i < bars.length; i++) {
      var c = bars[i].c, ref = bars[i - 4].c;
      if (c > ref) { up = up >= 9 ? 1 : up + 1; down = 0; }
      else if (c < ref) { down = down >= 9 ? 1 : down + 1; up = 0; }
      else { up = 0; down = 0; }
      if (up) out[i] = { dir: 1, count: up };
      else if (down) out[i] = { dir: -1, count: down };
    }
    return out;
  }

  function showLevelCard() {
    var card = document.getElementById('clevelcard');
    if (!card || !S.data) return;
    if (!S.hp && !S.golden) { card.style.display = 'none'; return; }
    var bars = S.data.bars, h = '';
    if (S.hp) {
      var lv = swingLevels(bars);
      h += '<div class="kbar" style="margin-bottom:6px"><span class="dim">撑压</span>' +
        '<button class="btn' + (hpSel === 1 ? ' on' : '') + '" data-hp-sel="1">压力位 ' + num(lv.press) + '</button>' +
        '<button class="btn' + (hpSel === 2 ? ' on' : '') + '" data-hp-sel="2">支撑位 ' + num(lv.hold) + '</button>' +
        '<span class="dim">现价 ' + num(lv.now) + ' · 上涨空间 ' + signed((lv.press - lv.now) / lv.now * 100) + '% · 下跌空间 ' + signed((lv.hold - lv.now) / lv.now * 100) + '%</span></div>' +
        '<div style="line-height:1.8">' + esc(hpText(lv.press, lv.hold, lv.now)) + '</div>' +
        '<div class="dim" style="margin-top:4px;font-size:11px">口径：以近120根7K分型枢轴近似（上方最近枢轴高点=压力，下方最近枢轴低点=支撑，缺省回退250日高/低）。仅日线周期。</div>';
    }
    if (S.golden) {
      var g = goldenInfo(bars);
      h += '<div class="kbar" style="margin:8px 0 6px"><span class="dim">黄金分割</span>' +
        g.levels.map(function (p, i) {
          return '<button class="btn' + (goldenSel === i ? ' on' : '') + '" data-gold-sel="' + i + '">' + GOLDEN_RATIOS[i] + ' · ' + num(p) + '</button>';
        }).join('') + '<button class="btn" id="cgoldreset">恢复默认</button></div>' +
        '<div class="dim" style="margin-bottom:4px">现价 ' + num(g.now) + ' · 压力 ' + num(g.press) + '（' + signed((g.press - g.now) / g.now * 100) + '%）· 支撑 ' + num(g.hold) + '（' + signed((g.hold - g.now) / g.now * 100) + '%）· 250日高 ' + num(g.high) + ' / 低 ' + num(g.low) + '</div>' +
        '<div style="line-height:1.8">' + esc(g.text) + '</div>' +
        '<div class="dim" style="margin-top:4px;font-size:11px">口径：250日高低点取最新交易日之前的250根日K（不含当日）；档位为标准黄金比例 0/0.191/0.236/0.382/0.5/0.618/0.809/1。仅日线周期。</div>';
    }
    card.style.display = '';
    document.getElementById('clevelmeta').textContent = S.code + ' ' + (S.data.name || '') + ' · 日线';
    document.getElementById('clevelbody').innerHTML = h;
  }

  // ---------- 价量分布（F2） ----------
  // 日线近似口径（推断）：每根K线按成交均价（额/量，无额用典型价）归集到价位档；预演K线不计入。
  var vpWindow = 'view';

  function renderVp() {
    var card = document.getElementById('cvpcard');
    if (!card || card.style.display === 'none' || !S.data) return;
    var d = S.data;
    var toHands = d.volumeUnit === '股' ? 0.01 : 1;
    var all = d.bars.map(function (b) { return { h: b.h, l: b.l, c: b.c, v: (b.v || 0) * toHands, a: b.a || 0 }; });
    var rows, label;
    if (vpWindow === 'view') {
      var v = chartHandle ? chartHandle.view() : { start: Math.max(0, all.length - (S.limit || 250)), end: all.length - 1 };
      rows = all.slice(v.start, Math.min(v.end + 1, all.length)); label = '可见区间 ' + rows.length + ' 根';
    } else {
      rows = all.slice(Math.max(0, all.length - Number(vpWindow))); label = '近 ' + rows.length + ' 根';
    }
    if (!rows.length) { document.getElementById('cvpbody').innerHTML = '<div class="empty">无数据</div>'; return; }
    var lo = Infinity, hi = -Infinity, total = 0;
    rows.forEach(function (b) { if (b.l < lo) lo = b.l; if (b.h > hi) hi = b.h; total += b.v; });
    var BINS = 30, bw = (hi - lo) / BINS || 1;
    var bins = new Array(BINS).fill(0);
    rows.forEach(function (b) {
      var price = b.a > 0 && b.v > 0 ? b.a / (b.v * 100) : (b.h + b.l + b.c) / 3;
      var idx = Math.min(BINS - 1, Math.max(0, Math.floor((price - lo) / bw)));
      bins[idx] += b.v;
    });
    var peak = Math.max.apply(null, bins);
    var nowIdx = Math.min(BINS - 1, Math.max(0, Math.floor((rows[rows.length - 1].c - lo) / bw)));
    var h = '<table><thead><tr><th>价位</th><th>量(万手)</th><th>占比%</th><th style="width:42%">分布</th></tr></thead><tbody>';
    for (var i = BINS - 1; i >= 0; i--) {
      var pct = total > 0 ? bins[i] / total * 100 : 0;
      var w = peak > 0 ? bins[i] / peak * 100 : 0;
      var isPeak = bins[i] === peak && peak > 0, isNow = i === nowIdx;
      h += '<tr' + (isPeak ? ' style="color:var(--accent)"' : '') + '><td>' + num(lo + i * bw) + '~' + num(lo + (i + 1) * bw) + (isNow ? ' ←现价' : '') + '</td>' +
        '<td>' + num(bins[i] / 1e4, 1) + '</td><td>' + num(pct, 1) + '</td>' +
        '<td><div style="background:' + (isPeak || isNow ? 'var(--accent)' : 'var(--brand)') + ';height:8px;width:' + w.toFixed(1) + '%"></div></td></tr>';
    }
    h += '</tbody></table>';
    h += '<div class="dim" style="margin-top:6px;font-size:11px">口径：每根K线按成交均价（额/量，无额用典型价）归集到30个价位档，为近似口径（推断，精确版需逐笔数据）；金色=现价所在档与最大成交档；预演K线不计入。</div>';
    document.getElementById('cvpmeta').textContent = S.code + ' ' + (d.name || '') + ' · ' + label;
    document.getElementById('cvpbody').innerHTML = h;
  }

  function toggleVp() {
    var card = document.getElementById('cvpcard');
    if (!card || !S.data) return;
    var show = card.style.display === 'none';
    card.style.display = show ? '' : 'none';
    document.getElementById('cvp').classList.toggle('on', show);
    if (show) renderVp();
  }

  // ---------- 四度空间（F3，分钟近似口径） ----------
  var prof = { code: null, dates: [], date: null, data: null };

  function syncProfileCode() {
    var card = document.getElementById('cprofilecard');
    if (!card || card.style.display === 'none' || !S.data) return;
    if (prof.code === S.code) return;
    prof.code = S.code;
    prof.data = null;
    document.getElementById('cprofilebody').innerHTML = '<div class="empty">加载交易日…</div>';
    fetch('/py/profile/dates?code=' + encodeURIComponent(S.code)).then(function (r) { return r.json(); }).then(function (d) {
      if (prof.code !== S.code) return;
      if (!d.ok) { document.getElementById('cprofilebody').innerHTML = '<div class="empty">' + esc(d.error || '无分钟数据') + '</div>'; return; }
      prof.dates = d.dates || [];
      var sel = document.getElementById('cprofiledate');
      sel.innerHTML = prof.dates.map(function (x) { return '<option value="' + x + '">' + x + '</option>'; }).join('');
      var lastDay = S.data.bars.length ? S.data.bars[S.data.bars.length - 1].date.slice(0, 10) : null;
      prof.date = lastDay && prof.dates.indexOf(lastDay) >= 0 ? lastDay : (d.latest || prof.dates[prof.dates.length - 1] || null);
      sel.value = prof.date;
      loadProfile();
    });
  }

  function loadProfile() {
    if (!prof.code || !prof.date) return;
    var code = prof.code, date = prof.date;
    document.getElementById('cprofilebody').innerHTML = '<div class="empty">计算 TPO…</div>';
    fetch('/py/profile?code=' + encodeURIComponent(code) + '&date=' + encodeURIComponent(date)).then(function (r) { return r.json(); }).then(function (d) {
      if (prof.code !== code || prof.date !== date) return;
      if (!d.ok) {
        document.getElementById('cprofilebody').innerHTML = '<div class="empty">' + esc(d.error || '计算失败') + '</div>';
        return;
      }
      prof.data = d;
      renderProfile();
    });
  }

  function renderProfile() {
    var d = prof.data;
    if (!d) return;
    document.getElementById('cprofilemeta').textContent = d.code + ' ' + (d.name || '') + ' · ' + d.date + ' · ' + d.minutes + ' 分钟 · ' + d.levels.length + ' 价位档';
    document.getElementById('cprofileinfo').textContent = '时段 ' + d.periods.map(function (p) { return p.letter; }).join('') + '（30分钟/段）';
    var h = '<div class="kbar" style="flex-wrap:wrap">';
    [['POC', num(d.poc) + '（' + d.poc_tpo + ' TPO）'], ['价值区上沿 VAH', num(d.vah)], ['价值区下沿 VAL', num(d.val)],
     ['价值区TPO占比', num(d.va_pct, 1) + '%'], ['初始平衡(' + d.ib_period + '段)', num(d.ib_low) + ' ~ ' + num(d.ib_high)],
     ['向上扩展', d.ext_up ? d.ext_up + ' 段' : '无'], ['向下扩展', d.ext_down ? d.ext_down + ' 段' : '无'],
     ['收盘', num(d.close)], ['全日量(万手)', num(d.volume / 1e4, 1)]].forEach(function (kv) {
      h += '<span class="pill" title="' + esc(kv[0]) + '">' + esc(kv[0]) + ' <b>' + kv[1] + '</b></span>';
    });
    h += '</div>';
    var peak = 0;
    d.levels.forEach(function (l) { if (l.tpo > peak) peak = l.tpo; });
    var nowIdx = -1;
    d.levels.forEach(function (l, i) { if (d.close >= l.p_lo && d.close < l.p_hi) nowIdx = i; });
    if (nowIdx < 0 && d.levels.length && d.close >= d.levels[0].p_hi) nowIdx = 0;
    h += '<table><thead><tr><th>价位</th><th>TPO</th><th>时段字母</th><th>量(万手)</th><th style="width:38%">TPO 分布</th></tr></thead><tbody>';
    d.levels.forEach(function (l, i) {
      var w = peak > 0 ? l.tpo / peak * 100 : 0;
      var style = l.is_poc ? ' style="color:var(--accent);font-weight:bold"' : (l.in_va ? ' style="background:var(--panel2)"' : '');
      var barColor = l.is_poc ? 'var(--accent)' : (l.in_va ? 'var(--link)' : 'var(--brand)');
      h += '<tr' + style + '><td>' + num(l.p_lo) + (d.bin > 0.01 ? '~' + num(l.p_hi) : '') + (i === nowIdx ? ' ←现价' : '') + (l.is_poc ? ' POC' : '') + '</td>' +
        '<td>' + l.tpo + '</td><td style="letter-spacing:2px">' + esc(l.letters) + '</td>' +
        '<td>' + num(l.volume / 1e4, 2) + '</td>' +
        '<td><div style="background:' + barColor + ';height:8px;width:' + w.toFixed(1) + '%"></div></td></tr>';
    });
    h += '</tbody></table>';
    h += '<div class="dim" style="margin-top:6px;font-size:11px">' + esc(d.note) +
      (d.aggregated ? ' 价位档已聚合为 ' + num(d.bin) + ' 元/档（原始0.01元档超600）。' : '') +
      ' 金色=POC；浅底=价值区；蓝条=价值区内TPO。数据 data/1min。</div>';
    document.getElementById('cprofilebody').innerHTML = h;
  }

  function toggleProfile() {
    var card = document.getElementById('cprofilecard');
    if (!card || !S.data) return;
    var show = card.style.display === 'none';
    card.style.display = show ? '' : 'none';
    document.getElementById('cprofile').classList.toggle('on', show);
    if (show) syncProfileCode();
  }

  // ---------- 未来预演（A8：预设未来K线，自动重算指标；假想情景，明确标注非真实数据） ----------
  var sim = null; // { rows:[{pct,vol}], bars:[...] } 仅运行时，不持久化、不写入任何数据文件

  function simDefaultVol() {
    var d = S.data; if (!d || !d.bars.length) return 100;
    var toHands = d.volumeUnit === '股' ? 0.01 : 1;
    var tail = d.bars.slice(-5);
    var v = tail.reduce(function (s, b) { return s + (b.v || 0) * toHands; }, 0) / tail.length;
    return Math.max(1, Math.round(v / 1e4));
  }

  function renderSimRows() {
    var el = document.getElementById('csimrows');
    if (!el) return;
    if (!sim) sim = { rows: [{ pct: 0, vol: simDefaultVol() }, { pct: 0, vol: simDefaultVol() }, { pct: 0, vol: simDefaultVol() }], bars: null };
    el.innerHTML = sim.rows.map(function (r, i) {
      return '<div class="kbar" style="margin-bottom:4px"><span class="dim">第' + (i + 1) + '天</span>' +
        '<label>涨跌幅% <input class="kinput ksmall" type="number" step="0.1" min="-20" max="20" data-sim-pct="' + i + '" value="' + r.pct + '"></label>' +
        '<label>量(万手) <input class="kinput ksmall" type="number" step="1" min="1" data-sim-vol="' + i + '" value="' + r.vol + '"></label>' +
        '<button class="btn" data-sim-del="' + i + '" title="删除该天">×</button></div>';
    }).join('');
  }

  function simSync() {
    if (!sim) return;
    sim.rows.forEach(function (r, i) {
      var p = document.querySelector('[data-sim-pct="' + i + '"]'), v = document.querySelector('[data-sim-vol="' + i + '"]');
      if (p) r.pct = p.value;
      if (v) r.vol = v.value;
    });
  }

  function simApply() {
    if (!S.data) return;
    if (S.period !== 'day') { status('未来预演仅支持日线周期，请先按 36 切回日线'); return; }
    simSync();
    var rows = [], ok = true;
    sim.rows.forEach(function (r) {
      var pct = Number(r.pct), vol = Number(r.vol);
      if (!Number.isFinite(pct) || pct < -20 || pct > 20 || !Number.isFinite(vol) || vol <= 0) ok = false;
      rows.push({ pct: pct, vol: vol });
    });
    if (!ok || !rows.length) { status('预演参数：涨跌幅 -20~20%，量需为正数（万手）'); return; }
    sim.rows = rows;
    var d = S.data, last = d.bars[d.bars.length - 1];
    var toHands = d.volumeUnit === '股' ? 0.01 : 1;
    var prevC = last.c;
    var day = new Date(last.date.slice(0, 10) + 'T00:00:00');
    sim.bars = rows.map(function (r) {
      do { day.setDate(day.getDate() + 1); } while (day.getDay() === 0 || day.getDay() === 6);
      var c = prevC * (1 + r.pct / 100), o = prevC;
      var vRaw = r.vol * 1e4 / toHands;
      var b = { date: day.toLocaleDateString('sv-SE'), o: o, h: Math.max(o, c), l: Math.min(o, c), c: c, v: vRaw, a: c * vRaw, prev: prevC, pct: r.pct, sim: true };
      prevC = c;
      return b;
    });
    draw(); renderLegend(); renderVp();
    document.getElementById('csim').classList.add('on');
    status('预演中：' + sim.bars.length + ' 根假想K线（金色空心），指标已重算；非真实数据');
  }

  function simExit() {
    if (!sim || !sim.bars) { status('当前不在预演中'); return; }
    sim.bars = null;
    draw(); renderLegend(); renderVp();
    document.getElementById('csim').classList.remove('on');
    status('已退出预演，恢复真实K线');
  }

  function load(keepView) {
    var input = document.getElementById('ccode').value.trim();
    var match = input.match(/^(\d{6})(?:\s|$)/);
    var matches = symbols.filter(function (s) { return s.name === input; });
    var code = match ? match[1] : matches.length === 1 ? matches[0].code : input;
    var meta = document.getElementById('cmeta');
    var oldView = keepView === true && chartHandle ? chartHandle.view() : null;
    var token = ++requestId;
    if (controller) controller.abort();
    controller = new AbortController();
    clearChart(); S.data = null;
    ['cquote', 'cview', 'clegend', 'cnote', 'ctable'].forEach(function (id) { document.getElementById(id).textContent = ''; });
    if (!/^\d{6}$/.test(code)) { meta.textContent = '请输入6位代码，或从名称搜索结果选择'; status('代码无效，未加载行情'); return; }
    S.code = code; document.getElementById('ccode').value = code;
    sessionStorage.setItem('chartCode', code);
    if (S.period !== 'day' && (S.hp || S.golden)) {
      S.hp = S.golden = false; hpSel = 0; goldenSel = -1;
      refreshButtons();
      var lc = document.getElementById('clevelcard'); if (lc) lc.style.display = 'none';
    }
    sim = null;
    var sc = document.getElementById('csimcard'); if (sc) sc.style.display = 'none';
    var sb = document.getElementById('csim'); if (sb) sb.classList.remove('on');
    meta.textContent = '正在加载本地完整历史…'; status('加载中…');
    var url = '/api/chart?code=' + code + '&period=' + S.period + '&limit=all';
    fetch(url, { signal: controller.signal }).then(function (r) { return r.json(); }).then(function (d) {
      if (!active || token !== requestId) return;
      if (!d.ok || !d.bars || !d.bars.length) throw new Error(d.error || '无可用数据');
      if (!d.quality || !d.sourcePeriod || !d.volumeUnit || !d.lastDate) throw new Error('页面与服务版本不一致，请重启复盘平台服务后刷新；不会使用旧接口猜测行情口径');
      S.data = d;
      meta.textContent = d.code + ' ' + (d.name || '') + ' · ' + PERIOD_LABEL[d.period] + ' · 本地 ' + d.total + ' 根 · 数据截至 ' + d.lastDate;
      var note = d.note + ' 来源：' + d.sourceFile;
      document.getElementById('cnote').textContent = note;
      var warnings = [];
      if (d.quality.invalid || d.quality.duplicates || d.quality.partial) warnings.push('数据检查：剔除异常 ' + d.quality.invalid + ' 根，重复 ' + d.quality.duplicates + ' 根，基础分钟不足的周期 ' + d.quality.partial + ' 根');
      if (d.lastDate.slice(0, 10) < new Date().toLocaleDateString('sv-SE')) warnings.push('行情截至 ' + d.lastDate + '，不是当前实时行情');
      status(warnings.join('；'));
      ['cdate', 'cfrom', 'cto'].forEach(function (id) {
        var el = document.getElementById(id); el.min = d.firstDate.slice(0, 10); el.max = d.lastDate.slice(0, 10);
      });
      document.getElementById('cdate').value = d.lastDate.slice(0, 10);
      document.getElementById('cfrom').value = d.firstDate.slice(0, 10);
      document.getElementById('cto').value = d.lastDate.slice(0, 10);
      draw(true);
      if (oldView && oldView.n === d.bars.length) chartHandle.setView(oldView.start, oldView.end);
      renderLegend(); saveSettings();
      if (S.hp || S.golden) showLevelCard();
      renderVp();
    }).catch(function (e) {
      if (!active || token !== requestId || e.name === 'AbortError') return;
      S.data = null; clearChart(); meta.textContent = '加载失败';
      status(e.message); document.getElementById('cquote').textContent = '暂无行情';
      document.getElementById('ctable').textContent = e.message;
    });
  }

  function clearChart() {
    if (chartHandle) { chartHandle.destroy(); chartHandle = null; }
    var cv = document.getElementById('cc');
    if (cv) cv.getContext('2d').clearRect(0, 0, cv.width, cv.height);
  }

  function bind() {
    document.getElementById('cgo').onclick = function () { load(); };
        var ca = document.getElementById('canalyze');
        if (ca) ca.onclick = function () {
          var val = String((document.getElementById('ccode') || {}).value || '').trim();
          var m = val.match(/^\d{6}/);
          var code = m ? m[0] : S.code;
          if (/^\d{6}$/.test(String(code || ''))) location.hash = '#/stock?code=' + code;
        };
    document.getElementById('ccode').onkeydown = function (e) { if (e.key === 'Enter') load(); };
    document.getElementById('ccode').oninput = function (e) {
      var query = e.target.value.trim();
      document.getElementById('csymbols').innerHTML = symbols.filter(function (s) { return s.code.includes(query) || s.name.includes(query); }).slice(0, 40).map(function (s) { return '<option value="' + esc(s.code + ' ' + s.name) + '"></option>'; }).join('');
    };
    function changed() { document.getElementById('ccount').value = S.subs.length; subSettings(); saveSettings(); draw(); renderLegend(); }
    document.getElementById('ccount').onchange = function (e) {
      var count = Number(e.target.value), ids = Object.keys(SUBS);
      while (S.subs.length < count) { var id = ids[S.subs.length % ids.length]; S.subs.push({ id: id, params: SUBS[id].defaults.slice() }); }
      S.subs = S.subs.slice(0, count); changed();
    };
    var settings = document.getElementById('csubsettings');
    settings.onchange = function (e) {
      if (e.target.dataset.subIndex !== undefined) {
        var i = Number(e.target.dataset.subIndex), id = e.target.value;
        S.subs[i] = { id: id, params: SUBS[id].defaults.slice() }; changed();
      } else if (e.target.dataset.subParams !== undefined) {
        var i = Number(e.target.dataset.subParams), params = e.target.value.split(/[,，]/).map(Number);
        if (!validParams(S.subs[i].id, params)) { status('参数需为1~500整数，数量与指标匹配；MACD快线必须小于慢线'); e.target.value = S.subs[i].params.join(','); return; }
        S.subs[i].params = params; changed();
      }
    };
    settings.onkeydown = function (e) { if (e.key === 'Enter' && e.target.matches('input')) e.target.blur(); };
    settings.onclick = function (e) {
      if (e.target.dataset.removeSub !== undefined) { S.subs.splice(Number(e.target.dataset.removeSub), 1); changed(); }
      if (e.target.dataset.moveSub !== undefined) { var i = Number(e.target.dataset.moveSub); if (i > 0) { var s = S.subs[i - 1]; S.subs[i - 1] = S.subs[i]; S.subs[i] = s; changed(); } }
    };
    document.getElementById('capplyparams').onclick = function () {
      var mp = document.getElementById('cmaparams').value.split(/[,，]/).map(Number);
      var bp = document.getElementById('cbollparams').value.split(/[,，]/).map(Number);
      if (!mp.length || mp.length > 8 || mp.some(function (v) { return !Number.isInteger(v) || v < 1 || v > 500; }) || bp.length !== 2 || !Number.isInteger(bp[0]) || bp[0] < 2 || bp[0] > 500 || !(bp[1] > 0 && bp[1] <= 10)) { status('MA周期1~500（最多8条），BOLL周期2~500/倍数0~10'); return; }
      S.maPeriods = mp; S.bollParams = bp;
      S.candleStyle = document.getElementById('cstyle').value;
      S.mainHeight = Number(document.getElementById('cmainheight').value); S.subHeight = Number(document.getElementById('csubheight').value);
      changed();
    };
    document.getElementById('cfocus').onclick = function (e) {
      var focused = document.getElementById('cworkspace').classList.toggle('chart-focused');
      e.target.textContent = focused ? '退出专注' : '专注看盘';
    };
    document.getElementById('czoomin').onclick = function () { if (chartHandle) chartHandle.zoom(0.8); };
    document.getElementById('czoomout').onclick = function () { if (chartHandle) chartHandle.zoom(1.25); };
    document.getElementById('cback').onclick = function () { if (chartHandle) { var v = chartHandle.view(); chartHandle.pan(-Math.max(1, Math.floor((v.end - v.start + 1) / 3))); } };
    document.getElementById('cforward').onclick = function () { if (chartHandle) { var v = chartHandle.view(); chartHandle.pan(Math.max(1, Math.floor((v.end - v.start + 1) / 3))); } };
    document.getElementById('clatest').onclick = function () { if (chartHandle) chartHandle.latest(S.limit || S.data.bars.length); };
    document.getElementById('clocate').onclick = function () {
      if (chartHandle && !chartHandle.locate(document.getElementById('cdate').value)) status('日期超出本地历史范围，或未选择日期');
    };
    document.getElementById('crange').onclick = function () {
      if (!S.data || !chartHandle) return;
      var from = document.getElementById('cfrom').value, to = document.getElementById('cto').value;
      if (!from || !to || from > to) { status('请选择正确的起止日期'); return; }
      var bars = S.data.bars, first = bars.findIndex(function (b) { return b.date.slice(0, 10) >= from; }), last = -1;
      for (var i = 0; i < bars.length; i++) if ((bars[i].startDate || bars[i].date).slice(0, 10) <= to) last = i;
      if (first < 0 || last < first) { status('该日期区间没有K线'); return; }
      chartHandle.setView(first, last);
    };
    document.getElementById('crangestat').onclick = function () {
      var from = document.getElementById('cfrom').value, to = document.getElementById('cto').value;
      if (!from || !to || from > to) { status('请选择正确的起止日期'); return; }
      rangeStat(from, to);
    };
    document.getElementById('crangeclose').onclick = closeRangeCard;
    document.getElementById('crangecard').addEventListener('click', function (e) {
      var rb = e.target.closest('[data-rank]');
      if (rb) { rankClick(rb.dataset.rank); return; }
      var tr = e.target.closest('[data-rankcode]');
      if (tr) rankNavigate(tr.dataset.rankcode, tr.dataset.rankname);
    });
    document.getElementById('cpattern').onclick = patternFromRange;
    document.getElementById('crangecpattern').onclick = patternFromRange;
    document.getElementById('cvp').onclick = toggleVp;
    document.getElementById('cvpclose').onclick = toggleVp;
    document.getElementById('cvpwin').onchange = function (e) { vpWindow = e.target.value; renderVp(); };
    document.getElementById('cprofile').onclick = toggleProfile;
    document.getElementById('cprofileclose').onclick = toggleProfile;
    document.getElementById('cprofiledate').onchange = function (e) { prof.date = e.target.value; loadProfile(); };
    document.getElementById('csim').onclick = function () {
      var card = document.getElementById('csimcard');
      var show = card.style.display === 'none';
      card.style.display = show ? '' : 'none';
      if (show) renderSimRows();
    };
    document.getElementById('csimclose').onclick = function () { document.getElementById('csimcard').style.display = 'none'; };
    document.getElementById('csimadd').onclick = function () {
      simSync();
      if (!sim) renderSimRows();
      if (sim.rows.length >= 10) { status('最多预演10天'); return; }
      sim.rows.push({ pct: 0, vol: simDefaultVol() });
      renderSimRows();
    };
    document.getElementById('csimrows').onclick = function (e) {
      var del = e.target.dataset.simDel;
      if (del !== undefined && sim) {
        simSync();
        sim.rows.splice(Number(del), 1);
        if (!sim.rows.length) sim.rows.push({ pct: 0, vol: simDefaultVol() });
        renderSimRows();
      }
    };
    document.getElementById('csimapply').onclick = simApply;
    document.getElementById('csimexit').onclick = simExit;
    document.getElementById('cscroll').oninput = function (e) {
      if (chartHandle) { var v = chartHandle.view(), start = Number(e.target.value); chartHandle.setView(start, start + v.end - v.start); }
    };
    document.getElementById('cprev').onclick = function () { nextStock(-1); };
    document.getElementById('cnext').onclick = function () { nextStock(1); };

    Array.prototype.forEach.call(document.querySelectorAll('[data-period]'), function (b) {
      b.onclick = function () {
        S.period = b.dataset.period;
        refreshButtons();
        load();
      };
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-limit]'), function (b) {
      b.onclick = function () {
        S.limit = Number(b.dataset.limit);
        refreshButtons(); saveSettings();
        if (chartHandle) chartHandle.latest(S.limit || S.data.bars.length);
      };
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-k]'), function (b) {
      b.onclick = function () { toggleFeature(b.dataset.k); };
    });
    document.getElementById('clevelcard').onclick = function (e) {
      var hp = e.target.dataset.hpSel, gs = e.target.dataset.goldSel;
      if (hp !== undefined) { hpSel = hpSel === Number(hp) ? 0 : Number(hp); showLevelCard(); draw(); return; }
      if (gs !== undefined) { goldenSel = goldenSel === Number(gs) ? -1 : Number(gs); showLevelCard(); draw(); return; }
      if (e.target.id === 'cgoldreset') { goldenSel = -1; showLevelCard(); draw(); return; }
      if (e.target.id === 'clevelclose') { document.getElementById('clevelcard').style.display = 'none'; }
    };
    subSettings();
  }

  function refreshButtons() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-period]'), function (b) {
      b.classList.toggle('on', b.dataset.period === S.period);
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-limit]'), function (b) {
      b.classList.toggle('on', Number(b.dataset.limit) === S.limit);
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-k]'), function (b) {
      b.classList.toggle('on', !!S[b.dataset.k]);
    });
    saveSettings();
  }

  function nextStock(step) {
    var list = navCtx && navCtx.codes && navCtx.codes.length ? navCtx.codes : null;
    if (!list) {
      try { var watch = JSON.parse(localStorage.getItem('fupan_watchlist') || '[]'); if (Array.isArray(watch) && watch.length) list = watch; } catch (e) { /* ignore */ }
    }
    if (!list) list = symbols;
    if (!list.length) return;
    var i = list.findIndex(function (s) { return s.code === S.code; });
    if (i < 0) i = 0;
    var ni = (i + step + list.length) % list.length;
    if (navCtx && navCtx.codes === list) { navCtx.index = ni; sessionStorage.setItem('chartNavCtx', JSON.stringify(navCtx)); }
    document.getElementById('ccode').value = list[ni].code; load();
    renderNavCtx();
  }

  // ---------- 快捷键层 ----------
  // 31-39/310=周期，70=撑压，71=黄金分割，F5=刷新，F8=循环周期，Tab=显隐均线，↑↓=缩放，
  // Ctrl+←→=光标移10根（+Alt=30根），Home/End=首尾，Insert/Delete=加/删自选，
  // 直接敲指标名（MACD/KDJ/BOLL/CCI/RSI/WR/OBV/ATR/BIAS）切换指标。
  var PERIOD_KEYS = { '31': '1min', '32': '5min', '33': '15min', '34': '30min', '35': '60min', '36': 'day', '37': 'week', '38': 'month', '39': 'quarter', '310': 'year' };
  var FEATURE_KEYS = { '70': 'hp', '71': 'golden' };
  var INDICATOR_KEYS = { MACD: 'macd', KDJ: 'kdj', RSI: 'rsi', CCI: 'cci', WR: 'wr', OBV: 'obv', ATR: 'atr', BIAS: 'bias' };
  var INDICATOR_NA = { SKDJ: '慢速随机指标', EXPMA: '指数平滑移动平均线' };
  var digitBuf = '', digitTimer = 0, alphaBuf = '', alphaTimer = 0;

  function setPeriod(p) {
    if (!PERIOD_LABEL[p] || S.period === p) return;
    S.period = p;
    refreshButtons();
    load();
  }

  function cyclePeriod() {
    var order = Object.keys(PERIOD_LABEL);
    setPeriod(order[(order.indexOf(S.period) + 1) % order.length]);
  }

  function toggleFeature(k) {
    if ((k === 'hp' || k === 'golden') && !S[k] && S.period !== 'day') { status('撑压/黄金分割为日线口径，请先按 36 切回日线'); return; }
    S[k] = !S[k];
    refreshButtons();
    if (k === 'hp' || k === 'golden') showLevelCard();
    var names = { ma: '均线', boll: 'BOLL', td9: '九转', hp: '撑压', golden: '黄金分割' };
    status((names[k] || k) + (S[k] ? ' 开' : ' 关'));
  }

  function fireDigit() {
    var p = PERIOD_KEYS[digitBuf], f = FEATURE_KEYS[digitBuf];
    digitBuf = '';
    clearTimeout(digitTimer);
    if (p) setPeriod(p);
    else if (f) toggleFeature(f);
  }

  function pushDigit(k) {
    digitBuf += k;
    clearTimeout(digitTimer);
    var keys = Object.keys(PERIOD_KEYS).concat(Object.keys(FEATURE_KEYS));
    var hasLonger = keys.some(function (x) { return x.length > digitBuf.length && x.indexOf(digitBuf) === 0; });
    if ((PERIOD_KEYS[digitBuf] || FEATURE_KEYS[digitBuf]) && !hasLonger) { fireDigit(); return; }
    digitTimer = setTimeout(function () {
      if (PERIOD_KEYS[digitBuf] || FEATURE_KEYS[digitBuf]) fireDigit();
      else digitBuf = '';
    }, 700);
  }

  function applyIndicator(id) {
    if (!SUBS[id]) return;
    if (S.subs.length) S.subs[0] = { id: id, params: SUBS[id].defaults.slice() };
    else S.subs.push({ id: id, params: SUBS[id].defaults.slice() });
    document.getElementById('ccount').value = S.subs.length;
    subSettings(); saveSettings(); draw(); renderLegend();
    status('副图1 → ' + SUBS[id].name);
  }

  function pushAlpha(k) {
    alphaBuf = (alphaBuf + k).toUpperCase();
    clearTimeout(alphaTimer);
    if (alphaBuf === 'BOLL') {
      alphaBuf = '';
      S.boll = !S.boll;
      refreshButtons(); draw(); renderLegend();
      status('BOLL ' + (S.boll ? '开' : '关'));
      return;
    }
    if (INDICATOR_KEYS[alphaBuf]) { var id = INDICATOR_KEYS[alphaBuf]; alphaBuf = ''; applyIndicator(id); return; }
    if (INDICATOR_NA[alphaBuf]) { status(INDICATOR_NA[alphaBuf] + '（' + alphaBuf + '）暂未接入'); alphaBuf = ''; return; }
    var words = Object.keys(INDICATOR_KEYS).concat(Object.keys(INDICATOR_NA), ['BOLL']);
    if (!words.some(function (x) { return x.indexOf(alphaBuf) === 0; })) { alphaBuf = ''; return; }
    alphaTimer = setTimeout(function () { alphaBuf = ''; }, 900);
  }

  function watchAdd() {
    if (!S.data) return;
    try {
      var list = JSON.parse(localStorage.getItem('fupan_watchlist') || '[]');
      if (!Array.isArray(list)) list = [];
      if (list.some(function (x) { return x.code === S.code; })) { status(S.code + ' 已在自选'); return; }
      list.push({ code: S.code, name: S.data.name || '', at: Date.now() });
      localStorage.setItem('fupan_watchlist', JSON.stringify(list));
      status('已加自选：' + S.code + ' ' + (S.data.name || ''));
    } catch (e) { status('自选写入失败：' + e.message); }
  }

  function watchRemove() {
    if (!S.data) return;
    try {
      var list = JSON.parse(localStorage.getItem('fupan_watchlist') || '[]');
      if (!Array.isArray(list)) list = [];
      var left = list.filter(function (x) { return x.code !== S.code; });
      if (left.length === list.length) { status(S.code + ' 不在自选'); return; }
      localStorage.setItem('fupan_watchlist', JSON.stringify(left));
      status('已删自选：' + S.code);
    } catch (e) { status('自选写入失败：' + e.message); }
  }

  // 只注册一次：bind() 每次进页面都会执行，挂在里面会随进出次数叠加
  document.addEventListener('keydown', function (e) {
    if (!active || e.defaultPrevented) return;
    var tag = (e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    var mod = e.ctrlKey || e.metaKey;
    if (e.key === 'PageDown') { e.preventDefault(); nextStock(1); }
    else if (e.key === 'PageUp') { e.preventDefault(); nextStock(-1); }
    else if (e.key === 'F5') { e.preventDefault(); load(true); }
    else if (e.key === 'F2') { e.preventDefault(); toggleVp(); }
    else if (e.key === 'F3') { e.preventDefault(); toggleProfile(); }
    else if (e.key === 'F8') { e.preventDefault(); cyclePeriod(); }
    else if (e.key === 'Tab') { e.preventDefault(); S.ma = !S.ma; refreshButtons(); draw(); renderLegend(); status('均线 ' + (S.ma ? '显示' : '隐藏')); }
    else if (e.key === 'ArrowUp' && !mod) { e.preventDefault(); if (chartHandle) chartHandle.zoom(0.8); }
    else if (e.key === 'ArrowDown' && !mod) { e.preventDefault(); if (chartHandle) chartHandle.zoom(1.25); }
    else if (e.key === 'ArrowLeft' && mod) { e.preventDefault(); if (chartHandle) chartHandle.moveCursor(e.altKey ? -30 : -10); }
    else if (e.key === 'ArrowRight' && mod) { e.preventDefault(); if (chartHandle) chartHandle.moveCursor(e.altKey ? 30 : 10); }
    else if (e.key === 'Home') { e.preventDefault(); if (chartHandle) chartHandle.first(); }
    else if (e.key === 'End') { e.preventDefault(); if (chartHandle) chartHandle.last(); }
    else if (e.key === 'Insert') { e.preventDefault(); watchAdd(); }
    else if (e.key === 'Delete') { e.preventDefault(); watchRemove(); }
    else if (e.key === 'Escape') { closeRangeCard(); ['clevelcard', 'cvpcard', 'csimcard', 'cprofilecard'].forEach(function (id) { var c = document.getElementById(id); if (c) c.style.display = 'none'; }); digitBuf = ''; alphaBuf = ''; }
    else if (/^[0-9]$/.test(e.key) && !mod && !e.altKey) { pushDigit(e.key); }
    else if (/^[a-zA-Z]$/.test(e.key) && !mod && !e.altKey) { pushAlpha(e.key); }
  });

  function renderNavCtx() {
    var el = document.getElementById('cnavctx');
    if (!el) return;
    if (navCtx && navCtx.codes && navCtx.codes.length) {
      var i = navCtx.codes.findIndex(function (s) { return s.code === S.code; });
      if (i >= 0) navCtx.index = i;
      var pos = (navCtx.index != null ? navCtx.index : 0) + 1;
      el.textContent = navCtx.label + ' · ' + pos + '/' + navCtx.codes.length;
      el.title = '来源：' + navCtx.label + '（PageUp/PageDown 翻页）';
    } else {
      el.textContent = '';
      el.title = '';
    }
  }

  window.pageChart = function (options) {
    active = true;
    clearChart();
    var main = document.getElementById('main');
    main.onclick = null;
    main.innerHTML = shell();
    bind();

    try { navCtx = JSON.parse(sessionStorage.getItem('chartNavCtx') || 'null'); } catch (e) { navCtx = null; }
    if (navCtx && (!Array.isArray(navCtx.codes) || !navCtx.codes.length)) navCtx = null;

    var pending = String(sessionStorage.getItem('chartCode') || sessionStorage.getItem('klineCode') || '');
    if (/^\d{6}$/.test(pending)) {
      S.code = pending;
      document.getElementById('ccode').value = pending;
    }
    load();
    renderNavCtx();
    if (!symbols.length) fetch('/api/chart/symbols').then(function (r) { return r.json(); }).then(function (d) { if (d.ok) symbols = d.symbols; }).catch(function () { /* 代码直接输入仍可用 */ });
  };

  window.disposeChartPage = function () { active = false; requestId++; if (controller) controller.abort(); if (rankState.timer) clearTimeout(rankState.timer); prof.code = null; prof.data = null; clearChart(); };
})();

// 复盘平台 · 统一 K 线组件
// 三个页面（日线/ZIG、分钟、特色公式）共用同一套 Canvas 绘制、十字光标、浮层与缩放平移。
// 用法：
//   KChart.render(container, {
//     bars: [{date,o,h,l,c,v}],
//     height: 420,
//     panes: [
//       { type:'price', ratio:0.62, overlays:[{name,series,color,dash,width}], markers:[{idx,price,dir,color,text,textOnly}],
//         hlines:[{price,color,dash,label,width}] },
//       { type:'volume', ratio:0.15 },
//       { type:'macd', ratio:0.23, bar:[], lines:[{name,series,color,dash}] }
//     ],
//     tip: function (idx) { return html; },
//     onRangeSelect: function (startIdx, endIdx) {}   // 右键拖选区间（松开触发）
//   });
// 交互：滚轮缩放、按住拖动平移、双击复位、右键拖选区间。颜色全部取 CSS 变量。
(function () {
  'use strict';

  function cvar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function colorOf(key, fallback) {
    var map = { accent: '--accent', up: '--up', down: '--down', muted: '--muted', text: '--text', hi: '--hi' };
    if (/^#[0-9a-f]{3,8}$/i.test(key || '')) return key;
    return cvar(map[key] || map[fallback] || '--accent');
  }

  function render(container, opts) {
    if (!container || !opts || !Array.isArray(opts.bars) || !opts.bars.length) return null;

    if (container._kchart) container._kchart.destroy();
    var cv = container.querySelector('canvas');
    if (!cv) {
      cv = document.createElement('canvas');
      container.appendChild(cv);
    }
    var tip = container.querySelector('.kdtip');
    if (!tip) {
      tip = document.createElement('div');
      tip.className = 'kdtip';
      container.appendChild(tip);
    }

    var bars = opts.bars;
    var n = bars.length;
    var panes = (opts.panes && opts.panes.length) ? opts.panes : [{ type: 'price', ratio: 1 }];
    var H = opts.height || 420;
    var W = 0, dpr = 1;
    var padL = 74, padR = 16, padT = 6, padB = 28;
    var iw = 0, ih = 0;
    var cache = null;
    var geo = null;
    var view = opts.view ? { start: opts.view.start, end: opts.view.end } : { start: Math.max(0, n - (opts.visible || n)), end: n - 1 };
    var drag = null;
    var rangeDrag = null;
    var rafPending = false, frameId = 0, destroyed = false, selected = null;

    function vis() {
      var s = Math.max(0, Math.floor(view.start));
      var e = Math.min(n - 1, Math.ceil(view.end));
      if (e < s) e = s;
      return { s: s, e: e, span: Math.max(1, e - s) };
    }

    function X(i) {
      var v = vis();
      return padL + iw * (i - v.s + 0.5) / (v.e - v.s + 1);
    }

    function idxAt(mx) {
      var v = vis();
      return Math.max(v.s, Math.min(v.e, Math.floor(v.s + (mx - padL) / iw * (v.e - v.s + 1))));
    }

    function priceRange() {
      var v = vis();
      var lo = Infinity, hi = -Infinity;
      for (var i = v.s; i <= v.e; i++) {
        if (bars[i].l < lo) lo = bars[i].l;
        if (bars[i].h > hi) hi = bars[i].h;
      }
      var pricePane = panes.filter(function (p) { return p.type === 'price'; })[0];
      if (pricePane && pricePane.overlays) {
        pricePane.overlays.forEach(function (o) {
          for (var j = v.s; j <= v.e; j++) {
            var val = o.series[j];
            if (typeof val === 'number' && Number.isFinite(val)) {
              if (val < lo) lo = val;
              if (val > hi) hi = val;
            }
          }
        });
      }
      if (pricePane && pricePane.hlines) {
        pricePane.hlines.forEach(function (hl) {
          if (typeof hl.price === 'number' && Number.isFinite(hl.price)) {
            if (hl.price < lo) lo = hl.price;
            if (hl.price > hi) hi = hl.price;
          }
        });
      }
      if (!(hi > lo)) hi = lo + 1;
      var pad = (hi - lo) * 0.06;
      return { lo: lo - pad, hi: hi + pad };
    }

    function layout() {
      var box = container.getBoundingClientRect();
      W = Math.max(240, Math.floor(box.width));
      dpr = window.devicePixelRatio || 1;
      cv.width = Math.floor(W * dpr);
      cv.height = Math.floor(H * dpr);
      cv.style.width = W + 'px';
      cv.style.height = H + 'px';
      iw = W - padL - padR;
      ih = H - padT - padB;

      var gap = 8;
      var total = panes.reduce(function (s, p) { return s + (p.ratio || 1); }, 0);
      var avail = ih - gap * (panes.length - 1);
      var y = padT;
      panes.forEach(function (p) {
        var block = Math.max(48, Math.round(avail * (p.ratio || 1) / total));
        p.headerY = y;
        p.y0 = y + 22;
        p.h = block - 22;
        y += block + gap;
      });

      var pr = priceRange();
      geo = { W: W, H: H, padL: padL, padR: padR, padT: padT, padB: padB, iw: iw, ih: ih, lo: pr.lo, hi: pr.hi };
      geo.Y = function (price) {
        var pp = panes[0];
        return pp.y0 + pp.h * (geo.hi - price) / (geo.hi - geo.lo);
      };
      geo.X = X;
    }

    function lineTo(g, series, color, dash, width, yFn) {
      var v = vis();
      g.strokeStyle = color;
      g.lineWidth = width || 1.2;
      g.setLineDash(dash || []);
      g.beginPath();
      var started = false;
      for (var i = v.s; i <= v.e; i++) {
        var val = series[i];
        if (typeof val !== 'number' || !Number.isFinite(val)) { started = false; continue; }
        var yy = yFn ? yFn(val, i) : geo.Y(val);
        if (!started) { g.moveTo(X(i), yy); started = true; }
        else g.lineTo(X(i), yy);
      }
      g.stroke();
      g.setLineDash([]);
    }

    function drawStatic(g) {
      var v = vis();
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, W, H);
      g.font = '11px "Microsoft YaHei",system-ui,sans-serif';

      var pricePane = panes[0];
      var cUp = cvar('--up'), cDown = cvar('--down'), muted = cvar('--muted');

      // 主图网格
      g.strokeStyle = cvar('--line');
      g.lineWidth = 1;
      g.fillStyle = muted;
      g.textAlign = 'right';
      g.textBaseline = 'middle';
      for (var k = 0; k <= 4; k++) {
        var py = pricePane.y0 + pricePane.h * k / 4;
        g.beginPath();
        g.moveTo(padL, py);
        g.lineTo(W - padR, py);
        g.stroke();
        g.fillText((geo.hi - (geo.hi - geo.lo) * k / 4).toFixed(2), padL - 6, py);
      }

      // K 线（只画可见区间）
      var bw = Math.max(1, Math.min(24, iw / (v.e - v.s + 1) * 0.7));
      g.save(); g.beginPath(); g.rect(padL, pricePane.y0, iw, pricePane.h); g.clip();
      for (var i = v.s; i <= v.e; i++) {
        var r = bars[i];
        var rising = r.c >= r.o;
        g.strokeStyle = r.sim ? cvar('--accent') : (rising ? cUp : cDown);
        g.fillStyle = g.strokeStyle;
        var cx = X(i);
        g.beginPath();
        g.moveTo(cx, geo.Y(r.h));
        g.lineTo(cx, geo.Y(r.l));
        g.stroke();
        var top = geo.Y(Math.max(r.o, r.c));
        var bot = geo.Y(Math.min(r.o, r.c));
        if (r.sim) g.strokeRect(cx - bw / 2, top, bw, Math.max(1, bot - top));
        else if (opts.candleStyle === 'hollow' && rising && bot - top > 1) g.strokeRect(cx - bw / 2, top, bw, bot - top);
        else g.fillRect(cx - bw / 2, top, bw, Math.max(1, bot - top));
      }

      // 叠加线
      if (pricePane.overlays) {
        pricePane.overlays.forEach(function (o) {
          lineTo(g, o.series, colorOf(o.color), o.dash, o.width);
        });
      }

      // 水平线（撑压 / 黄金分割等）：价位 + 右侧标签
      if (pricePane.hlines) {
        pricePane.hlines.forEach(function (hl) {
          if (typeof hl.price !== 'number' || !Number.isFinite(hl.price)) return;
          var hy = geo.Y(hl.price);
          if (hy < pricePane.y0 || hy > pricePane.y0 + pricePane.h) return;
          g.strokeStyle = colorOf(hl.color);
          g.lineWidth = hl.width || 1;
          g.setLineDash(hl.dash || [5, 4]);
          g.beginPath();
          g.moveTo(padL, hy);
          g.lineTo(W - padR, hy);
          g.stroke();
          g.setLineDash([]);
          if (hl.label) {
            g.font = '10px "Microsoft YaHei",sans-serif';
            g.textAlign = 'right';
            g.textBaseline = 'bottom';
            g.fillStyle = colorOf(hl.color);
            g.fillText(hl.label, W - padR - 2, hy - 1);
          }
        });
      }

      // 标记
      if (pricePane.markers) {
        pricePane.markers.forEach(function (mk) {
          if (mk.idx == null || mk.idx < v.s || mk.idx > v.e) return;
          var px = X(mk.idx);
          var py = geo.Y(mk.price);
          g.fillStyle = colorOf(mk.color);
          if (!mk.textOnly) {
            g.beginPath();
            if (mk.dir === 'above') {
              g.moveTo(px, py - 13);
              g.lineTo(px - 4, py - 7);
              g.lineTo(px + 4, py - 7);
            } else {
              g.moveTo(px, py + 13);
              g.lineTo(px - 4, py + 7);
              g.lineTo(px + 4, py + 7);
            }
            g.closePath();
            g.fill();
          }
          if (mk.text) {
            g.font = 'bold ' + (mk.size || 10) + 'px "Microsoft YaHei",sans-serif';
            g.textAlign = 'center';
            g.textBaseline = mk.dir === 'above' ? 'bottom' : 'top';
            g.fillStyle = colorOf(mk.color);
            g.fillText(mk.text, px, py + (mk.dir === 'above' ? -14 : 14));
          }
        });
      }

      g.restore();
      pricePane.scale = { lo: geo.lo, hi: geo.hi };
      // 副图
      panes.forEach(function (p) {
        if (p.type === 'price') return;
        g.save(); g.beginPath(); g.rect(0, p.y0, W, p.h + 1); g.clip();
        if (p.type === 'volume') {
          var vmax = 0;
          var values = p.values || bars.map(function (b) { return b.v; });
          for (var j = v.s; j <= v.e; j++) if ((values[j] || 0) > vmax) vmax = values[j];
          (p.lines || []).forEach(function (l) { for (var j = v.s; j <= v.e; j++) if (l.series[j] > vmax) vmax = l.series[j]; });
          if (!(vmax > 0)) vmax = 1;
          g.fillStyle = muted;
          g.textAlign = 'right';
          g.textBaseline = 'middle';
          p.scale = { lo: 0, hi: vmax };
          g.fillText(shortNum(vmax) + (p.unit || '手'), padL - 6, p.y0 + 9);
          for (var m = v.s; m <= v.e; m++) {
            var vh = p.h * (values[m] || 0) / vmax;
            g.fillStyle = bars[m].sim ? cvar('--accent') : (bars[m].c >= bars[m].o ? cUp : cDown);
            g.fillRect(X(m) - bw / 2, p.y0 + p.h - vh, bw, Math.max(1, vh));
          }
          (p.lines || []).forEach(function (l) { lineTo(g, l.series, colorOf(l.color), l.dash, l.width, function (val) { return p.y0 + p.h * (1 - val / vmax); }); });
        } else if (p.type === 'macd') {
          var maxAbs = 0;
          for (var q = v.s; q <= v.e; q++) {
            if (p.bar && typeof p.bar[q] === 'number' && Math.abs(p.bar[q]) > maxAbs) maxAbs = Math.abs(p.bar[q]);
          }
          (p.lines || []).forEach(function (l) {
            for (var q2 = v.s; q2 <= v.e; q2++) {
              if (typeof l.series[q2] === 'number' && Math.abs(l.series[q2]) > maxAbs) maxAbs = Math.abs(l.series[q2]);
            }
          });
          if (!(maxAbs > 0)) maxAbs = 1;
          maxAbs *= 1.08;
          p.scale = { lo: -maxAbs, hi: maxAbs };
          var zero = p.y0 + p.h / 2;
          g.fillStyle = muted; g.textAlign = 'right';
          g.fillText(maxAbs.toFixed(3), padL - 6, p.y0 + 8);
          g.fillText('0', padL - 6, zero);
          g.strokeStyle = cvar('--line');
          g.beginPath();
          g.moveTo(padL, zero);
          g.lineTo(W - padR, zero);
          g.stroke();
          (p.bar || []).forEach(function (val, i2) {
            if (i2 < v.s || i2 > v.e || typeof val !== 'number' || !Number.isFinite(val)) return;
            var bh = p.h / 2 * Math.abs(val) / maxAbs;
            g.fillStyle = bars[i2].sim ? cvar('--accent') : (val >= 0 ? cUp : cDown);
            g.fillRect(X(i2) - bw / 2, val >= 0 ? zero - bh : zero, bw, Math.max(1, bh));
          });
          (p.lines || []).forEach(function (l) {
            lineTo(g, l.series, colorOf(l.color), l.dash, l.width, function (val) {
              return zero - (p.h / 2) * val / maxAbs;
            });
          });
        } else if (p.type === 'indicator') {
          // KDJ / RSI：固定或自动范围 + 参考线
          var ilo = p.min, ihi = p.max;
          if (ilo == null || ihi == null) {
            var vals = [];
            (p.lines || []).forEach(function (l) {
              for (var i3 = v.s; i3 <= v.e; i3++) {
                if (typeof l.series[i3] === 'number' && Number.isFinite(l.series[i3])) vals.push(l.series[i3]);
              }
            });
            if (!vals.length) vals = [0, 1];
            if (ilo == null) ilo = vals.reduce(function (a, b) { return Math.min(a, b); }, Infinity);
            if (ihi == null) ihi = vals.reduce(function (a, b) { return Math.max(a, b); }, -Infinity);
          }
          if (p.expand) {
            (p.lines || []).forEach(function (l) {
              for (var k = v.s; k <= v.e; k++) if (Number.isFinite(l.series[k])) { ilo = Math.min(ilo, l.series[k]); ihi = Math.max(ihi, l.series[k]); }
            });
          }
          if (!(ihi > ilo)) ihi = ilo + 1;
          p.scale = { lo: ilo, hi: ihi };
          g.fillStyle = muted; g.textAlign = 'right';
          g.fillText(shortNum(ihi), padL - 6, p.y0 + 8);
          g.fillText(shortNum(ilo), padL - 6, p.y0 + p.h - 8);
          var iy = function (val) { return p.y0 + p.h * (ihi - val) / (ihi - ilo); };
          (p.guides || []).forEach(function (gv) {
            var gy = iy(gv);
            g.strokeStyle = cvar('--line');
            g.setLineDash([3, 3]);
            g.beginPath();
            g.moveTo(padL, gy);
            g.lineTo(W - padR, gy);
            g.stroke();
            g.setLineDash([]);
            g.fillStyle = muted;
            g.textAlign = 'right';
            g.textBaseline = 'middle';
            g.fillText(String(gv), padL - 6, gy);
          });
          (p.lines || []).forEach(function (l) {
            lineTo(g, l.series, colorOf(l.color), l.dash, l.width, iy);
          });
        }
        g.restore();
      });

      // 日期刻度（可见区间内约 6 个）
      g.fillStyle = muted;
      g.textAlign = 'center';
      g.textBaseline = 'top';
      var step = Math.max(1, Math.ceil((v.e - v.s + 1) / Math.max(2, Math.floor(iw / 145))));
      for (var d = v.s; d <= v.e; d += step) {
        var label = String(bars[d].date);
        g.fillText(label, Math.max(padL + 44, Math.min(W - padR - 46, X(d))), H - padB + 7);
      }
    }

    function shortNum(v) {
      if (!Number.isFinite(v)) return '—';
      return Math.abs(v) >= 1e8 ? (v / 1e8).toFixed(2) + '亿' : (Math.abs(v) >= 1e4 ? (v / 1e4).toFixed(2) + '万' : v.toFixed(2));
    }
    function drawHeaders(g, idx) {
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.font = '11px "Microsoft YaHei",sans-serif'; g.textBaseline = 'middle'; g.textAlign = 'left';
      panes.forEach(function (p) {
        g.fillStyle = cvar('--panel'); g.fillRect(0, p.headerY, W, 20);
        var title = p.title || (p.type === 'price' ? '价格' : p.type.toUpperCase());
        g.fillStyle = cvar('--hi'); g.fillText(title, padL, p.headerY + 10);
        var x = padL + g.measureText(title).width + 16;
        var lines = p.overlays || p.lines || [];
        if (p.type === 'volume') lines = [{ name: p.unit === '亿' ? '额' : '量', series: p.values || bars.map(function (b) { return b.v; }), color: 'text' }].concat(lines);
        if (p.type === 'macd') lines = [{ name: 'MACD', series: p.bar, color: 'text' }].concat(lines);
        lines.forEach(function (l) {
          var text = l.name + ' ' + shortNum(l.series[idx]);
          if (x + g.measureText(text).width > W - padR) return;
          g.fillStyle = colorOf(l.color); g.fillText(text, x, p.headerY + 10); x += g.measureText(text).width + 16;
        });
      });
    }
    function paint(idx, mouseY) {
      var g = cv.getContext('2d');
      g.setTransform(1, 0, 0, 1, 0, 0);
      g.clearRect(0, 0, cv.width, cv.height);
      if (cache) g.drawImage(cache, 0, 0);
      drawHeaders(g, idx == null ? vis().e : idx);
      if (typeof opts.onHover === 'function') opts.onHover(idx == null ? vis().e : idx);
      if (idx === null || idx === undefined) {
        tip.style.display = 'none';
        return;
      }
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.strokeStyle = cvar('--muted');
      g.lineWidth = 1;
      g.setLineDash([3, 3]);
      var x = X(idx);
      g.beginPath();
      g.moveTo(x, padT);
      g.lineTo(x, H - padB);
      g.stroke();
      if (mouseY !== null && mouseY !== undefined) {
        g.beginPath();
        g.moveTo(padL, mouseY);
        g.lineTo(W - padR, mouseY);
        g.stroke();
      }
      g.setLineDash([]);
      if (rangeDrag) {
        var rs = Math.min(rangeDrag.s, rangeDrag.e), re = Math.max(rangeDrag.s, rangeDrag.e);
        var vv = vis();
        var rbw = Math.max(1, Math.min(24, iw / (vv.e - vv.s + 1) * 0.7));
        var x1 = X(rs) - rbw / 2, x2 = X(re) + rbw / 2;
        g.save();
        g.globalAlpha = 0.15;
        g.fillStyle = cvar('--accent');
        g.fillRect(x1, padT, x2 - x1, H - padT - padB);
        g.restore();
        g.strokeStyle = cvar('--accent');
        g.lineWidth = 1;
        g.beginPath();
        g.moveTo(x1, padT); g.lineTo(x1, H - padB);
        g.moveTo(x2, padT); g.lineTo(x2, H - padB);
        g.stroke();
      }
      g.font = '11px "Microsoft YaHei",sans-serif';
      var dateText = String(bars[idx].date), dateWidth = g.measureText(dateText).width + 12;
      var dateX = Math.max(padL, Math.min(W - dateWidth, x - dateWidth / 2));
      g.fillStyle = cvar('--panel2'); g.fillRect(dateX, H - padB, dateWidth, padB);
      g.fillStyle = cvar('--hi'); g.textAlign = 'left'; g.fillText(dateText, dateX + 6, H - padB / 2);
      panes.forEach(function (p) {
        if (mouseY == null || mouseY < p.y0 || mouseY > p.y0 + p.h || !p.scale) return;
        var value = p.scale.hi - (mouseY - p.y0) / p.h * (p.scale.hi - p.scale.lo);
        g.fillStyle = cvar('--panel2'); g.fillRect(0, mouseY - 10, padL - 2, 20);
        g.fillStyle = cvar('--hi'); g.textAlign = 'right'; g.fillText(shortNum(value), padL - 6, mouseY);
      });
      if (typeof opts.tip === 'function') {
        tip.innerHTML = opts.tip(idx);
        tip.style.display = 'block';
        var left = x + 14;
        var tw = tip.getBoundingClientRect().width;
        if (left + tw > W) left = Math.max(4, x - tw - 14);
        tip.style.left = left + 'px';
        tip.style.top = '20px';
      }
    }

    function build() {
      if (destroyed || !container.isConnected) return;
      layout();
      cache = document.createElement('canvas');
      cache.width = cv.width;
      cache.height = cv.height;
      drawStatic(cache.getContext('2d'));
      paint(null, null);
      if (typeof opts.onViewChange === 'function') opts.onViewChange({ start: vis().s, end: vis().e, n: n });
    }

    function scheduleBuild() {
      if (rafPending) return;
      rafPending = true;
      frameId = requestAnimationFrame(function () {
        rafPending = false;
        if (!destroyed) build();
      });
    }

    function setView(start, end) {
      var span = Math.min(n - 1, Math.max(0, Math.round(end - start)));
      start = Math.max(0, Math.min(n - 1 - span, Math.round(start)));
      view = { start: start, end: start + span };
      build();
    }
    function zoom(factor, anchor) {
      var v = vis(), count = v.e - v.s + 1;
      var newCount = Math.max(Math.min(5, n), Math.min(n, Math.round(count * factor)));
      if (anchor == null) anchor = (v.s + v.e) / 2;
      var ratio = count > 1 ? (anchor - v.s) / (count - 1) : 0.5;
      var start = Math.round(anchor - ratio * (newCount - 1));
      setView(start, start + newCount - 1);
    }
    function onWheel(e) {
      e.preventDefault();
      var mx = e.clientX - cv.getBoundingClientRect().left;
      if (mx < padL || mx > W - padR) return;
      zoom(e.deltaY > 0 ? 1.25 : 0.8, idxAt(mx));
    }

    function onDown(e) {
      if (e.button === 2) {
        if (typeof opts.onRangeSelect !== 'function') return;
        var rx = e.clientX - cv.getBoundingClientRect().left;
        if (rx < padL || rx > W - padR) return;
        cv.focus({ preventScroll: true });
        cv.setPointerCapture(e.pointerId);
        rangeDrag = { s: idxAt(rx), e: idxAt(rx) };
        paint(rangeDrag.s, null);
        return;
      }
      if (e.button !== 0) return;
      cv.focus({ preventScroll: true });
      cv.setPointerCapture(e.pointerId);
      drag = { x: e.clientX, view: { start: view.start, end: view.end } };
      cv.style.cursor = 'grabbing';
    }

    function onUp(e) {
      if (e && cv.hasPointerCapture(e.pointerId)) cv.releasePointerCapture(e.pointerId);
      if (rangeDrag) {
        var rs = Math.min(rangeDrag.s, rangeDrag.e), re = Math.max(rangeDrag.s, rangeDrag.e);
        rangeDrag = null;
        paint(null, null);
        if (re > rs && typeof opts.onRangeSelect === 'function') opts.onRangeSelect(rs, re);
      }
      drag = null;
      cv.style.cursor = 'crosshair';
    }

    function onContextMenu(e) { e.preventDefault(); }

    function onDblClick() {
      view = { start: 0, end: n - 1 };
      build();
    }

    function onMove(e) {
      var rect = cv.getBoundingClientRect();
      var x = e.clientX - rect.left;
      var y = e.clientY - rect.top;
      if (rangeDrag) {
        rangeDrag.e = idxAt(x);
        paint(rangeDrag.e, null);
        return;
      }
      if (drag) {
        var span = drag.view.end - drag.view.start;
        var shift = -(e.clientX - drag.x) / iw * (span + 1);
        var start = drag.view.start + shift;
        start = Math.max(0, Math.min(n - 1 - span, Math.round(start)));
        view = { start: start, end: start + span };
        scheduleBuild();
        return;
      }
      if (x < padL || x > W - padR || y < 0 || y > H) { paint(null, null); return; }
      selected = idxAt(x);
      paint(selected, y);
    }

    function onLeave() {
      if (!drag) paint(null, null);
    }

    function onKey(e) {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      var v = vis(), span = v.e - v.s;
      if (['ArrowLeft', 'ArrowRight', 'Home', 'End', '+', '=', '-'].indexOf(e.key) < 0) return;
      e.preventDefault();
      if (e.key === 'Home') { setView(0, span); selected = 0; paint(selected, null); return; }
      if (e.key === 'End') { setView(n - 1 - span, n - 1); selected = n - 1; paint(selected, null); return; }
      if (e.key === '+' || e.key === '=') { zoom(0.8); return; }
      if (e.key === '-') { zoom(1.25); return; }
      var current = selected == null || selected < v.s || selected > v.e ? v.e : selected;
      selected = Math.max(0, Math.min(n - 1, current + (e.key === 'ArrowLeft' ? -1 : 1)));
      if (selected < v.s) setView(selected, selected + span);
      if (selected > v.e) setView(selected - span, selected);
      paint(selected, null);
    }
    cv.style.cursor = 'crosshair'; cv.style.touchAction = 'none'; cv.tabIndex = 0;
    cv.setAttribute('aria-label', 'K线图：方向键逐根查看，Home/End定位首尾，加减键缩放');
    cv.addEventListener('pointermove', onMove);
    cv.addEventListener('pointerleave', onLeave);
    cv.addEventListener('pointerdown', onDown);
    cv.addEventListener('pointerup', onUp);
    cv.addEventListener('pointercancel', onUp);
    cv.addEventListener('keydown', onKey);
    cv.addEventListener('wheel', onWheel, { passive: false });
    cv.addEventListener('dblclick', onDblClick);
    cv.addEventListener('contextmenu', onContextMenu);
    var resizeObserver = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(function () { scheduleBuild(); }) : null;
    if (resizeObserver) resizeObserver.observe(container);
    build();

    var handle = {
      redraw: build,
      reset: function () { setView(0, n - 1); },
      setView: setView,
      zoom: zoom,
      pan: function (delta) { setView(view.start + delta, view.end + delta); },
      latest: function (count) { setView(Math.max(0, n - (count || vis().span + 1)), n - 1); },
      locate: function (date) {
        if (date < String(bars[0].startDate || bars[0].date).slice(0, 10) || date > String(bars[n - 1].date).slice(0, 10)) return false;
        var idx = bars.findIndex(function (b) { return String(b.date).slice(0, 10) >= date; });
        if (idx < 0) return false;
        var span = Math.min(n - 1, vis().e - vis().s);
        setView(idx - Math.floor(span / 2), idx + Math.ceil(span / 2));
        selected = idx; paint(idx, null);
        return true;
      },
      view: function () { return { start: vis().s, end: vis().e, n: n }; },
      moveCursor: function (delta) {
        var v = vis(), span = v.e - v.s;
        var current = selected == null || selected < v.s || selected > v.e ? v.e : selected;
        selected = Math.max(0, Math.min(n - 1, current + delta));
        if (selected < v.s) setView(selected, selected + span);
        if (selected > v.e) setView(selected - span, selected);
        paint(selected, null);
      },
      first: function () { var span = vis().e - vis().s; setView(0, span); selected = 0; paint(selected, null); },
      last: function () { var span = vis().e - vis().s; setView(n - 1 - span, n - 1); selected = n - 1; paint(selected, null); },
      destroy: function () {
        if (destroyed) return;
        destroyed = true; cancelAnimationFrame(frameId);
        if (resizeObserver) resizeObserver.disconnect();
        cv.removeEventListener('pointermove', onMove);
        cv.removeEventListener('pointerleave', onLeave);
        cv.removeEventListener('pointerdown', onDown);
        cv.removeEventListener('pointerup', onUp);
        cv.removeEventListener('pointercancel', onUp);
        cv.removeEventListener('keydown', onKey);
        cv.removeEventListener('wheel', onWheel);
        cv.removeEventListener('dblclick', onDblClick);
        cv.removeEventListener('contextmenu', onContextMenu);
        cv.style.cursor = ''; tip.style.display = 'none';
        if (container._kchart === handle) container._kchart = null;
      },
    };
    container._kchart = handle;
    window.KChart._last = handle;
    return handle;
  }

  window.KChart = { render: render, cvar: cvar };
})();

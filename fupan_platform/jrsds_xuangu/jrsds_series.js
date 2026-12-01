// 公式引擎用的 3 年序列加载器（Float32 定长块）
// 数据由 jrsds_build_series.py 生成：panel/series.bin + panel/series_meta.json
//
// 布局：[字段][股票][交易日]，字段顺序 o,h,l,c,v，每段 stocks*n 个 float32。
// 这样每只股票的切片在 memory 里是连续的，evalStock 逐元素拷到普通 Array 即可。
const fs = require('fs');
const path = require('path');

function loadSeries(dir) {
  const metaPath = path.join(dir, 'panel', 'series_meta.json');
  const binPath = path.join(dir, 'panel', 'series.bin');
  if (!fs.existsSync(metaPath) || !fs.existsSync(binPath)) return null;

  const meta = JSON.parse(fs.readFileSync(metaPath, 'utf8'));
  const stocks = meta.codes.length;
  const n = meta.n;
  const per = stocks * n * 4;
  const buf = fs.readFileSync(binPath);
  if (buf.length !== per * meta.fields.length) {
    throw new Error('series.bin 长度 ' + buf.length + ' 与 meta 不符（应为 ' + per * meta.fields.length + '）');
  }
  // Buffer 可能带非 4 字节对齐的 byteOffset，拷成独立 ArrayBuffer 再用
  const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.length);
  const views = {};
  meta.fields.forEach((k, i) => {
    views[k] = new Float32Array(ab, i * per, stocks * n);
  });

  const dateIndex = Object.create(null);
  (meta.dates || []).forEach((d, i) => { dateIndex[d] = i; });

  return {
    n: n,
    codes: meta.codes,
    dates: meta.dates || [],
    dateIndex: dateIndex,
    builtAt: meta.built_at,
    o: views.o, h: views.h, l: views.l, c: views.c, v: views.v,
  };
}

function loadIndexSeries(dir) {
  const p = path.join(dir, 'panel', 'index_series.json');
  if (!fs.existsSync(p)) return null;
  return JSON.parse(fs.readFileSync(p, 'utf8'));
}

// 把请求里的日期落到序列的最后一天（返回 1-based 的 end；不传日期则用整段）
function resolveEnd(S, date) {
  if (!S) return 0;
  // 旧版 65 天 series.json 没有日期轴，只能按最后一天求值
  if (!S.dateIndex) return S.n;
  const d = String(date || '').replace(/\//g, '-');
  if (!d) return S.n;
  const key = /^\d{8}$/.test(d) ? d.slice(0, 4) + '-' + d.slice(4, 6) + '-' + d.slice(6, 8) : d.slice(0, 10);
  const i = S.dateIndex[key];
  if (i === undefined) return -1;
  return i + 1;
}

module.exports = { loadSeries, loadIndexSeries, resolveEnd };

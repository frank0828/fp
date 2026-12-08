// Minimal static file server + formula evaluation API (no dependencies).
const http = require('http');
const fs = require('fs');
const path = require('path');
const formula = require('./jrsds_formula.js');
const seriesLib = require('./jrsds_series.js');

// 静态根目录 = 本文件所在目录（项目自包含，随意搬迁）
const root = __dirname;
let port = Number(process.argv[2] || 8778);

// 历史截面 / 板块按日回算由 Python 面板提供（pyapi，默认 5100）
const PY = String(process.env.FUPAN_PY || 'http://127.0.0.1:5100').replace(/\/+$/, '');
const PY_URL = new URL(PY);

const types = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
};

// 时序：优先用 3 年二进制面板（panel/series.bin），没有则退回 65 天的 series.json
let SERIES = null;
try {
  SERIES = seriesLib.loadSeries(root);
  if (SERIES) {
    console.log(`series loaded: ${SERIES.codes.length} stocks x ${SERIES.n} days (panel/series.bin ${SERIES.dates[0]} ~ ${SERIES.dates[SERIES.n - 1]})`);
  }
} catch (e) {
  console.log('panel series 未加载: ' + e.message);
}
if (!SERIES) {
  try {
    const t0 = Date.now();
    SERIES = JSON.parse(fs.readFileSync(path.join(root, 'series.json'), 'utf8'));
    console.log(`series loaded: ${SERIES.codes.length} stocks x ${SERIES.n} days (series.json ${Date.now() - t0}ms，无日期轴)`);
  } catch (e) {
    console.log('series.json 未加载，公式功能不可用:', e.message);
  }
}

// 指数序列（INDEXC 等函数用）
let INDEX_SERIES = null;
try {
  INDEX_SERIES = seriesLib.loadIndexSeries(root)
    || JSON.parse(fs.readFileSync(path.join(root, 'index_series.json'), 'utf8'));
  console.log(`index series loaded: ${INDEX_SERIES.codes.length} indices x ${INDEX_SERIES.n} days`);
} catch (e) {
  console.log('index_series.json 未加载，INDEXC 等函数不可用:', e.message);
}

// 板块成分（INBLOCK 等函数用）
let MEMBERS = null;
try {
  MEMBERS = JSON.parse(fs.readFileSync(path.join(root, 'block_members.json'), 'utf8'));
  console.log(`block members loaded: ${Object.keys(MEMBERS.blocks).length} blocks / ${Object.keys(MEMBERS.codes).length} codes`);
} catch (e) {
  console.log('block_members.json 未加载，INBLOCK 等函数不可用:', e.message);
}

function sendJson(res, code, obj) {
  const buf = Buffer.from(JSON.stringify(obj), 'utf8');
  res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': buf.length });
  res.end(buf);
}

// /api/snapshot 等转发到 pyapi（本机 5100）
function proxyPy(req, res, targetPath) {
  const up = http.request({
    host: PY_URL.hostname,
    port: PY_URL.port || 80,
    path: targetPath,
    method: req.method,
  }, (ur) => {
    const h = { 'Content-Type': ur.headers['content-type'] || 'application/json; charset=utf-8' };
    // 上游可能已 gzip，头必须透传
    if (ur.headers['content-encoding']) h['Content-Encoding'] = ur.headers['content-encoding'];
    res.writeHead(ur.statusCode || 502, h);
    ur.pipe(res);
  });
  up.setTimeout(120000, () => up.destroy(new Error('上游超时')));
  up.on('error', (e) => {
    if (res.headersSent) { res.end(); return; }
    sendJson(res, 502, {
      ok: false,
      error: '策略服务未启动：在 fupan_platform 目录执行 python -m pyapi（' + e.message + '）',
    });
  });
  if (req.method === 'POST') req.pipe(up); else up.end();
}

function handleFormula(req, res) {
  let body = '';
  req.on('data', (c) => { body += c; if (body.length > 1e6) req.destroy(); });
  req.on('end', () => {
    let expr = '';
    let date = '';
    try {
      const p = JSON.parse(body) || {};
      expr = String(p.expr || '');
      date = String(p.date || '');
    } catch (e) { /* ignore */ }
    if (!SERIES) return sendJson(res, 503, { ok: false, error: '服务端未加载时序数据（panel/series.bin 或 series.json）' });
    if (!expr.trim()) return sendJson(res, 400, { ok: false, error: '公式为空' });

    // asof：按选定日期截断序列（没有日期轴的旧数据只能按最后一天算）
    const end = seriesLib.resolveEnd(SERIES, date);
    if (end <= 0) {
      return sendJson(res, 200, {
        ok: false,
        error: '所选日期不在公式序列的交易日历内：' + date +
          '（可用范围 ' + (SERIES.dates ? SERIES.dates[0] + ' ~ ' + SERIES.dates[SERIES.n - 1] : '仅最新一日') + '）',
      });
    }

    const c = formula.compile(expr);
    if (!c.ok) return sendJson(res, 200, { ok: false, error: c.error });

    const t0 = Date.now();
    const codes = [];
    for (let i = 0; i < SERIES.codes.length; i++) {
      try {
        if (formula.evalStock(c.ast, SERIES, i, INDEX_SERIES, MEMBERS, end)) codes.push(SERIES.codes[i]);
      } catch (e) {
        return sendJson(res, 200, { ok: false, error: e.message });
      }
    }
    sendJson(res, 200, { ok: true, count: codes.length, codes, ms: Date.now() - t0, date: date || null });
  });
}

http.createServer((req, res) => {
  const urlPath = decodeURIComponent(req.url.split('?')[0]);
  const q = req.url.includes('?') ? req.url.slice(req.url.indexOf('?')) : '';

  if (urlPath === '/api/formula') {
    if (req.method !== 'POST') return sendJson(res, 405, { ok: false, error: 'POST only' });
    return handleFormula(req, res);
  }
  if (urlPath === '/api/snapshot' || urlPath === '/api/snapshot/meta' || urlPath === '/api/sector-snapshot') {
    return proxyPy(req, res, urlPath + q);
  }
  if (urlPath === '/api/meta') {
    return sendJson(res, 200, {
      ok: true,
      series: SERIES ? { stocks: SERIES.codes.length, days: SERIES.n, dates: !!(SERIES.dateIndex) } : null,
    });
  }

  const file = path.join(root, urlPath === '/' ? 'index.html' : urlPath);
  if (!file.startsWith(root)) { res.writeHead(403).end('forbidden'); return; }
  fs.stat(file, (statErr, st) => {
    if (statErr) { res.writeHead(404).end('not found'); return; }
    const ext = path.extname(file);
    // snapshot.json/snapshot.js 会随每日更新重建，但重建是原子替换的；
    // 用 ETag 校验（mtime+size），没变就 304，避免每次进页面重传 14MB，
    // 变了（重建后）就重新下发，既快又不会拿到旧/半写副本。
    const etag = 'W/"' + Math.floor(st.mtimeMs).toString(16) + '-' + st.size.toString(16) + '"';
    if (ext !== '.html' && req.headers['if-none-match'] === etag) {
      res.writeHead(304, { ETag: etag, 'Cache-Control': 'no-cache' }).end();
      return;
    }
    fs.readFile(file, (err, buf) => {
      if (err) { res.writeHead(404).end('not found'); return; }
      res.writeHead(200, {
        'Content-Type': types[ext] || 'application/octet-stream',
        'Content-Length': buf.length,
        'ETag': etag,
        'Cache-Control': ext === '.html' ? 'no-store, no-cache, must-revalidate' : 'no-cache',
        'Pragma': 'no-cache',
        'Expires': '0',
      });
      res.end(buf);
    });
  });
}).listen(port, '127.0.0.1', () => console.log('http://127.0.0.1:' + port));

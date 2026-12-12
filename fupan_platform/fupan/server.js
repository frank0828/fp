// 复盘平台 · 统一服务
// 静态页面 + 数据 API + Python 工具调用网关
const http = require('http');
const net = require('net');
const fs = require('fs');
const path = require('path');
const { spawn, exec } = require('child_process');

const ROOT = __dirname;
const PACKAGE_ROOT = path.resolve(ROOT, '..', '..');
const DATA = process.env.FUPAN_DATA_ROOT || path.resolve(PACKAGE_ROOT, '..', 'data');
const XUANGU = path.resolve(ROOT, '..', 'jrsds_xuangu');
const PORT = Number(process.argv[2] || 1239);

// Python 策略服务（pyapi）：目标硬编码，禁止由请求参数决定上游 host
const PY = String(process.env.FUPAN_PY || 'http://127.0.0.1:5100').replace(/\/+$/, '');
const PY_URL = new URL(PY);

// 本地 Python 解释器（供 /api/run 调用工具脚本用）：
// 优先 FUPAN_PYTHON 环境变量，其次项目根目录 .venv，最后退回 PATH 中的 python
const PY_BIN = (() => {
  const win = process.platform === 'win32';
  const rel = win ? ['Scripts', 'python.exe'] : ['bin', 'python3'];
  const cands = [];
  if (process.env.FUPAN_PYTHON) cands.push(process.env.FUPAN_PYTHON);
  cands.push(path.join(PACKAGE_ROOT, '.venv', ...rel));
  cands.push(path.resolve(ROOT, '..', '.venv', ...rel));
  for (const c of cands) {
    try { if (fs.existsSync(c)) return c; } catch (e) { /* ignore */ }
  }
  return win ? 'python' : 'python3';
})();

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
};

// ---------- 全局数据容器：由 load*() 填充，可由 reloadAll() 运行中重载 ----------
let SECTORS = null;
let STOCKS = [];
let SERIES_LIB = null;
let SERIES = null;
let SNAP_DATE = '';
let STOCK_NAMES = {};
let SNAP_ROWS = {};
let FORMULA = null;
let INDEX_SERIES = null;
let MEMBERS = null;

// ---------- 板块数据（复用选股项目已生成的 sectors.js） ----------
function loadSectors() {
  try {
  const src = fs.readFileSync(path.join(XUANGU, 'sectors.js'), 'utf8');
  const body = src.slice(src.indexOf('{'), src.lastIndexOf('}') + 1);
  const parsed = JSON.parse(body);
  if (!parsed || !Array.isArray(parsed.items) || !parsed.items.length) throw new Error('sectors.js 结构不完整或为空');
  // 自选股的板块索引跟着板块产物一起失效重建
  BLOCK_OF = null;
  BLOCK_META = null;
  SECTORS = parsed;
  console.log('sectors loaded: ' + SECTORS.items.length + ' @ ' + SECTORS.date);
  } catch (e) {
  // 每日更新正在重写产物时可能读到半写文件：保留上一份，别把页面清空
  console.log('sectors.js 未加载（保留上一份）: ' + e.message);
  }
}

// ---------- 个股列表（从 stock_data 目录名解析） ----------
function loadStocks() {
  try {
    const dir = path.join(DATA, 'stock_data');
  STOCKS = fs.readdirSync(dir)
    .filter((n) => /^\d{6}_/.test(n))
    .map((n) => {
      const i = n.indexOf('_');
      return { code: n.slice(0, i), name: n.slice(i + 1) };
    });
    console.log('stocks loaded: ' + STOCKS.length);
  } catch (e) {
    console.log('stock_data 未加载: ' + e.message);
    STOCKS = [];
  }
}

// 个股时序（涨停池 / K 线 / 公式用）：优先 3 年二进制面板，没有则退回 65 天 series.json
function loadSeries() {
  if (!SERIES_LIB) {
    try {
      SERIES_LIB = require(path.join(XUANGU, 'jrsds_series.js'));
    } catch (e) {
      console.log('jrsds_series 未加载: ' + e.message);
    }
  }
  let loaded = null;
  try {
  if (SERIES_LIB) loaded = SERIES_LIB.loadSeries(XUANGU);
  if (loaded) {
    console.log('series loaded: ' + loaded.codes.length + ' stocks x ' + loaded.n + ' days (panel/series.bin)');
  }
  } catch (e) {
    console.log('panel series 未加载: ' + e.message);
  }
  if (!loaded) {
    try {
      loaded = JSON.parse(fs.readFileSync(path.join(XUANGU, 'series.json'), 'utf8'));
      console.log('series loaded: ' + loaded.codes.length + ' stocks x ' + loaded.n + ' days (series.json，无日期轴)');
    } catch (e) {
      console.log('series.json 未加载（涨停池不可用）: ' + e.message);
    }
  }
  // 只有拿到完整数据才替换全局：构建期读到半写文件时沿用上一份
  if (loaded && loaded.codes && loaded.codes.length) SERIES = loaded;
  else if (SERIES) console.log('series 未更新（保留上一份 ' + SERIES.codes.length + ' x ' + SERIES.n + '）');
}

// ---------- /api/limitup：涨停池 / 连板 / 炸板 ----------
// 用 series.json 的 65 天收盘价现算连板与炸板，不依赖额外数据。
let LIMIT_CACHE = { at: 0, data: null };

function calcLimitPools() {
  const now = Date.now();
  if (LIMIT_CACHE.data && now - LIMIT_CACHE.at < 60000) return LIMIT_CACHE.data;
  if (!SERIES) return null;

  const n = SERIES.n;
  const codes = SERIES.codes;
  const c = SERIES.c;
  const h = SERIES.h;
  const v = SERIES.v;

  const up = [];      // 今日涨停
  const down = [];    // 今日跌停
  const broken = [];  // 炸板（盘中触板收盘未封）
  const boards = {};  // 连板分布

  // 用涨停价反推限幅：不依赖名称（ST/退市整理期/摘帽都会算错）
  const LIMITS = [5, 10, 20, 30];
  function hitLimit(prev, price) {
    for (let i = 0; i < LIMITS.length; i++) {
      const t = LIMITS[i];
      const p = Math.round(prev * (1 + t / 100) * 100) / 100;
      if (Math.abs(price - p) < 0.005) return t;
    }
    return 0;
  }
  function hitDown(prev, price) {
    for (let i = 0; i < LIMITS.length; i++) {
      const t = LIMITS[i];
      const p = Math.round(prev * (1 - t / 100) * 100) / 100;
      if (Math.abs(price - p) < 0.005) return t;
    }
    return 0;
  }
  function touchLimit(prev, high) {
    for (let i = 0; i < LIMITS.length; i++) {
      const t = LIMITS[i];
      const p = Math.round(prev * (1 + t / 100) * 100) / 100;
      if (high >= p - 0.005) return t;
    }
    return 0;
  }

  // 没涨停时用代码/名称猜限幅（仅用于炸板判定）
  function guessLimitPct(code, name) {
    if (/^(30|68)/.test(code)) return 20;
    if (/^(8|4)/.test(code)) return 30;
    if (name.indexOf('ST') >= 0) return 5;
    return 10;
  }

  for (let i = 0; i < codes.length; i++) {
    const base = i * n;
    const last = base + n - 1;
    const close = c[last];
    const prev = c[last - 1];
    if (!close || !prev) continue;

    const pct = (close / prev - 1) * 100;
    const name = (STOCK_NAMES[codes[i]] || '');
    const high = h[last];

    const upT = hitLimit(prev, close);          // >0 表示涨停，返回限幅档位
    const isUp = upT > 0;
    const isDown = hitDown(prev, close) > 0;

    // 炸板：用“涨停档位（已知则用已知，否则猜）”对应的涨停价判断最高价
    const limT = isUp ? upT : guessLimitPct(codes[i], name);
    const upPrice = Math.round(prev * (1 + limT / 100) * 100) / 100;
    const touched = high >= upPrice - 0.005;

    const item = {
      code: codes[i], name: name, pct: Math.round(pct * 100) / 100,
      close: Math.round(close * 100) / 100, prev: Math.round(prev * 100) / 100,
      amount: Math.round((v[last] || 0) / 1e6),
      isST: name.indexOf('ST') >= 0,
    };

    if (isUp) {
      // 连板数：从今天往前数连续涨停（同样用价格匹配）
      let b = 1;
      for (let k = 2; k <= Math.min(n - 1, 20); k++) {
        const ck = c[last - k + 1];
        const ck1 = c[last - k];
        if (!ck || !ck1) break;
        if (hitLimit(ck1, ck) > 0) b++;
        else break;
      }
      item.boards = b;
      up.push(item);
      boards[b] = (boards[b] || 0) + 1;
    } else if (isDown) {
      down.push(item);
    } else if (touched) {
      item.boards = 0;
      broken.push(item);
    }
  }

  const byBoards = (a, b) => (b.boards - a.boards) || (b.pct - a.pct);
  up.sort(byBoards);
  down.sort((a, b) => a.pct - b.pct);
  broken.sort((a, b) => b.pct - a.pct);

  const ladder = Object.keys(boards).map(Number).sort((a, b) => b - a)
    .map((k) => ({ boards: k, count: boards[k] }));

  const data = {
    date: SNAP_DATE,
    up: up, down: down, broken: broken, ladder: ladder,
    stats: { upCount: up.length, downCount: down.length, brokenCount: broken.length },
  };
  LIMIT_CACHE = { at: now, data: data };
  return data;
}

function loadSnapshot() {
  try {
    const snap = fs.readFileSync(path.join(XUANGU, 'snapshot.js'), 'utf8');
    const body = snap.slice(snap.indexOf('{'), snap.lastIndexOf('}') + 1);
    const SNAP = JSON.parse(body);
    if (!SNAP || !Array.isArray(SNAP.rows) || !SNAP.rows.length) throw new Error('snapshot.js 结构不完整或为空');
    const names = {};
    const rows = {};
    SNAP.rows.forEach((s) => {
      names[s.code] = s.name;
      rows[s.code] = s.v || {};
    });
    SNAP_DATE = SNAP.date || '';
    STOCK_NAMES = names;
    SNAP_ROWS = rows;
    console.log('snapshot loaded: ' + Object.keys(STOCK_NAMES).length + ' names @ ' + SNAP_DATE);
  } catch (e) {
    // 构建期文件可能正在重写：保留上一份快照，别把页面清空
    console.log('snapshot.js 未加载（保留上一份快照）: ' + e.message);
  }
}

function sendJson(res, code, obj) {
  const buf = Buffer.from(JSON.stringify(obj), 'utf8');
  res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': buf.length });
  res.end(buf);
}

// ---------- Python 策略服务：探活 + 反代 ----------
// 只反代到 PY 指定的 127.0.0.1 端口；请求方无法改变目标（防 SSRF）
let PY_ALIVE = { at: 0, ok: false, info: null };
let PY_PENDING = null;

// 返回 Promise<{ok, info}>：缓存有效直接用缓存，过期就等本次探测结果，
// 不能先返回旧值——否则刚启动/刚重启时页面会误报「策略服务未启动」。
function pyProbe() {
  const ttl = PY_ALIVE.ok ? 10000 : 3000;
  if (Date.now() - PY_ALIVE.at < ttl) return Promise.resolve(PY_ALIVE);
  if (PY_PENDING) return PY_PENDING;

  const p = new Promise((resolve) => {
    const done = (ok, info) => {
      PY_ALIVE = { at: Date.now(), ok: ok, info: info };
      resolve(PY_ALIVE);
    };
    const req = http.request({
      host: PY_URL.hostname,
      port: PY_URL.port || 80,
      path: '/health',
      method: 'GET',
      timeout: 15000,   // /health 含 MySQL 探活，实测 9~10s，超时给得太紧会误判为「未启动」
    }, (r) => {
      let body = '';
      r.on('data', (c) => { body += c; });
      r.on('end', () => {
        try {
          const info = JSON.parse(body);
          done(r.statusCode === 200 && !!info.ok, info);
        } catch (e) {
          done(false, null);
        }
      });
    });
    req.on('error', () => done(false, null));
    req.on('timeout', () => req.destroy(new Error('probe timeout')));
    req.end();
  });

  PY_PENDING = p;
  p.then(() => { PY_PENDING = null; }, () => { PY_PENDING = null; });
  return p;
}

// 健康信息 → 平台侧可用的能力清单（供 /api/meta 的 py.tools）
function pyTools(info) {
  if (!info) return [];
  return ['rt'];
}

function proxyPy(req, res, targetPath) {
  const chunks = [];
  let size = 0;
  let aborted = false;
  req.on('data', (c) => {
    size += c.length;
    if (size > 2e6) { aborted = true; req.destroy(); return; }
    chunks.push(c);
  });
  req.on('end', () => {
    if (aborted) return;
    const payload = chunks.length ? Buffer.concat(chunks) : null;
    const headers = {};
    if (req.headers['content-type']) headers['content-type'] = req.headers['content-type'];
    if (payload) headers['content-length'] = payload.length;

    const up = http.request({
      host: PY_URL.hostname,
      port: PY_URL.port || 80,
      path: targetPath,
      method: req.method,
      headers: headers,
    }, (ur) => {
      const h = {
        'Content-Type': ur.headers['content-type'] || 'application/json; charset=utf-8',
        'Cache-Control': 'no-store',
      };
      // 上游可能已 gzip（如 /api/snapshot 的 8.5MB 截面），头必须透传，否则浏览器解不开
      if (ur.headers['content-encoding']) h['Content-Encoding'] = ur.headers['content-encoding'];
      if (ur.headers['x-snapshot-cached']) h['X-Snapshot-Cached'] = ur.headers['x-snapshot-cached'];
      res.writeHead(ur.statusCode || 502, h);
      ur.pipe(res);
    });
    up.setTimeout(900000, () => up.destroy(new Error('上游超时（>15 分钟）')));
    up.on('error', (e) => {
      if (res.headersSent) { res.end(); return; }
      sendJson(res, 502, {
        ok: false,
        error: '策略服务未启动：在 fupan_platform 目录执行 python -m pyapi（' + e.message + '）',
      });
    });
    if (payload) up.write(payload);
    up.end();
  });
}

// 静态文件缓存策略：
//   html 一律 no-store（改完刷新即生效，杜绝浏览器拿旧页面）
//   js/css/json 用 ETag + no-cache：每次向服务端校验，没变就 304。
//   这条对 snapshot.json/snapshot.js（14MB）很关键：换页/重进选股页面
//   不再重复下载整包。构建期是原子替换，mtime/size 一变 ETag 就变，
//   不会拿到旧数据，也不会拿到半写文件。
const NO_STORE_EXT = new Set(['.html', '.htm']);
function etagOf(st) {
  return 'W/"' + Math.floor(st.mtimeMs).toString(16) + '-' + st.size.toString(16) + '"';
}
function serveFile(req, res, file) {
  fs.stat(file, (statErr, st) => {
    if (statErr) { res.writeHead(404).end('not found'); return; }
    const ext = path.extname(file).toLowerCase();
    const noStore = NO_STORE_EXT.has(ext);
    const mtime = st.mtime.toUTCString();
    const etag = etagOf(st);
    if (!noStore) {
      const inm = req.headers['if-none-match'];
      if (inm && inm === etag) {
        res.writeHead(304, { ETag: etag, 'Cache-Control': 'no-cache' }).end();
        return;
      }
      if (!inm && req.headers['if-modified-since'] === mtime) {
        res.writeHead(304, { ETag: etag, 'Last-Modified': mtime, 'Cache-Control': 'no-cache' }).end();
        return;
      }
    }
    fs.readFile(file, (err, buf) => {
      if (err) { res.writeHead(404).end('not found'); return; }
      res.writeHead(200, {
        'Content-Type': MIME[ext] || 'application/octet-stream',
        'Content-Length': buf.length,
        'Last-Modified': mtime,
        'ETag': etag,
        'Cache-Control': noStore ? 'no-store, no-cache, must-revalidate' : 'no-cache',
        'Pragma': 'no-cache',
        'Expires': '0',
      });
      res.end(buf);
    });
  });
}

// ---------- /api/run：统一调 Python ----------
// body: { tool: 'zhiting', args: [...] }
function handleRun(req, res) {
  let body = '';
  req.on('data', (c) => { body += c; if (body.length > 1e5) req.destroy(); });
  req.on('end', () => {
    let p;
    try { p = JSON.parse(body || '{}'); } catch (e) { return sendJson(res, 400, { ok: false, error: 'bad json' }); }
    const tool = String(p.tool || '');
    const args = Array.isArray(p.args) ? p.args.map(String) : [];
    if (!tool) return sendJson(res, 400, { ok: false, error: 'tool required' });

    // 白名单：只有登记过的工具能跑，避免任意命令执行
    const TOOLS = {
      zhiting: { cwd: path.join(PACKAGE_ROOT, '止盈计算器'), cmd: ['main.py'] },
    };
    const t = TOOLS[tool];
    if (!t) return sendJson(res, 400, { ok: false, error: '工具未登记: ' + tool });

    const t0 = Date.now();
    const cp = spawn(PY_BIN, t.cmd.concat(args), { cwd: t.cwd, timeout: 120000, env: process.env, windowsHide: true });
    let out = '';
    let err = '';
    cp.stdout.on('data', (d) => { out += d.toString('utf8'); if (out.length > 2e5) out = out.slice(-2e5); });
    cp.stderr.on('data', (d) => { err += d.toString('utf8'); if (err.length > 2e4) err = err.slice(-2e4); });
    cp.on('close', (code) => {
      sendJson(res, 200, { ok: code === 0, code, ms: Date.now() - t0, stdout: out, stderr: err });
    });
    cp.on('error', (e) => sendJson(res, 500, { ok: false, error: e.message }));
  });
}

// ---------- /api/job：每日更新定时任务（页面上设置 每日更新数据.bat 的运行时间） ----------
// 分工：本进程只负责「到点 spawn」，真正的抓数/落盘逻辑仍在 每日更新数据.bat → daily_update.py。
// 配置与最后一次运行结果落盘到 fupan/_daily_job.json，node 重启后依然生效。
const JOB_STATE_FILE = path.join(ROOT, '_daily_job.json');
const JOB_LOG_FILE = path.join(ROOT, '_daily_job.log');
const JOB_CWD = path.resolve(ROOT, '..');
const JOB_BAT = path.join(JOB_CWD, '每日更新数据.bat');
const JOB_SCRIPT = path.join(JOB_CWD, 'daily_update.py');
const JOB_MAX_LOG = 400;      // 内存保留的日志行数（完整日志写 _daily_job.log）
const JOB_CATCHUP_MIN = 180;  // 错过时间点后 3 小时内补跑一次（休眠/开机晚的场景）

let JOB = {
  enabled: false, time: '17:30',
  lastRunDate: '', lastStart: null, lastEnd: null, lastCode: null,
  log: [], running: false, pid: 0,
};

function jPad(n) { return (n < 10 ? '0' : '') + n; }
function jYmd(d) { return d.getFullYear() + '-' + jPad(d.getMonth() + 1) + '-' + jPad(d.getDate()); }
function jHm(d) { return jPad(d.getHours()) + ':' + jPad(d.getMinutes()); }
function jStamp(d) { return jYmd(d) + ' ' + jHm(d) + ':' + jPad(d.getSeconds()); }
function jTimeOk(s) { return /^([01]\d|2[0-3]):[0-5]\d$/.test(String(s || '')); }

function loadJob() {
  try {
    const d = JSON.parse(fs.readFileSync(JOB_STATE_FILE, 'utf8'));
    if (d && typeof d === 'object') {
      JOB.enabled = !!d.enabled;
      if (jTimeOk(d.time)) JOB.time = String(d.time);
      JOB.lastRunDate = String(d.lastRunDate || '');
      JOB.lastStart = d.lastStart || null;
      JOB.lastEnd = d.lastEnd || null;
      JOB.lastCode = typeof d.lastCode === 'number' ? d.lastCode : null;
    }
    console.log('job schedule: ' + (JOB.enabled ? '每日 ' + JOB.time : '未启用') +
      (JOB.lastRunDate ? '，上次运行 ' + JOB.lastRunDate : ''));
  } catch (e) {
    console.log('job schedule 未加载（首次使用，默认 17:30 未启用）: ' + e.message);
  }
}

function saveJob() {
  const payload = {
    enabled: JOB.enabled, time: JOB.time, lastRunDate: JOB.lastRunDate,
    lastStart: JOB.lastStart, lastEnd: JOB.lastEnd, lastCode: JOB.lastCode,
  };
  try { fs.writeFileSync(JOB_STATE_FILE, JSON.stringify(payload, null, 2), 'utf8'); }
  catch (e) { console.log('job schedule 保存失败: ' + e.message); }
}

function jobPush(line) {
  JOB.log.push(line);
  if (JOB.log.length > JOB_MAX_LOG) JOB.log.splice(0, JOB.log.length - JOB_MAX_LOG);
  try { fs.appendFileSync(JOB_LOG_FILE, line + '\n', 'utf8'); } catch (e) { /* 日志失败不影响任务 */ }
}

// 下一次触发时刻（未启用返回 null）：今天该时刻已过则顺延到明天
function jobNextRun() {
  if (!JOB.enabled) return null;
  const p = JOB.time.split(':').map(Number);
  const now = new Date();
  const t = new Date(now.getFullYear(), now.getMonth(), now.getDate(), p[0], p[1], 0, 0);
  if (t <= now) t.setDate(t.getDate() + 1);
  return t;
}

function jobState() {
  const next = jobNextRun();
  return {
    ok: true,
    config: { enabled: JOB.enabled, time: JOB.time },
    state: {
      running: JOB.running, pid: JOB.pid || 0,
      lastRunDate: JOB.lastRunDate || null,
      lastStart: JOB.lastStart, lastEnd: JOB.lastEnd, lastCode: JOB.lastCode,
    },
    nextRun: next ? jYmd(next) + ' ' + jHm(next) : null,
    today: jYmd(new Date()),
    now: jStamp(new Date()),
    target: {
      bat: JOB_BAT, batExists: fs.existsSync(JOB_BAT),
      script: JOB_SCRIPT, cwd: JOB_CWD,
    },
    logFile: JOB_LOG_FILE,
    log: JOB.log.slice(-200),
  };
}

function jobRun(reason) {
  if (JOB.running) return { ok: false, error: '上一次更新还在跑（PID ' + JOB.pid + '），请等它结束' };

  // 优先跑 bat（用户可见的那份入口，里面含 python 探测与 chcp）；找不到时退回直跑 daily_update.py
  let cmd, args;
  if (fs.existsSync(JOB_BAT)) { cmd = 'cmd.exe'; args = ['/c', JOB_BAT]; }
  else if (fs.existsSync(JOB_SCRIPT)) { cmd = PY_BIN; args = [JOB_SCRIPT]; }
  else return { ok: false, error: '找不到 每日更新数据.bat 或 daily_update.py' };

  JOB.running = true;
  JOB.lastStart = jStamp(new Date());
  JOB.lastEnd = null;
  JOB.lastCode = null;
  JOB.lastRunDate = jYmd(new Date());  // 先占住当天，避免定时器在同一分钟里重复触发
  JOB.log = [];
  try { if (fs.statSync(JOB_LOG_FILE).size > 5e6) fs.writeFileSync(JOB_LOG_FILE, ''); }
  catch (e) { /* 日志文件不存在时忽略 */ }

  jobPush('=== ' + JOB.lastStart + ' 开始执行（' + reason + '） ===');
  jobPush('$ ' + cmd + ' ' + args.join(' '));
  saveJob();

  const env = Object.assign({}, process.env, { PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' });
  let cp;
  try {
    cp = spawn(cmd, args, { cwd: JOB_CWD, env: env, windowsHide: true });
  } catch (e) {
    JOB.running = false;
    JOB.lastEnd = jStamp(new Date());
    jobPush('[启动失败] ' + e.message);
    saveJob();
    return { ok: false, error: e.message };
  }

  JOB.pid = cp.pid || 0;
  let buf = '';
  const onData = (d) => {
    buf += d.toString('utf8');
    const lines = buf.split(/\r?\n/);
    buf = lines.pop();
    for (const ln of lines) if (ln.trim() !== '') jobPush(ln);
  };
  cp.stdout.on('data', onData);
  cp.stderr.on('data', onData);
  cp.on('error', (e) => jobPush('[进程错误] ' + e.message));
  cp.on('close', (code) => {
    if (buf.trim()) jobPush(buf);
    JOB.running = false;
    JOB.pid = 0;
    JOB.lastEnd = jStamp(new Date());
    JOB.lastCode = typeof code === 'number' ? code : -1;
    jobPush('=== 结束：退出码 ' + JOB.lastCode + '（' + JOB.lastEnd + '） ===');
    saveJob();
    console.log('[job] 完成，退出码 ' + JOB.lastCode);
  });

  console.log('[job] 已启动（' + reason + '）PID ' + JOB.pid);
  return { ok: true, pid: JOB.pid };
}

// 每 20 秒看一次：到点且今天没跑过就触发；错过 3 小时内补跑一次，更久则等明天
function jobTick() {
  if (!JOB.enabled || JOB.running) return;
  const now = new Date();
  if (JOB.lastRunDate === jYmd(now)) return;
  const p = JOB.time.split(':').map(Number);
  const target = new Date(now.getFullYear(), now.getMonth(), now.getDate(), p[0], p[1], 0, 0);
  const late = (now - target) / 60000;
  if (late < 0 || late > JOB_CATCHUP_MIN) return;
  jobRun('定时 ' + JOB.time + (late >= 1 ? '（迟 ' + Math.round(late) + ' 分钟）' : ''));
}

// ---------- /api/sectors：板块排行 ----------
function handleSectors(q, res) {
  if (!SECTORS) return sendJson(res, 503, { ok: false, error: 'sectors 未加载' });
  const sortKey = q.get('sort') || 'chg20';
  const asc = q.get('order') === 'asc';
  const limit = Math.min(Number(q.get('limit') || 20), 200);
  const kind = q.get('kind');
  let rows = SECTORS.items.filter((s) => (kind ? s.kind === kind : true));
  rows.sort((a, b) => {
    const va = a[sortKey] === null || a[sortKey] === undefined ? -1e9 : a[sortKey];
    const vb = b[sortKey] === null || b[sortKey] === undefined ? -1e9 : b[sortKey];
    return asc ? va - vb : vb - va;
  });
  sendJson(res, 200, { ok: true, date: SECTORS.date, total: rows.length, rows: rows.slice(0, limit) });
}

// ---------- /api/min/symbols：分钟数据可用标的 ----------
const MIN_SYMBOL_CACHE = {};
function handleMinSymbols(q, res) {
  const period = String(q.get('period') || '5min');
  if (['1min', '2min', '5min'].indexOf(period) < 0) {
    return sendJson(res, 400, { ok: false, error: 'period 只支持 1min / 2min / 5min' });
  }
  const now = Date.now();
  const hit = MIN_SYMBOL_CACHE[period];
  if (hit && now - hit.at < 60000) return sendJson(res, 200, hit.data);

  const dir = path.join(DATA, period);
  let names;
  try { names = fs.readdirSync(dir); } catch (e) {
    return sendJson(res, 200, { ok: false, error: '目录不存在', dir });
  }
  const seen = {};
  const symbols = [];
  for (const n of names) {
    const m = n.match(/(\d{6})\.csv$/);
    if (!m) continue;
    const code = m[1];
    if (seen[code]) continue;
    seen[code] = 1;
    symbols.push({ code, name: STOCK_NAMES[code] || '' });
  }
  symbols.sort((a, b) => (a.code < b.code ? -1 : 1));
  const data = { ok: true, period, count: symbols.length, symbols };
  MIN_SYMBOL_CACHE[period] = { at: now, data };
  return sendJson(res, 200, data);
}

// ---------- /api/zig：K 线 + ZIG 波峰波谷 ----------
function readDaily(code) {
  const stock = STOCKS.find((s) => s.code === code);
  if (!stock) return null;
  const file = path.join(DATA, 'stock_data', code + '_' + stock.name, '日线', code + '_daily.csv');
  if (!fs.existsSync(file)) return null;
  const lines = fs.readFileSync(file, 'utf8').split(/\r?\n/).filter(Boolean);
  if (lines.length < 2) return null;
  const head = lines[0].split(',').map((x) => x.trim());
  const ix = {};
  head.forEach((k, i) => { ix[k] = i; });
  if (!['timestamps', 'open', 'high', 'low', 'close'].every((k) => ix[k] !== undefined)) return null;
  const rows = [];
  for (const ln of lines.slice(1)) {
    const c = ln.split(',');
    const date = c[ix.timestamps];
    const o = Number(c[ix.open]);
    const h = Number(c[ix.high]);
    const l = Number(c[ix.low]);
    const cl = Number(c[ix.close]);
    if (!date || ![o, h, l, cl].every(Number.isFinite) || cl <= 0) continue;
    const vol = ix.volume !== undefined ? Number(c[ix.volume]) : 0;
    const amt = ix.amount !== undefined ? Number(c[ix.amount]) : 0;
    rows.push({
      date, o, h, l, c: cl,
      v: Number.isFinite(vol) ? vol : 0,
      a: Number.isFinite(amt) ? amt : 0,
      prev: ix.pre_close !== undefined && Number(c[ix.pre_close]) > 0 ? Number(c[ix.pre_close]) : null,
    });
  }
  return rows.length ? { stock, rows } : null;
}

// 分钟 K 线解析（中文表头：日期,时间,开盘,最高,最低,收盘,成交量,成交额）
function readMinuteBars(period, code) {
  const file = findMinuteFile(period, code);
  if (!file) return null;
  const lines = fs.readFileSync(file, 'utf8').split(/\r?\n/).filter(Boolean);
  if (lines.length < 2) return null;
  const head = lines[0].replace(/^\uFEFF/, '').split(',').map((x) => x.trim());
  if (head[0] !== '日期' || head[1] !== '时间') return null;
  const rows = [];
  for (const ln of lines.slice(1)) {
    const c = ln.split(',');
    if (c.length < 8) continue;
    const o = Number(c[2]), h = Number(c[3]), l = Number(c[4]), cl = Number(c[5]);
    if (![o, h, l, cl].every(Number.isFinite) || cl <= 0) continue;
    rows.push({ date: c[0] + ' ' + c[1], o, h, l, c: cl, v: Number(c[6]) || 0, a: Number(c[7]) || 0 });
  }
  return rows.length ? { file, rows } : null;
}

// 周/月/季/年使用完整日线聚合；分钟合成严格区分上午、下午，右闭合计时。
const CHART_PERIODS = ['day', 'week', 'month', 'quarter', 'year', '1min', '2min', '5min', '15min', '30min', '60min', '120min'];
function normalizeChartRows(rows) {
  const byDate = new Map();
  let invalid = 0, duplicates = 0;
  for (const r of rows) {
    if (!/^\d{4}-\d{2}-\d{2}( \d{2}:\d{2}(:\d{2})?)?$/.test(r.date) ||
        ![r.o, r.h, r.l, r.c].every((v) => Number.isFinite(v) && v > 0) ||
        r.h < Math.max(r.o, r.c, r.l) || r.l > Math.min(r.o, r.c)) { invalid++; continue; }
    if (byDate.has(r.date)) duplicates++;
    byDate.set(r.date, { ...r });
  }
  return { rows: [...byDate.values()].sort((a, b) => a.date.localeCompare(b.date)), invalid, duplicates };
}
function aggregateChartRows(rows, period, sourcePeriod) {
  if (period === sourcePeriod) return rows.map((r) => ({ ...r, startDate: r.date, samples: 1 }));
  const groups = new Map();
  const minutes = /min$/.test(period) ? Number(period.replace('min', '')) : 0;
  const baseMinutes = Number(sourcePeriod.replace('min', ''));
  for (const r of rows) {
    const day = r.date.slice(0, 10);
    let key, expectedSamples = null;
    if (minutes) {
      const time = r.date.slice(11, 16).split(':').map(Number);
      const t = time[0] * 60 + time[1];
      const start = t >= 570 && t <= 690 ? 570 : (t >= 780 && t <= 900 ? 780 : null);
      if (start === null) continue;
      const slot = Math.max(1, Math.ceil((t - start) / minutes));
      key = day + ':' + start + ':' + slot;
      expectedSamples = minutes / baseMinutes;
    } else if (period === 'week') {
      const dt = new Date(day + 'T00:00:00Z');
      dt.setUTCDate(dt.getUTCDate() - (dt.getUTCDay() + 6) % 7);
      key = dt.toISOString().slice(0, 10);
    } else if (period === 'month') key = day.slice(0, 7);
    else if (period === 'quarter') key = day.slice(0, 4) + '-Q' + Math.ceil(Number(day.slice(5, 7)) / 3);
    else key = day.slice(0, 4);
    let g = groups.get(key);
    if (!g) {
      g = { ...r, startDate: r.date, samples: 1, expectedSamples };
      groups.set(key, g);
    } else {
      g.h = Math.max(g.h, r.h); g.l = Math.min(g.l, r.l);
      g.c = r.c; g.date = r.date; g.v += r.v; g.a += r.a; g.samples++;
    }
  }
  return [...groups.values()].map((g) => ({ ...g, partial: g.expectedSamples !== null && g.samples < g.expectedSamples }));
}
// ---------- /api/chart：统一看盘数据（日线/分钟） ----------
function handleChart(q, res) {
  const code = String(q.get('code') || '').trim();
  const period = String(q.get('period') || 'day');
  const requested = q.get('limit') || '500';
  const limit = requested === 'all' ? Infinity : Number(requested);
  if (!/^\d{6}$/.test(code)) return sendJson(res, 400, { ok: false, error: 'code 必须是 6 位数字' });
  if (!CHART_PERIODS.includes(period)) return sendJson(res, 400, { ok: false, error: '不支持的周期：' + period });
  if (requested !== 'all' && (!Number.isInteger(limit) || limit < 1 || limit > 200000)) {
    return sendJson(res, 400, { ok: false, error: 'limit 必须为 1~200000 的整数或 all' });
  }
  const sourcePeriod = /min$/.test(period) ? (['1min', '2min'].includes(period) ? '1min' : '5min') : 'day';
  let source, name = '', sourceFile;
  if (sourcePeriod === 'day') {
    const d = readDaily(code);
    if (!d) return sendJson(res, 404, { ok: false, error: '找不到 ' + code + ' 的日线数据' });
    name = d.stock.name; source = d.rows;
    sourceFile = path.join(DATA, 'stock_data', code + '_' + name, '日线', code + '_daily.csv');
  } else {
    const r = readMinuteBars(sourcePeriod, code);
    if (!r) return sendJson(res, 404, { ok: false, error: period + ' 需要本地 ' + sourcePeriod + ' 数据，' + code + ' 暂无可用文件' });
    name = (STOCKS.find((s) => s.code === code) || {}).name || '';
    source = r.rows; sourceFile = r.file;
  }
  const normalized = normalizeChartRows(source);
  const allBars = aggregateChartRows(normalized.rows, period, sourcePeriod);
  allBars.forEach((b, i) => {
    if (period !== 'day') b.prev = i ? allBars[i - 1].c : b.prev || null;
    b.change = b.prev > 0 ? b.c - b.prev : null;
    b.pct = b.prev > 0 ? (b.c / b.prev - 1) * 100 : null;
  });
  const offset = Math.max(0, allBars.length - limit);
  const bars = allBars.slice(offset);
  if (!bars.length) return sendJson(res, 404, { ok: false, error: '没有可用 K 线' });
  const out = {
    ok: true, code, name, period, limit: requested, bars, total: allBars.length,
    sourcePeriod, sourceFile, volumeUnit: sourcePeriod === 'day' ? '股' : '手', adjustment: '不复权',
    firstDate: allBars[0].date, lastDate: allBars[allBars.length - 1].date,
    sourceDate: normalized.rows[normalized.rows.length - 1].date,
    quality: { invalid: normalized.invalid, duplicates: normalized.duplicates, partial: allBars.filter((b) => b.partial).length },
    note: '本地历史数据，不是实时行情；不复权。周/月/季/年以已有日线聚合，末根可能尚未结束；分钟按交易时段合成，缺根不补造。',
  };
  return sendJson(res, 200, out);
}

// ---------- /api/kline：K 线数据 ----------
// 日线：stock_data/{code}_{name}/日线/{code}_daily.csv（英文表头）
// 分钟：data/5min|1min/{prefix}_{code}.csv（中文表头，日期与时间分两列）
// minute5/{code}.parquet 是另一份副本，Node 端没有 parquet 解析器，只在报错里给出路径。
const MIN_HEAD = ['timestamps', 'open', 'high', 'low', 'close', 'volume', 'amount'];

function findMinuteFile(period, code) {
  const dir = path.join(DATA, period);
  let names;
  try { names = fs.readdirSync(dir); } catch (e) { return ''; }
  // 文件名三种：000001.csv / sz000001.csv / bj41696_sz000007.csv，按优先级取第一份
  const hit = [code + '.csv', 'sz' + code + '.csv', 'sh' + code + '.csv', 'bj' + code + '.csv']
    .find((n) => names.includes(n))
    || names.find((n) => n.endsWith('_' + code + '.csv'))
    || names.find((n) => n.endsWith(code + '.csv'));
  return hit ? path.join(dir, hit) : '';
}

// ---------- 自选股：按代码切片本地快照（指标 + 所属板块 + 自动选股命中）----------
// 自选清单只存在浏览器 localStorage，这里把这几只股票相关的本地产物拼成小包返回，
// 免得前端为了几行数据去下载 14MB 的 snapshot.js 和 3MB 的 block_members.json。
const WATCH_FIELDS = [
  'close', 'pre_close', 'pct_chg', 'amount', 'volume_ratio', 'turnover_rate',
  'turnover_rate_f', 'amt_ratio_20', 'pe_ttm', 'pb', 'total_mv', 'circ_mv',
  'MA5', 'MA10', 'MA20', 'MA60', 'DIF', 'DEA', 'MACD', 'K', 'D', 'J',
  'pos20', 'pos60', 'dev_ma20', 'chg5', 'chg20', 'five_score',
  'gs_zone', 'radar_bull', 'trend_pos', 'is_limit_up', 'is_limit_down',
  'sig_macd_gold', 'sig_macd_dead', 'sig_kdj_gold', 'sig_kdj_dead',
  'sig_ma_bull', 'sig_vol_surge', 'sig_high20', 'sig_low20',
  'sig_break_ma20', 'sig_break_ma60', 'sig_rsi_overbought', 'sig_rsi_oversold',
];

let BLOCK_OF = null;   // code → [板块名]
let BLOCK_META = null; // 板块名 → {pct,chg5,chg20,pos20,kind}
let AUTOSEL_HIT = { at: 0, cache: null };

function buildBlockIndex() {
  if (BLOCK_OF && BLOCK_META) return;
  const of = {};
  const meta = {};
  const blocks = (MEMBERS && MEMBERS.blocks) || {};
  Object.keys(blocks).forEach((name) => {
    const rows = blocks[name] || [];
    for (let i = 0; i < rows.length; i++) {
      const c = String(rows[i]);
      if (!of[c]) of[c] = [];
      of[c].push(name);
    }
  });
  ((SECTORS && SECTORS.items) || []).forEach((s) => {
    if (s && s.name) meta[s.name] = { pct: s.pct, chg5: s.chg5, chg20: s.chg20, pos20: s.pos20, kind: s.kind };
  });
  BLOCK_OF = of;
  BLOCK_META = meta;
}

// 当日自动选股命中（picks 优先于 watch），按文件 mtime 缓存
function autoselHit() {
  const file = path.join(ROOT, '..', 'autosel_results', 'latest.json');
  let st = null;
  try { st = fs.statSync(file); } catch (e) { return { date: '', map: {} }; }
  if (AUTOSEL_HIT.cache && AUTOSEL_HIT.at === st.mtimeMs) return AUTOSEL_HIT.cache;
  let data = null;
  try { data = JSON.parse(fs.readFileSync(file, 'utf8')); } catch (e) { data = null; }
  const map = {};
  const put = (rows, kind) => (rows || []).forEach((r) => {
    if (!r || !r.code) return;
    if (kind === 'watch' && map[r.code]) return;
    map[r.code] = { kind: kind, grade: r.grade || '', score: r.score == null ? null : r.score, sector: r.sector || '' };
  });
  if (data) { put(data.picks, 'pick'); put(data.watch, 'watch'); }
  const cache = { date: (data && data.trade_date) || '', map: map };
  AUTOSEL_HIT = { at: st.mtimeMs, cache: cache };
  return cache;
}

function handleWatch(q, res) {
  const codes = String(q.get('codes') || '').split(',')
    .map((s) => s.trim()).filter((c) => /^\d{6}$/.test(c)).slice(0, 300);
  if (!codes.length) return sendJson(res, 400, { ok: false, error: 'codes 不能为空' });
  buildBlockIndex();
  const auto = autoselHit();
  const items = codes.map((code) => {
    const v = SNAP_ROWS[code] || {};
    const keep = {};
    WATCH_FIELDS.forEach((k) => { if (v[k] !== undefined && v[k] !== null) keep[k] = v[k]; });
    const blocks = (BLOCK_OF[code] || []).map((name) => {
      const m = BLOCK_META[name] || {};
      return { name: name, pct: m.pct, chg5: m.chg5, chg20: m.chg20, pos20: m.pos20, kind: m.kind };
    }).sort((a, b) => Math.abs(b.chg20 || 0) - Math.abs(a.chg20 || 0));
    return { code: code, name: STOCK_NAMES[code] || '', v: keep, blocks: blocks.slice(0, 8), autosel: auto.map[code] || null };
  });
  sendJson(res, 200, { ok: true, date: SNAP_DATE, autosel_date: auto.date, items: items });
}

function handleKline(q, res) {
  const code = String(q.get('code') || '').trim();
  const period = String(q.get('period') || 'day');
  const isDay = period === 'day';
  if (!/^\d{6}$/.test(code)) return sendJson(res, 400, { ok: false, error: 'code 必须是 6 位数字' });
  if (!isDay && period !== '5min' && period !== '1min' && period !== '2min') {
    return sendJson(res, 400, { ok: false, error: 'period 只支持 day / 1min / 2min / 5min' });
  }

  const limit = isDay
    ? Math.min(Number(q.get('limit') || 250), 1000)
    : Math.min(Number(q.get('limit') || 1000), 5000);
  const stock = STOCKS.find((s) => s.code === code);
  const name = stock ? stock.name : '';

  if (isDay) {
    if (!stock) return sendJson(res, 404, { ok: false, error: '找不到股票 ' + code });
    const base = path.join(DATA, 'stock_data', code + '_' + stock.name, '日线');
    const cands = [code + '_daily.csv', 'daily.csv', 'daily.parquet'];
    const found = cands.map((f) => path.join(base, f)).find((f) => fs.existsSync(f));

    if (!found) {
      return sendJson(res, 200, { ok: false, error: '未找到数据文件', tried: cands, dir: base });
    }
    if (found.endsWith('.parquet')) {
      return sendJson(res, 200, { ok: false, error: '当前骨架只解析 csv，parquet 需接入解析器', file: found });
    }

    return fs.readFile(found, 'utf8', (err, txt) => {
      if (err) return sendJson(res, 500, { ok: false, error: err.message });
      const lines = txt.split(/\r?\n/).filter(Boolean);
      const head = lines[0].split(',');
      const rows = lines.slice(1).map((ln) => ln.split(',')).filter((r) => r.length >= 6);
      const tail = rows.slice(-limit);
      sendJson(res, 200, {
        ok: true, code, name, period,
        head, count: tail.length, rows: tail,
      });
    });
  }

  const file = findMinuteFile(period, code);
  if (!file) {
    const parquet = path.join(DATA, 'minute5', code + '.parquet');
    return sendJson(res, 200, {
      ok: false,
      error: '未找到分钟 CSV',
      tried: [path.join(DATA, period, code + '.csv'), path.join(DATA, period, '*_' + code + '.csv')],
      parquet: fs.existsSync(parquet) ? parquet : null,
    });
  }

  fs.readFile(file, 'utf8', (err, txt) => {
    if (err) return sendJson(res, 500, { ok: false, error: err.message });
    const lines = txt.split(/\r?\n/).filter(Boolean);
    const head = lines[0].replace(/^\uFEFF/, '').split(',').map((x) => x.trim());
    // 分钟 CSV 固定为：日期,时间,开盘,最高,最低,收盘,成交量,成交额
    if (head[0] !== '日期' || head[1] !== '时间' || head.length < 8) {
      return sendJson(res, 200, { ok: false, error: '分钟 CSV 表头不符合预期', head, file });
    }
    const rows = [];
    for (const ln of lines.slice(1)) {
      const c = ln.split(',');
      if (c.length < 8) continue;
      rows.push([c[0] + ' ' + c[1], c[2], c[3], c[4], c[5], c[6], c[7]]);
    }
    const tail = rows.slice(-limit);
    sendJson(res, 200, {
      ok: true, code, name, period, head: MIN_HEAD, count: tail.length, rows: tail,
      file: path.basename(file),
      first: tail.length ? tail[0][0] : '',
      last: tail.length ? tail[tail.length - 1][0] : '',
    });
  });
}

// ---------- 选股模块的公式引擎（与 /xuangu/ 共用同一服务） ----------
function loadFormula() {
  FORMULA = null;
  try {
    FORMULA = require(path.join(XUANGU, 'jrsds_formula.js'));
    console.log('formula engine loaded from xuangu');
  } catch (e) {
    console.log('formula 未加载: ' + e.message);
  }
}

function loadIndexSeries() {
  try {
    const loaded = SERIES_LIB.loadIndexSeries(XUANGU)
      || JSON.parse(fs.readFileSync(path.join(XUANGU, 'index_series.json'), 'utf8'));
    if (!loaded || !loaded.codes || !loaded.codes.length) throw new Error('index_series 结构不完整');
    INDEX_SERIES = loaded;
    console.log('index series loaded: ' + INDEX_SERIES.codes.length + ' x ' + INDEX_SERIES.n);
  } catch (e) {
    console.log('index_series 未加载（保留上一份）: ' + e.message);
  }
}

function loadMembers() {
  try {
    const loaded = JSON.parse(fs.readFileSync(path.join(XUANGU, 'block_members.json'), 'utf8'));
    if (!loaded || !loaded.blocks) throw new Error('block_members 结构不完整');
    BLOCK_OF = null;
    BLOCK_META = null;
    MEMBERS = loaded;
    console.log('block members loaded: ' + Object.keys(MEMBERS.blocks).length + ' blocks');
  } catch (e) {
    console.log('block_members 未加载（保留上一份）: ' + e.message);
  }
}

// ---------- 行业映射（区间统计的行业对比）：代码→申万L1行业名→801xxx ----------
let INDUSTRY_OF = {};
let SW_CODE_OF = {};

function latestFile(dir, prefix) {
  try {
    const hit = fs.readdirSync(dir).filter((n) => n.startsWith(prefix) && n.endsWith('.csv')).sort();
    return hit.length ? path.join(dir, hit[hit.length - 1]) : '';
  } catch (e) { return ''; }
}

function loadIndustryMap() {
  INDUSTRY_OF = {};
  SW_CODE_OF = {};
  const dir = path.join(DATA, 'industry_data');
  const mapFile = latestFile(dir, '股票所属行业_');
  const swFile = latestFile(dir, 'sw_industry_L1_');
  try {
    if (mapFile) {
      const lines = fs.readFileSync(mapFile, 'utf8').split(/\r?\n/);
      const head = lines[0].replace(/^\uFEFF/, '').split(',').map((x) => x.trim());
      const ci = head.indexOf('代码'), ni = head.indexOf('行业名称');
      if (ci >= 0 && ni >= 0) {
        for (const ln of lines.slice(1)) {
          const c = ln.split(',');
          if (c.length <= Math.max(ci, ni)) continue;
          const code = c[ci].trim(), name = c[ni].trim();
          if (/^\d{6}$/.test(code) && name) INDUSTRY_OF[code] = name;
        }
      }
    }
    if (swFile) {
      const lines = fs.readFileSync(swFile, 'utf8').split(/\r?\n/);
      const head = lines[0].replace(/^\uFEFF/, '').split(',').map((x) => x.trim());
      const ii = head.indexOf('index_code'), ni = head.indexOf('industry_name');
      if (ii >= 0 && ni >= 0) {
        for (const ln of lines.slice(1)) {
          const c = ln.split(',');
          if (c.length <= Math.max(ii, ni)) continue;
          const m = c[ii].trim().match(/^(\d{6})/);
          const name = c[ni].trim();
          if (m && name) SW_CODE_OF[name] = m[1];
        }
      }
    }
    console.log('industry map loaded: ' + Object.keys(INDUSTRY_OF).length + ' stocks, ' + Object.keys(SW_CODE_OF).length + ' L1 industries');
  } catch (e) {
    console.log('行业映射未加载: ' + e.message);
  }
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
    } catch (e) { /* 非法 JSON 按空公式处理 */ }
    if (!FORMULA) return sendJson(res, 503, { ok: false, error: '公式引擎未加载' });
    if (!SERIES) return sendJson(res, 503, { ok: false, error: '时序数据未加载（panel/series.bin 或 series.json）' });
    if (!expr.trim()) return sendJson(res, 400, { ok: false, error: '公式为空' });

    // asof：按选定日期截断序列（旧 series.json 没有日期轴，只能按最后一天算）
    const end = SERIES_LIB ? SERIES_LIB.resolveEnd(SERIES, date) : SERIES.n;
    if (end <= 0) {
      return sendJson(res, 200, {
        ok: false,
        error: '所选日期不在公式序列的交易日历内：' + date,
      });
    }

    const c = FORMULA.compile(expr);
    if (!c.ok) return sendJson(res, 200, { ok: false, error: c.error });

    const t0 = Date.now();
    const codes = [];
    for (let i = 0; i < SERIES.codes.length; i++) {
      try {
        if (FORMULA.evalStock(c.ast, SERIES, i, INDEX_SERIES, MEMBERS, end)) codes.push(SERIES.codes[i]);
      } catch (e) {
        return sendJson(res, 200, { ok: false, error: e.message });
      }
    }
    sendJson(res, 200, { ok: true, count: codes.length, codes, ms: Date.now() - t0, date: date || null });
  });
}

// ---------- 选股模块的股票列表（服务端 JSON，落盘在 jrsds_xuangu/lists） ----------
const LISTS_DIR = path.join(XUANGU, 'lists');
const LISTS_TRASH = path.join(LISTS_DIR, '_deleted');

function safeListName(name) {
  const s = String(name || '').trim();
  if (!s || s.length > 40) return null;
  if (!/^[\u4e00-\u9fa5A-Za-z0-9_-]+$/.test(s)) return null;
  return s;
}

function readLists() {
  let files = [];
  try { files = fs.readdirSync(LISTS_DIR).filter((f) => f.endsWith('.json')).sort(); }
  catch (e) { return []; }
  const out = [];
  for (const f of files) {
    try {
      const d = JSON.parse(fs.readFileSync(path.join(LISTS_DIR, f), 'utf8'));
      out.push({
        name: d.name || f.replace(/\.json$/, ''),
        createdAt: d.createdAt || null,
        updatedAt: d.updatedAt || null,
        count: Array.isArray(d.items) ? d.items.length : 0,
        items: Array.isArray(d.items) ? d.items : [],
      });
    } catch (e) { /* 坏文件跳过，不影响其它列表 */ }
  }
  return out;
}

// 列表删除走「移到 _deleted」，不真删数据
function trashListFile(file, name) {
  fs.mkdirSync(LISTS_TRASH, { recursive: true });
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  fs.renameSync(file, path.join(LISTS_TRASH, name + '.' + stamp + '.json'));
}

function handleLists(req, res) {
  if (req.method === 'GET') return sendJson(res, 200, { ok: true, dir: LISTS_DIR, lists: readLists() });
  if (req.method !== 'POST') return sendJson(res, 405, { ok: false, error: 'GET 或 POST' });

  let body = '';
  req.on('data', (c) => { body += c; if (body.length > 4e6) req.destroy(); });
  req.on('end', () => {
    try {
      const q = JSON.parse(body || '{}');
      const op = String(q.op || 'save');
      const name = safeListName(q.name);
      if (!name) return sendJson(res, 400, { ok: false, error: '列表名只能含中文/字母/数字/下划线/短横线，长度 1~40' });

      const file = path.join(LISTS_DIR, name + '.json');

      if (op === 'delete') {
        if (!fs.existsSync(file)) return sendJson(res, 404, { ok: false, error: '列表不存在：' + name });
        trashListFile(file, name);
        return sendJson(res, 200, { ok: true, deleted: name, lists: readLists() });
      }
      if (op !== 'save') return sendJson(res, 400, { ok: false, error: '未知操作：' + op });

      const items = Array.isArray(q.items) ? q.items : [];
      const seen = Object.create(null);
      const clean = [];
      for (const it of items) {
        const code = String((it && it.code) || '').trim();
        if (!/^\d{6}$/.test(code) || seen[code]) continue;
        seen[code] = 1;
        clean.push({ code: code, name: String((it && it.name) || ''), at: Number(it && it.at) || Date.now() });
      }

      let old = null;
      try { if (fs.existsSync(file)) old = JSON.parse(fs.readFileSync(file, 'utf8')); } catch (e) { old = null; }

      const payload = {
        name: name,
        createdAt: (old && old.createdAt) || new Date().toISOString(),
        updatedAt: new Date().toISOString(),
        items: clean,
      };
      fs.mkdirSync(LISTS_DIR, { recursive: true });
      fs.writeFileSync(file, JSON.stringify(payload, null, 2), 'utf8');
      return sendJson(res, 200, { ok: true, list: payload, lists: readLists() });
    } catch (e) {
      return sendJson(res, 400, { ok: false, error: e.message });
    }
  });
}

// ---------- /api/rangestat：区间统计（右键拖选 / 手动起止日期） ----------
// 口径：涨跌幅=(末收-首收)/首收；振幅=(最高-最低)/首收；均价=成交额/成交量；
// 换手=Σ(日成交量/当日流通股本)；阳/阴/平按收盘与开盘比较。不复权，本地历史数据。
const INDEX_NAMES = { '000001': '上证指数', '000300': '沪深300', '000905': '中证500', '000852': '中证1000', '399001': '深证成指', '399006': '创业板指' };

function readFloatShares(code, name) {
  const file = path.join(DATA, 'stock_data', code + '_' + name, '日线', code + '_daily_indicators.csv');
  if (!fs.existsSync(file)) return null;
  const lines = fs.readFileSync(file, 'utf8').split(/\r?\n/);
  const head = lines[0].replace(/^\uFEFF/, '').split(',').map((x) => x.trim());
  const di = head.indexOf('trade_date'), fi = head.indexOf('float_share');
  if (di < 0 || fi < 0) return null;
  const map = {};
  for (const ln of lines.slice(1)) {
    const c = ln.split(',');
    if (c.length <= Math.max(di, fi)) continue;
    const d = c[di].trim(), f = Number(c[fi]);
    if (/^\d{8}$/.test(d) && Number.isFinite(f) && f > 0) map[d] = f;
  }
  return map;
}

function normDate(d) {
  const s = String(d || '').replace(/\//g, '-');
  return /^\d{8}$/.test(s) ? s.slice(0, 4) + '-' + s.slice(4, 6) + '-' + s.slice(6, 8) : s.slice(0, 10);
}

// ---------- 陆股通季度口径（B3 区间统计资金扩展，与 northsel.py 同源） ----------
// 个股持股 2024-08-18 起改季度披露，仅最近两季快照可算持股差分；
// 净买入额=差分×季度VWAP（推断口径，官方日频净买额已断供）。区间与最新披露季度不重叠则不提供。
const NB_ROOT = path.join(DATA, 'northbound');

function readNorthboundQuarter(code, from, to, dailyRows) {
  let files;
  try {
    files = fs.readdirSync(NB_ROOT).filter((f) => /^holdings_\d{8}\.csv$/.test(f)).sort().reverse();
  } catch (e) { return null; }
  if (files.length < 2) return null;
  const nowD = files[0].slice(9, 17);
  const y = Number(nowD.slice(0, 4)), m = Number(nowD.slice(4, 6));
  const q = Math.floor((m - 1) / 3) + 1;
  const qStart = y + '-' + String((q - 1) * 3 + 1).padStart(2, '0') + '-01';
  const qEnd = nowD.slice(0, 4) + '-' + nowD.slice(4, 6) + '-' + nowD.slice(6, 8);
  const label = y + 'Q' + q;
  if (to < qStart || from > qEnd) {
    return { overlap: false, quarter: label, q_start: qStart, q_end: qEnd,
      reason: '区间不在最新披露季度（' + qStart + ' ~ ' + qEnd + '）内，陆股通仅季度口径' };
  }
  function pick(file) {
    const lines = fs.readFileSync(path.join(NB_ROOT, file), 'utf8').split(/\r?\n/);
    const head = lines[0].replace(/^\uFEFF/, '').split(',');
    const ci = head.indexOf('code'), vi = head.indexOf('vol'), ri = head.indexOf('ratio');
    if (ci < 0 || vi < 0 || ri < 0) return { vol: 0, ratio: 0 };
    for (const ln of lines.slice(1)) {
      const c = ln.split(',');
      if (c.length <= Math.max(ci, vi, ri)) continue;
      if (c[ci].trim() === code) return { vol: Number(c[vi]) || 0, ratio: Number(c[ri]) || 0 };
    }
    return { vol: 0, ratio: 0 };
  }
  let now, prev;
  try { now = pick(files[0]); prev = pick(files[1]); } catch (e) { return null; }
  const delta = now.vol - prev.vol;
  let qv = 0, qa = 0;
  dailyRows.forEach((r) => { if (r.date >= qStart && r.date <= qEnd) { qv += r.v || 0; qa += r.a || 0; } });
  const vwap = qv > 0 ? qa / qv : null;
  const netbuy = vwap != null ? delta * vwap : null;
  return {
    overlap: true, quarter: label, q_start: qStart, q_end: qEnd,
    vol_prev: prev.vol, vol_now: now.vol, delta,
    ratio_prev: prev.ratio, ratio_now: now.ratio,
    vwap, netbuy, netbuy_yi: netbuy != null ? netbuy / 1e8 : null,
    note: '季度口径（推断）：' + label + ' 全季持股差分×季度VWAP，非区间精确值，含送转/增发导致的持股变动。官方每日净买额 2024-08-18 起断供。',
  };
}

function handleRangeStat(q, res) {
  const code = String(q.get('code') || '').trim();
  if (!/^\d{6}$/.test(code)) return sendJson(res, 400, { ok: false, error: 'code 必须是 6 位数字' });
  const from = normDate(q.get('from')), to = normDate(q.get('to'));
  if (!/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(to)) {
    return sendJson(res, 400, { ok: false, error: 'from/to 必须是日期' });
  }
  if (from > to) return sendJson(res, 400, { ok: false, error: 'from 不能晚于 to' });
  const d = readDaily(code);
  if (!d) return sendJson(res, 404, { ok: false, error: '找不到 ' + code + ' 的日线数据' });
  const rows = d.rows.filter((r) => r.date >= from && r.date <= to);
  if (!rows.length) return sendJson(res, 404, { ok: false, error: '该区间没有K线' });

  const first = rows[0], last = rows[rows.length - 1];
  let high = -Infinity, low = Infinity, vol = 0, amt = 0, up = 0, down = 0, flat = 0;
  rows.forEach((r) => {
    if (r.h > high) high = r.h;
    if (r.l < low) low = r.l;
    vol += r.v || 0;
    amt += r.a || 0;
    if (r.c > r.o) up++; else if (r.c < r.o) down++; else flat++;
  });
  const startPrice = first.c, endPrice = last.c;
  const change = endPrice - startPrice;
  const pct = startPrice > 0 ? change / startPrice * 100 : null;
  const amplitude = startPrice > 0 ? (high - low) / startPrice * 100 : null;
  const avgPrice = vol > 0 ? amt / vol : null;

  // 换手：逐日 成交量/流通股本（float_share 单位万股），缺指标文件则为 null
  const fmap = readFloatShares(code, d.stock.name);
  let turnover = null, turnoverDays = 0;
  if (fmap) {
    let sum = 0;
    rows.forEach((r) => {
      const f = fmap[r.date.replace(/-/g, '')];
      if (f) { sum += (r.v || 0) / (f * 1e4) * 100; turnoverDays++; }
    });
    if (turnoverDays) turnover = sum;
  }

  // 大盘对比：面板指数序列与 SERIES.dates 同一交易日历
  const indexCode = String(q.get('index') || '000001');
  let index = null;
  if (SERIES && SERIES.dates && INDEX_SERIES && INDEX_SERIES.data && INDEX_SERIES.data[indexCode]) {
    const dates = SERIES.dates, ic = INDEX_SERIES.data[indexCode].c;
    let si = -1, ei = -1;
    for (let i = 0; i < dates.length; i++) { if (dates[i] >= from) { si = i; break; } }
    for (let i = dates.length - 1; i >= 0; i--) { if (dates[i] <= to) { ei = i; break; } }
    if (si >= 0 && ei >= si && ic[si] > 0) {
      index = { code: indexCode, name: INDEX_NAMES[indexCode] || indexCode, from: dates[si], to: dates[ei], pct: (ic[ei] / ic[si] - 1) * 100 };
    }
  }

  // 行业对比：申万L1行业指数日线（trade_date,close）
  let industry = null;
  const indName = INDUSTRY_OF[code];
  if (indName && SW_CODE_OF[indName]) {
    const swCode = SW_CODE_OF[indName];
    const file = path.join(DATA, 'industry_data', 'sw_industry', swCode + '_daily.csv');
    if (fs.existsSync(file)) {
      const lines = fs.readFileSync(file, 'utf8').split(/\r?\n/);
      const pts = [];
      for (const ln of lines.slice(1)) {
        const c = ln.split(',');
        if (c.length < 2) continue;
        const td = c[0].trim(), cl = Number(c[1]);
        if (!/^\d{8}$/.test(td) || !Number.isFinite(cl) || cl <= 0) continue;
        const date = td.slice(0, 4) + '-' + td.slice(4, 6) + '-' + td.slice(6, 8);
        if (date >= from && date <= to) pts.push({ date, c: cl });
      }
      if (pts.length && pts[0].c > 0) {
        industry = { name: indName, code: swCode, from: pts[0].date, to: pts[pts.length - 1].date, pct: (pts[pts.length - 1].c / pts[0].c - 1) * 100 };
      }
    }
  }

  sendJson(res, 200, {
    ok: true, code, name: d.stock.name, from: first.date, to: last.date, days: rows.length,
    startPrice, endPrice, high, low, avgPrice, change, pct, amplitude,
    volume: vol, hands: vol / 100, amount: amt, turnover, turnoverDays,
    upDays: up, downDays: down, flatDays: flat,
    index, industry,
    northbound: readNorthboundQuarter(code, from, to, d.rows),
    note: '口径：涨跌幅=(末收-首收)/首收；振幅=(最高-最低)/首收；均价=成交额/成交量；换手=Σ日成交量/当日流通股本；阳/阴/平按收盘与开盘比较。本地历史数据，不复权。',
  });
}

// ---------- 首轮载入 + 运行中重载 ----------
// 载入顺序有依赖：series 要先于 index_series（后者复用 SERIES_LIB），
// snapshot 提供 STOCK_NAMES（/api/limitup、/api/min/symbols 靠它取名字）。
function loadAll() {
  loadSectors();
  loadStocks();
  loadSeries();
  loadSnapshot();
  loadFormula();
  loadIndexSeries();
  loadMembers();
  loadIndustryMap();
  LIMIT_CACHE = { at: 0, data: null };
  Object.keys(MIN_SYMBOL_CACHE).forEach((k) => { delete MIN_SYMBOL_CACHE[k]; });
  return dataState();
}

// 各份产物的数据日期：/api/meta 直接带出去，哪份旧了一眼就能看出来
function dataState() {
  const sd = (SERIES && SERIES.dates) || [];
  return {
    sectors: SECTORS ? SECTORS.date : null,
    snapshot: SNAP_DATE || null,
    series: sd.length ? sd[sd.length - 1] : null,
    seriesBuiltAt: (SERIES && SERIES.builtAt) || null,
    stocks: STOCKS.length,
  };
}

let RELOADING = false;
let RELOAD_RETRY_TIMER = null;
let RELOAD_RETRY_LEFT = 0;

function reloadAll(why) {
  if (RELOADING) return null;
  RELOADING = true;
  const t0 = Date.now();
  try {
    const st = loadAll();
    console.log('[reload] ' + (why || 'manual') + ' ' + (Date.now() - t0) + 'ms ' + JSON.stringify(st));
    // 每日更新正在重写产物时可能读到半写文件：关键数据缺失就隔 8 秒重试（最多 5 次）
    const missing = !st.sectors || !st.snapshot || !st.series;
    if (missing) {
      if (!RELOAD_RETRY_TIMER && RELOAD_RETRY_LEFT <= 0) RELOAD_RETRY_LEFT = 5;
      if (RELOAD_RETRY_LEFT > 0) scheduleReloadRetry(why);
    } else {
      RELOAD_RETRY_LEFT = 0;
    }
    return st;
  } finally {
    RELOADING = false;
  }
}

function scheduleReloadRetry(why) {
  if (RELOAD_RETRY_TIMER) return;
  RELOAD_RETRY_LEFT -= 1;
  RELOAD_RETRY_TIMER = setTimeout(() => {
    RELOAD_RETRY_TIMER = null;
    const st = reloadAll('retry-' + (why || 'manual'));
    console.log('[reload] retry 剩余 ' + RELOAD_RETRY_LEFT + '  ' + JSON.stringify(st || {}));
  }, 8000);
}

loadAll();
loadJob();
setInterval(jobTick, 20000);
// 启动时若产物正在重建（半写），10 秒后再载入一次
setTimeout(() => {
  const st = dataState();
  if (!st.sectors || !st.snapshot || !st.series) {
    RELOAD_RETRY_LEFT = 5;
    reloadAll('boot-check');
  }
}, 10000);

// 产物一变就重载：每天收盘后重建的 sectors.js / snapshot.js / series.bin 不必再重启 node
// 只重载「变化的那几份」：整包 reloadAll 会同步读 108MB 的 series.bin，
// 每日更新期间反复触发会把事件循环堵住，页面的脚本请求迟迟不返回，
// 选股页就会停在「命中 0 只 + 左侧指标空白」的静态骨架上。
const WATCH_FILES = ['sectors.js', 'snapshot.js', 'series.bin', 'series_meta.json',
  'index_series.json', 'block_members.json'];
let WATCH_TIMER = null;
const WATCH_PENDING = new Set();

function reloadChanged(names) {
  const t0 = Date.now();
  const want = (f) => names.indexOf(f) >= 0;
  if (want('sectors.js')) loadSectors();
  if (want('snapshot.js')) loadSnapshot();
  if (want('series.bin') || want('series_meta.json')) loadSeries();
  if (want('index_series.json')) loadIndexSeries();
  if (want('block_members.json')) loadMembers();
  if (want('snapshot.js') || want('series.bin') || want('series_meta.json')) {
    LIMIT_CACHE = { at: 0, data: null };
    Object.keys(MIN_SYMBOL_CACHE).forEach((k) => { delete MIN_SYMBOL_CACHE[k]; });
  }
  const st = dataState();
  console.log('[reload] watch:' + names.join(',') + ' ' + (Date.now() - t0) + 'ms ' + JSON.stringify(st));
  const missing = !st.sectors || !st.snapshot || !st.series;
  if (missing) {
    if (!RELOAD_RETRY_TIMER && RELOAD_RETRY_LEFT <= 0) RELOAD_RETRY_LEFT = 5;
    if (RELOAD_RETRY_LEFT > 0) scheduleReloadRetry('watch:' + names.join(','));
  } else {
    RELOAD_RETRY_LEFT = 0;
  }
  return st;
}

try {
  fs.watch(XUANGU, (ev, name) => {
    if (!name || WATCH_FILES.indexOf(String(name)) < 0) return;
    WATCH_PENDING.add(String(name));
    if (WATCH_TIMER) clearTimeout(WATCH_TIMER);
    WATCH_TIMER = setTimeout(() => {
      WATCH_TIMER = null;
      const names = Array.from(WATCH_PENDING);
      WATCH_PENDING.clear();
      reloadChanged(names);
    }, 3000);
  });
  console.log('watch: ' + XUANGU + ' → ' + WATCH_FILES.join(' / '));
} catch (e) {
  console.log('fs.watch 未启用（只能用 /api/reload）: ' + e.message);
}

// ---------- 路由 ----------
const server = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://127.0.0.1');
  const p = decodeURIComponent(u.pathname);

  if (p === '/api/reload') {
    if (req.method !== 'POST') return sendJson(res, 405, { ok: false, error: 'POST only' });
    const st = reloadAll('http');
    if (!st) return sendJson(res, 409, { ok: false, error: '正在重载，稍后再试' });
    return sendJson(res, 200, { ok: true, data: st });
  }
  if (p === '/api/meta') {
    return pyProbe().then(function (py) {
      sendJson(res, 200, {
        ok: true,
        sectors: SECTORS ? { count: SECTORS.items.length, date: SECTORS.date } : null,
        stocks: STOCKS.length,
        series: SERIES ? { stocks: SERIES.codes.length, days: SERIES.n } : null,
        data: dataState(),
        formula: !!FORMULA,
        py: { ok: py.ok, tools: py.ok ? pyTools(py.info) : [], info: py.info },
      });
    }, function () {
      sendJson(res, 200, {
        ok: true,
        sectors: SECTORS ? { count: SECTORS.items.length, date: SECTORS.date } : null,
        stocks: STOCKS.length,
        series: SERIES ? { stocks: SERIES.codes.length, days: SERIES.n } : null,
        data: dataState(),
        formula: !!FORMULA,
        py: { ok: false, tools: [], info: null },
      });
    });
  }
  if (p === '/api/watch') return handleWatch(u.searchParams, res);
  if (p === '/api/sectors') return handleSectors(u.searchParams, res);
  if (p === '/api/limitup') {
    const d = calcLimitPools();
    if (!d) return sendJson(res, 503, { ok: false, error: 'series.json 未加载' });
    return sendJson(res, 200, { ok: true, ...d });
  }
  if (p === '/api/kline') return handleKline(u.searchParams, res);
  if (p === '/api/min/symbols') return handleMinSymbols(u.searchParams, res);
  if (p === '/api/chart/symbols') return sendJson(res, 200, { ok: true, symbols: STOCKS });
  if (p === '/api/rangestat') {
    try { return handleRangeStat(u.searchParams, res); }
    catch (e) { return sendJson(res, 500, { ok: false, error: '区间统计失败：' + e.message }); }
  }
  if (p === '/api/chart') {
    try { return handleChart(u.searchParams, res); }
    catch (e) { return sendJson(res, 500, { ok: false, error: '读取K线失败：' + e.message }); }
  }
  if (p === '/api/lists') return handleLists(req, res);
  // 历史截面与板块按日回算：走 Python 面板切片（pyapi）
  if (p === '/api/snapshot' || p === '/api/snapshot/meta' || p === '/api/sector-snapshot') {
    return proxyPy(req, res, p + (u.search || ''));
  }
  if (p === '/api/formula') {
    if (req.method !== 'POST') return sendJson(res, 405, { ok: false, error: 'POST only' });
    return handleFormula(req, res);
  }
  if (p === '/api/run') {
    if (req.method !== 'POST') return sendJson(res, 405, { ok: false, error: 'POST only' });
    return handleRun(req, res);
  }

  // 其余选股与行情 API：统一挂在 /py 下
  if (p === '/py' || p.startsWith('/py/')) {
    const sub = p.slice(3) || '/';
    return proxyPy(req, res, sub + (u.search || ''));
  }

  // 每日更新定时任务：读写配置 / 立即运行 / 查看日志
  if (p === '/api/job') {
    if (req.method === 'GET') return sendJson(res, 200, jobState());
    if (req.method !== 'POST') return sendJson(res, 405, { ok: false, error: 'GET 或 POST' });
    let jbody = '';
    req.on('data', (c) => { jbody += c; if (jbody.length > 1e5) req.destroy(); });
    req.on('end', () => {
      let q = {};
      try { q = JSON.parse(jbody || '{}') || {}; } catch (e) { return sendJson(res, 400, { ok: false, error: 'bad json' }); }
      const op = String(q.op || 'save');

      if (op === 'run') {
        const r = jobRun('手动触发');
        if (!r.ok) return sendJson(res, 409, r);
        return sendJson(res, 200, jobState());
      }
      if (op !== 'save') return sendJson(res, 400, { ok: false, error: '未知操作：' + op });

      if (typeof q.enabled === 'boolean') JOB.enabled = q.enabled;
      if (q.time !== undefined) {
        const t = String(q.time).trim();
        if (!jTimeOk(t)) return sendJson(res, 400, { ok: false, error: '时间格式必须是 HH:MM（00:00~23:59）' });
        JOB.time = t;
      }
      saveJob();
      console.log('[job] 配置已保存：' + (JOB.enabled ? '每日 ' + JOB.time : '未启用'));
      return sendJson(res, 200, jobState());
    });
    return;
  }

  // 策略服务（pyapi）状态与手动启停：GET 查询 / POST {op:'save'|'start'|'stop'|'restart'}
  if (p === '/api/pyapi') {
    if (req.method === 'GET') {
      return pyapiState().then(function (st) { sendJson(res, 200, st); },
        function () { sendJson(res, 500, { ok: false, error: '状态查询失败' }); });
    }
    if (req.method !== 'POST') return sendJson(res, 405, { ok: false, error: 'GET 或 POST' });
    let pbody = '';
    req.on('data', (c) => { pbody += c; if (pbody.length > 2e4) req.destroy(); });
    req.on('end', () => {
      let q = {};
      try { q = JSON.parse(pbody || '{}') || {}; } catch (e) { return sendJson(res, 400, { ok: false, error: 'bad json' }); }
      // 方便命令行/脚本直接调：也可以用查询参数，如 POST /api/pyapi?op=stop
      if (q.op === undefined && u.searchParams.get('op')) q.op = u.searchParams.get('op');
      if (q.autostart === undefined && u.searchParams.has('autostart')) {
        q.autostart = u.searchParams.get('autostart') === 'true';
      }
      const pop = String(q.op || 'save');
      const done = (msg) => pyapiState().then(function (st) { sendJson(res, 200, Object.assign(st, { message: msg })); });

      if (pop === 'save') {
        if (typeof q.autostart === 'boolean') { PYS.autostart = q.autostart; savePyState(); }
        console.log('[pyapi] 自动拉起已' + (PYS.autostart ? '开启' : '关闭'));
        return done('已保存：自动拉起' + (PYS.autostart ? '已开启' : '已关闭'));
      }
      if (pop === 'start') {
        PYS.autostart = true; savePyState();
        return pyPortAlive().then(function (alive) {
          if (alive) return done('已经在运行');
          PY_FAILS = 0; PY_SPAWN_AT = 0;
          return pyStart('手动启动').then(function (r) {
            return done(r.ok ? '已启动 pid=' + r.pid : r.error);
          });
        });
      }
      if (pop === 'stop') {
        // 停止的同时关闭自动拉起，否则 30 秒后又被拉起来（这正是用户抱怨的点）
        PYS.autostart = false; savePyState();
        return pyStop('手动停止').then(function (r) { return done(r.message); });
      }
      if (pop === 'restart') {
        return pyStop('手动重启').then(function () {
          PY_FAILS = 0; PY_SPAWN_AT = 0;
          return pyStart('手动重启').then(function (r) {
            return done(r.ok ? '已重启 pid=' + r.pid : r.error);
          });
        });
      }
      return sendJson(res, 400, { ok: false, error: '未知操作：' + pop });
    });
    return;
  }

  // 选股模块整体挂到 /xuangu/
  if (p.startsWith('/xuangu/')) {
    const rel = p.slice('/xuangu/'.length) || 'index.html';
    const file = path.join(XUANGU, rel);
    if (!file.startsWith(XUANGU)) { res.writeHead(403).end('forbidden'); return; }
    return serveFile(req, res, file);
  }

  const file = path.join(ROOT, p === '/' ? 'index.html' : p);
  if (!file.startsWith(ROOT)) { res.writeHead(403).end('forbidden'); return; }
  serveFile(req, res, file);
});

// 端口被占用时给出可操作的提示，而不是甩出一屏 node 堆栈。
server.on('error', (err) => {
  if (err && err.code === 'EADDRINUSE') {
    console.error('');
    console.error('端口 ' + PORT + ' 已被占用：门户可能已经在运行。');
    console.error('  直接打开  http://127.0.0.1:' + PORT);
    console.error('  如需重启，先结束占用该端口的进程：');
    console.error('    netstat -ano | findstr :' + PORT);
    process.exit(1);
  }
  console.error(err && err.stack ? err.stack : err);
  process.exit(1);
});

// ---------- pyapi 守护 + 手动启停 ----------
// 默认行为：门户每 30 秒端口探活 127.0.0.1:5100，挂了就在后台静默拉起（无窗口）。
// 「拉不拉」由用户决定：配置落盘 fupan/_pyapi.json 的 autostart，为 false 时门户绝不自动拉起；
// 页面上「运维 → 服务控制」可以随时手动启动 / 停止 / 重启。
// 环境变量 FUPAN_NO_AUTOPY=1 可临时强制关闭自动拉起。
//
// 【坑】不要给 python.exe 的子进程加 detached: true：Windows 下 detached 会新建一个独立控制台
//   （窗口标题就是 python.exe 全路径、stdio 被丢弃所以一片全黑）。用户关掉它 = 杀掉 pyapi，
//   30 秒后探活失败又拉起，形成「窗口关了又开」的死循环。所以这里优先用 pythonw.exe
//   （GUI 子系统，不建控制台）配合 detached 独立存活；没有 pythonw 时退回 python.exe +
//   windowsHide + 非 detached（libuv 走 CREATE_NO_WINDOW，同样无窗口）。
const PY_AUTOSTART_ENV = String(process.env.FUPAN_NO_AUTOPY || '') !== '1';
const PY_STATE_FILE = path.join(ROOT, '_pyapi.json');
const PY_OFF_FLAG = path.join(ROOT, '_pyapi.off');   // 标记文件：给 启动复盘平台.bat 判断要不要起 pyapi
const PY_RETRY_MS = 60000;           // 自动拉起重试间隔（正常情况）
const PY_BACKOFF_MS = 5 * 60 * 1000; // 连续 3 次拉不起来就歇 5 分钟
let PY_SPAWN_AT = 0;
let PY_SPAWNING = false;
let PY_STOPPING = false;
let PY_FAILS = 0;

// pyapi 配置 + 运行状态（页面「服务控制」展示用）
const PYS = {
  autostart: true, pid: 0,
  lastStart: null, lastStop: null, lastExit: null, lastAction: '',
};

function pyStamp(d) {
  const z = (n) => (n < 10 ? '0' : '') + n;
  return d.getFullYear() + '-' + z(d.getMonth() + 1) + '-' + z(d.getDate()) + ' ' +
    z(d.getHours()) + ':' + z(d.getMinutes()) + ':' + z(d.getSeconds());
}

// 同步写/删标记文件，供 bat 在启动前判断「用户是否已关闭自动拉起」
function pyWriteOffFlag() {
  try {
    if (PYS.autostart) { if (fs.existsSync(PY_OFF_FLAG)) fs.unlinkSync(PY_OFF_FLAG); }
    else fs.writeFileSync(PY_OFF_FLAG, 'autostart=false\n', 'utf8');
  } catch (e) { /* 标记文件失败不影响主逻辑 */ }
}

function loadPyState() {
  try {
    const d = JSON.parse(fs.readFileSync(PY_STATE_FILE, 'utf8'));
    if (d && typeof d.autostart === 'boolean') PYS.autostart = d.autostart;
  } catch (e) { /* 首次没有配置文件：默认自动拉起，保证开机即可用 */ }
  pyWriteOffFlag();
  console.log('[pyapi] 自动拉起：' + (PYS.autostart ? '开' : '关') +
    (PY_AUTOSTART_ENV ? '' : '（已被环境变量 FUPAN_NO_AUTOPY=1 强制关闭）'));
}

function savePyState() {
  try { fs.writeFileSync(PY_STATE_FILE, JSON.stringify({ autostart: PYS.autostart }, null, 2), 'utf8'); }
  catch (e) { console.log('[pyapi] 配置保存失败：' + e.message); }
  pyWriteOffFlag();
}

// 端口级探活：只看 5100 在不在监听，毫秒级返回。
// 不用 /health 作为「要不要拉起」的判据：/health 里带 MySQL 探活，实测要 9~10 秒，
// 一旦偶发超过 timeout，ensurePy 会误判 pyapi 已死而重复拉起（新进程 bind 失败退出，
// 又是一轮）——这也是「窗口反复出现」的诱因之一。
function pyPortAlive() {
  return new Promise(function (resolve) {
    let done = false;
    const sock = net.connect({ host: PY_URL.hostname, port: PY_URL.port || 80 });
    const fin = (ok) => {
      if (done) return;
      done = true;
      try { sock.destroy(); } catch (e) { /* ignore */ }
      resolve(ok);
    };
    sock.setTimeout(3000, () => fin(false));
    sock.once('connect', () => fin(true));
    sock.once('error', () => fin(false));
  });
}

// 启动目标：Windows 上优先 pythonw.exe（GUI 子系统，不建控制台，可安 detached 存活）
function pySpawnTarget() {
  const pyw = process.platform === 'win32' && /python\.exe$/i.test(PY_BIN)
    ? PY_BIN.replace(/python\.exe$/i, 'pythonw.exe')
    : '';
  let useW = false;
  try { useW = !!pyw && fs.existsSync(pyw); } catch (e) { useW = false; }
  return { bin: useW ? pyw : PY_BIN, useW: useW };
}

// 拉起 pyapi（后台无窗口）。成功只代表「进程已成功创建」，端口就绪由 20 秒后的复查确认。
function pyStart(reason) {
  return new Promise(function (resolve) {
    const t = pySpawnTarget();
    let cp;
    try {
      cp = spawn(t.bin, ['-m', 'pyapi', '--port', String(PY_URL.port || 5100)], {
        // 注意：pyapi 包在 fupan_platform 下，-m 必须在 fupan_platform 里执行
        cwd: path.resolve(ROOT, '..'),
        env: process.env,
        windowsHide: true,
        detached: t.useW,   // 只有 pythonw 可以安全 detached，否则会弹出一个关不掉的黑窗口
        stdio: 'ignore',
      });
    } catch (e) {
      PY_FAILS++;
      console.log('[pyapi] 拉起失败：' + e.message);
      return resolve({ ok: false, error: '拉起失败：' + e.message });
    }
    cp.unref();
    PY_SPAWN_AT = Date.now();
    PYS.pid = cp.pid || 0;
    PYS.lastStart = pyStamp(new Date());
    PYS.lastAction = reason || '手动启动';
    cp.on('exit', function (code, sig) {
      PYS.lastExit = pyStamp(new Date()) + ' · code ' + code + (sig ? ' / ' + sig : '');
      if (PYS.pid === cp.pid) PYS.pid = 0;
      console.log('[pyapi] 进程已退出 code=' + code);
    });
    console.log('[pyapi] ' + PYS.lastAction + ' → 已拉起 pid=' + cp.pid +
      '（' + (t.useW ? 'pythonw，无窗口' : 'python，无窗口') + '）');
    // 20 秒后复查：还没监听端口就累计失败次数，连续 3 次后休 5 分钟
    setTimeout(function () {
      PY_SPAWNING = false;
      pyPortAlive().then(function (alive) {
        if (alive) { PY_FAILS = 0; return; }
        PY_FAILS++;
        if (PY_FAILS >= 3) {
          console.log('[pyapi] 连续 ' + PY_FAILS + ' 次拉起失败，5 分钟内不再尝试。' +
            '可手动排查：.venv\\Scripts\\python.exe -m pyapi --port ' + (PY_URL.port || 5100));
        }
      });
    }, 20000);
    resolve({ ok: true, pid: cp.pid });
  });
}

// 轮询等待端口释放，最多等 ms 毫秒
function pyWaitDown(ms) {
  const t0 = Date.now();
  return new Promise(function (resolve) {
    (function step() {
      pyPortAlive().then(function (alive) {
        if (!alive) return resolve(true);
        if (Date.now() - t0 >= ms) return resolve(false);
        setTimeout(step, 250);
      });
    })();
  });
}

// 让 pyapi 自己优雅退出（pyapi 的 POST /shutdown）；老版本没有这个接口会返回 false
function pyRequestShutdown() {
  return new Promise(function (resolve) {
    const req = http.request({
      host: PY_URL.hostname, port: PY_URL.port || 80,
      path: '/shutdown', method: 'POST', timeout: 3000,
    }, function (r) {
      r.on('data', function () { /* 丢弃 */ });
      r.on('end', function () { resolve(r.statusCode === 200); });
    });
    req.on('error', function () { resolve(false); });
    req.on('timeout', function () { req.destroy(new Error('timeout')); });
    req.end();
  });
}

// 兜底：按端口找 PID 强杀（仅 Windows）
function pyKillByPort() {
  return new Promise(function (resolve) {
    if (process.platform !== 'win32') return resolve(0);
    const port = String(PY_URL.port || 5100);
    exec('netstat -ano -p tcp', { windowsHide: true }, function (err, out) {
      if (err) return resolve(0);
      let pid = 0;
      String(out).split(/\r?\n/).forEach(function (ln) {
        if (ln.indexOf(':' + port) < 0 || ln.indexOf('LISTENING') < 0) return;
        const m = ln.trim().split(/\s+/);
        const v = Number(m[m.length - 1]);
        if (v > 0) pid = v;
      });
      if (!pid) return resolve(0);
      exec('taskkill /F /PID ' + pid, { windowsHide: true }, function () { resolve(pid); });
    });
  });
}

// 停止 pyapi：先请求优雅退出，不行再按端口强杀
function pyStop(reason) {
  if (PY_STOPPING) return Promise.resolve({ ok: false, error: '正在停止中，请稍候' });
  const tag = reason || '手动停止';
  PY_STOPPING = true;

  function finish(msg) {
    PY_STOPPING = false;
    const ok = msg.indexOf('失败') < 0;
    if (ok) { PYS.pid = 0; PYS.lastStop = pyStamp(new Date()); }
    PYS.lastAction = tag;
    console.log('[pyapi] ' + tag + ' → ' + msg);
    return { ok: ok, message: msg };
  }

  return pyPortAlive().then(function (alive) {
    if (!alive) return finish('本来就没在运行');
    return pyRequestShutdown().then(function (asked) {
      return pyWaitDown(6000).then(function (down) {
        if (down) return finish('已停止' + (asked ? '（pyapi 自行退出）' : '（进程已退出）'));
        return pyKillByPort().then(function (pid) {
          return pyWaitDown(5000).then(function (d2) {
            return finish(d2 ? '已强制停止 pid=' + pid : '停止失败：端口仍被占用');
          });
        });
      });
    });
  });
}

// 供页面/API 查询的完整状态
function pyapiState() {
  return pyPortAlive().then(function (alive) {
    return {
      ok: true,
      alive: alive,
      autostart: PYS.autostart,
      autostartEnv: PY_AUTOSTART_ENV,   // false = 被环境变量强制关闭
      pid: alive ? (PYS.pid || null) : 0,
      base: PY,
      target: pySpawnTarget(),
      state: {
        lastStart: PYS.lastStart, lastStop: PYS.lastStop,
        lastExit: PYS.lastExit, lastAction: PYS.lastAction || null, fails: PY_FAILS,
      },
      now: pyStamp(new Date()),
    };
  });
}

// 守护：autostart 关闭或被环境变量禁用时，绝不自动拉起
function ensurePy(reason) {
  if (!PY_AUTOSTART_ENV || !PYS.autostart || PY_STOPPING) return;
  pyPortAlive().then(function (alive) {
    if (alive) { PY_SPAWNING = false; PY_FAILS = 0; return; }
    if (PY_SPAWNING) return;
    const wait = PY_FAILS >= 3 ? PY_BACKOFF_MS : PY_RETRY_MS;
    if (Date.now() - PY_SPAWN_AT < wait) return;
    PY_SPAWNING = true;
    pyStart(reason || '自动拉起');
  });
}

loadPyState();

server.listen(PORT, '127.0.0.1', () => {
  console.log('fupan platform  http://127.0.0.1:' + PORT);
  console.log('python        ' + PY_BIN);
  // 用端口探活而不是 /health：/health 带 MySQL 统计，要 9~10 秒，启动瞬间容易误报「未启动」
  pyPortAlive().then(function (alive) {
    console.log('pyapi ' + PY + ' → ' + (alive ? 'ok' : '未启动'));
    if (!alive) ensurePy('启动时探活失败');
  });
  setInterval(ensurePy, 30000);
});

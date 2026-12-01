// 选股公式引擎：词法 -> 语法树 -> 逐股票序列求值
// 语义对齐同花顺公式：所有表达式返回序列，最后一日非0即命中。
'use strict';

// ---------------- 词法 ----------------
const KEYWORDS = { AND: 'AND', OR: 'OR', NOT: 'NOT', AND2: 'AND' };

function tokenize(src) {
  const out = [];
  let i = 0;
  const s = String(src || '');
  while (i < s.length) {
    const ch = s[i];
    if (ch === ' ' || ch === '\t' || ch === '\r' || ch === '\n') { i++; continue; }
    // 数字
    if (/[0-9]/.test(ch) || (ch === '.' && /[0-9]/.test(s[i + 1]))) {
      let j = i;
      while (j < s.length && /[0-9.]/.test(s[j])) j++;
      out.push({ t: 'num', v: parseFloat(s.slice(i, j)), pos: i });
      i = j; continue;
    }
    // 字符串字面量（INBLOCK('板块名') 等）
    if (ch === "'" || ch === '"') {
      const q = ch;
      let j = i + 1;
      while (j < s.length && s[j] !== q) j++;
      out.push({ t: 'str', v: s.slice(i + 1, j), pos: i });
      i = j + 1; continue;
    }
    // 标识符（允许中文）
    if (/[A-Za-z_\u4e00-\u9fa5]/.test(ch)) {
      let j = i;
      while (j < s.length && /[A-Za-z0-9_\u4e00-\u9fa5]/.test(s[j])) j++;
      const name = s.slice(i, j);
      const up = name.toUpperCase();
      if (up === 'AND') out.push({ t: 'op', v: 'AND', pos: i });
      else if (up === 'OR') out.push({ t: 'op', v: 'OR', pos: i });
      else if (up === 'NOT') out.push({ t: 'op', v: 'NOT', pos: i });
      else out.push({ t: 'ident', v: name, pos: i });
      i = j; continue;
    }
    // 运算符
    const two = s.slice(i, i + 2);
    if (two === '>=' || two === '<=' || two === '!=' || two === '<>') {
      out.push({ t: 'op', v: two === '<>' ? '!=' : two, pos: i });
      i += 2; continue;
    }
    if ('+-*/><='.includes(ch)) { out.push({ t: 'op', v: ch, pos: i }); i++; continue; }
    if (ch === '(') { out.push({ t: 'lp', pos: i }); i++; continue; }
    if (ch === ')') { out.push({ t: 'rp', pos: i }); i++; continue; }
    if (ch === ',' || ch === '，') { out.push({ t: 'comma', pos: i }); i++; continue; }
    if (ch === ';' || ch === '；') break; // 只取第一条语句
    throw new Error(`无法识别的字符 "${ch}" (位置 ${i})`);
  }
  out.push({ t: 'eof', pos: s.length });
  return out;
}

// ---------------- 语法 ----------------
const CMP = new Set(['>', '<', '>=', '<=', '=', '!=']);

function parse(tokens) {
  let p = 0;
  const peek = () => tokens[p];
  const next = () => tokens[p++];
  const expect = (t) => {
    if (peek().t !== t) throw new Error(`语法错误：期望 ${t}，实际 ${peek().t} (位置 ${peek().pos})`);
    return next();
  };

  function parseOr() {
    let l = parseAnd();
    while (peek().t === 'op' && peek().v === 'OR') { next(); l = { k: 'bin', op: 'OR', l, r: parseAnd() }; }
    return l;
  }
  function parseAnd() {
    let l = parseNot();
    while (peek().t === 'op' && peek().v === 'AND') { next(); l = { k: 'bin', op: 'AND', l, r: parseNot() }; }
    return l;
  }
  function parseNot() {
    if (peek().t === 'op' && peek().v === 'NOT') { next(); return { k: 'un', op: 'NOT', e: parseNot() }; }
    return parseCmp();
  }
  function parseCmp() {
    let l = parseAdd();
    if (peek().t === 'op' && CMP.has(peek().v)) { const op = next().v; l = { k: 'bin', op, l, r: parseAdd() }; }
    return l;
  }
  function parseAdd() {
    let l = parseMul();
    while (peek().t === 'op' && (peek().v === '+' || peek().v === '-')) {
      const op = next().v; l = { k: 'bin', op, l, r: parseMul() };
    }
    return l;
  }
  function parseMul() {
    let l = parseUnary();
    while (peek().t === 'op' && (peek().v === '*' || peek().v === '/')) {
      const op = next().v; l = { k: 'bin', op, l, r: parseUnary() };
    }
    return l;
  }
  function parseUnary() {
    if (peek().t === 'op' && peek().v === '-') { next(); return { k: 'un', op: '-', e: parseUnary() }; }
    return parsePrimary();
  }
  function parsePrimary() {
    const tk = peek();
    if (tk.t === 'num') { next(); return { k: 'num', v: tk.v }; }
    if (tk.t === 'str') { next(); return { k: 'str', v: tk.v }; }
    if (tk.t === 'ident') {
      next();
      const name = tk.v;
      if (peek().t === 'lp') {
        next();
        const args = [];
        if (peek().t !== 'rp') {
          args.push(parseOr());
          while (peek().t === 'comma') { next(); args.push(parseOr()); }
        }
        expect('rp');
        return { k: 'call', name: name.toUpperCase(), args, pos: tk.pos };
      }
      return { k: 'var', name: name.toUpperCase(), pos: tk.pos };
    }
    if (tk.t === 'lp') { next(); const e = parseOr(); expect('rp'); return e; }
    throw new Error(`语法错误：意外的 ${tk.t} (位置 ${tk.pos})`);
  }

  const ast = parseOr();
  if (peek().t !== 'eof') throw new Error(`语法错误：多余的内容 (位置 ${peek().pos})`);
  return ast;
}

// ---------------- 序列工具 ----------------
const N_ = (v) => (Array.isArray(v) ? v[v.length - 1] : v);

function toSeries(v, n) {
  if (Array.isArray(v)) return v;
  const a = new Array(n);
  for (let i = 0; i < n; i++) a[i] = v;
  return a;
}

function nanArray(n) { return new Array(n).fill(NaN); }

function rolling(x, n, fn) {
  const len = x.length;
  const out = nanArray(len);
  if (!(n >= 1)) return out;
  for (let i = n - 1; i < len; i++) {
    const slice = x.slice(i - n + 1, i + 1);
    out[i] = fn(slice, i);
  }
  return out;
}

function ma(x, n) {
  const out = nanArray(x.length);
  let sum = 0, cnt = 0;
  for (let i = 0; i < x.length; i++) {
    const v = x[i];
    if (Number.isFinite(v)) { sum += v; cnt++; }
    if (i >= n) { const old = x[i - n]; if (Number.isFinite(old)) { sum -= old; cnt--; } }
    if (cnt > 0 && i >= n - 1) out[i] = sum / n;
  }
  return out;
}

function ema(x, n) {
  const out = nanArray(x.length);
  const a = 2 / (n + 1);
  let prev = NaN;
  for (let i = 0; i < x.length; i++) {
    const v = x[i];
    if (!Number.isFinite(v)) { out[i] = prev; continue; }
    prev = Number.isFinite(prev) ? a * v + (1 - a) * prev : v;
    out[i] = prev;
  }
  return out;
}

function sma(x, n, m) {
  const out = nanArray(x.length);
  const a = m / n;
  let prev = NaN;
  for (let i = 0; i < x.length; i++) {
    const v = x[i];
    if (!Number.isFinite(v)) { out[i] = prev; continue; }
    prev = Number.isFinite(prev) ? a * v + (1 - a) * prev : v;
    out[i] = prev;
  }
  return out;
}

function ref(x, n) {
  const out = nanArray(x.length);
  for (let i = 0; i < x.length; i++) out[i] = i >= n ? x[i - n] : NaN;
  return out;
}

function cross(a, b) {
  const out = new Array(a.length).fill(0);
  for (let i = 1; i < a.length; i++) {
    if (Number.isFinite(a[i]) && Number.isFinite(b[i]) && Number.isFinite(a[i - 1]) && Number.isFinite(b[i - 1])) {
      out[i] = (a[i] > b[i] && a[i - 1] <= b[i - 1]) ? 1 : 0;
    }
  }
  return out;
}

function std(x, n) {
  return rolling(x, n, (s) => {
    const v = s.filter(Number.isFinite);
    if (!v.length) return NaN;
    const m = v.reduce((a, b) => a + b, 0) / v.length;
    return Math.sqrt(v.reduce((a, b) => a + (b - m) * (b - m), 0) / v.length);
  });
}

// ---------------- 新增：形态与统计 ----------------

/** ZIG：之字转向。先找转折点，再在转折点之间线性插值成折线。 */
function zig(x, pct) {
  const n = x.length;
  const out = new Array(n).fill(NaN);
  if (n < 2) return out;

  const turns = [{ i: 0, v: x[0] }];
  let dir = 0;           // 1 上升 / -1 下降
  let ext = x[0];        // 当前段极值
  let extIdx = 0;

  for (let i = 1; i < n; i++) {
    const v = x[i];
    if (!Number.isFinite(v)) continue;
    if (dir === 0) {
      if (v >= ext * (1 + pct)) { dir = 1; ext = v; extIdx = i; }
      else if (v <= ext * (1 - pct)) { dir = -1; ext = v; extIdx = i; }
      continue;
    }
    if (dir === 1) {
      if (v > ext) { ext = v; extIdx = i; }
      else if (v <= ext * (1 - pct)) { turns.push({ i: extIdx, v: ext }); dir = -1; ext = v; extIdx = i; }
    } else {
      if (v < ext) { ext = v; extIdx = i; }
      else if (v >= ext * (1 + pct)) { turns.push({ i: extIdx, v: ext }); dir = 1; ext = v; extIdx = i; }
    }
  }
  turns.push({ i: n - 1, v: ext });   // 末端进行中的段

  // 转折点之间线性插值
  for (let k = 0; k < turns.length - 1; k++) {
    const a = turns[k], b = turns[k + 1];
    const span = b.i - a.i;
    for (let i = a.i; i <= b.i; i++) {
      const t = span === 0 ? 0 : (i - a.i) / span;
      out[i] = a.v + (b.v - a.v) * t;
    }
  }
  return out;
}

/** 在 zig 序列上找已确认的转折点（不含末端进行中的那个） */
function zigTurns(x, pct) {
  const z = zig(x, pct);
  const turns = [];
  for (let i = 1; i < z.length; i++) {
    if (!Number.isFinite(z[i]) || !Number.isFinite(z[i - 1])) continue;
    const up = z[i] > z[i - 1];
    const prev = z[i - 1];
    // 斜率变化处才是转折
    if (i > 1 && Number.isFinite(z[i - 2])) {
      const wasUp = z[i - 1] > z[i - 2];
      if (up !== wasUp) turns.push({ i: i - 1, val: prev, kind: wasUp ? 1 : -1 });
    }
  }
  return turns;
}

/** PEAK / TROUGH：第 m 个（从右往左数）波峰/波谷的值或位置 */
function peakOrTrough(x, pct, m, wantBars, wantPeak) {
  const n = x.length;
  const out = new Array(n).fill(NaN);
  const turns = zigTurns(x, pct).filter((t) => (wantPeak ? t.kind === 1 : t.kind === -1));
  if (!turns.length) return out;
  for (let i = 0; i < n; i++) {
    const past = turns.filter((t) => t.i <= i);
    if (past.length < m) continue;
    const t = past[past.length - m];
    out[i] = wantBars ? i - t.i : t.val;
  }
  return out;
}

/** 线性回归：返回 {a, b} 使 y = a + b*x */
function linreg(s) {
  const pts = [];
  for (let i = 0; i < s.length; i++) if (Number.isFinite(s[i])) pts.push([i, s[i]]);
  if (pts.length < 2) return null;
  const m = pts.length;
  let sx = 0, sy = 0, sxy = 0, sxx = 0;
  for (const [x, y] of pts) { sx += x; sy += y; sxy += x * y; sxx += x * x; }
  const d = m * sxx - sx * sx;
  if (d === 0) return null;
  const b = (m * sxy - sx * sy) / d;
  return { a: (sy - b * sx) / m, b, m };
}

/** FILTER：信号后 N 天内不再触发 */
function filterSig(x, n) {
  const out = new Array(x.length).fill(0);
  let block = -1;
  for (let i = 0; i < x.length; i++) {
    if (x[i] > 0 && i > block) { out[i] = 1; block = i + n - 1; }
  }
  return out;
}

/** BACKSET：条件成立前 N 天都置 1 */
function backset(x, n) {
  const out = new Array(x.length).fill(0);
  for (let i = 0; i < x.length; i++) {
    if (x[i] > 0) for (let j = Math.max(0, i - n + 1); j <= i; j++) out[j] = 1;
  }
  return out;
}

// ---------------- 求值 ----------------
function makeEnv(S, idx, IDX, MEMBERS, end) {
  // end: 只取该股序列的前 end 天（1-based 长度），用于「回看历史某天」的 asof 求值。
  // 序列本身是按 [股票][交易日] 平铺的定长块，base 仍按完整长度定位。
  const full = S.n;
  const n = end ? Math.min(end, full) : full;
  const base = idx * full;
  // 序列在内存里是 Float32Array（定长块），这里逐元素拷成普通 Array：
  // 引擎里大量用到 map/filter/reduce/Array.isArray，typed array 不兼容。
  const slice = (arr) => {
    if (!arr) return nanArray(n);
    const out = new Array(n);
    for (let i = 0; i < n; i++) out[i] = arr[base + i];
    return out;
  };
  const clean = (arr) => (arr ? Array.from(arr).map((v) => (v === null || v === undefined) ? NaN : v) : nanArray(n));
  const barpos = new Array(n);
  const currc = new Array(n);
  const lastbar = new Array(n).fill(0);
  for (let i = 0; i < n; i++) { barpos[i] = i + 1; currc[i] = n - i; }
  lastbar[n - 1] = 1;

  const vars = {
    O: slice(S.o), OPEN: slice(S.o),
    H: slice(S.h), HIGH: slice(S.h),
    L: slice(S.l), LOW: slice(S.l),
    C: slice(S.c), CLOSE: slice(S.c),
    V: slice(S.v), VOL: slice(S.v), VOLUME: slice(S.v),
    BARPOS: barpos, CURRBARSCOUNT: currc, ISLASTBAR: lastbar,
  };

  // 所属板块数（无参变量）
  const codeNow = (S.codes && S.codes[idx]) || '';
  const myBlocks = MEMBERS && MEMBERS.codes ? MEMBERS.codes[codeNow] : null;
  vars.BLOCKCOUNT = new Array(n).fill(myBlocks ? myBlocks.length : 0);

  // 指数序列（位置对齐；IDX 可选）
  if (IDX && IDX.data) {
    const pick = IDX.data['000001'] || IDX.data[IDX.codes && IDX.codes[0]];
    if (pick) {
      // 指数序列与股票同一交易日历，同样截到前 end 天
      vars.INDEXC = clean(pick.c).slice(0, n);
      vars.INDEXO = clean(pick.o).slice(0, n);
      vars.INDEXH = clean(pick.h).slice(0, n);
      vars.INDEXL = clean(pick.l).slice(0, n);
      vars.INDEXV = clean(pick.v).slice(0, n);
      vars.INDEXA = clean(pick.a).slice(0, n);
    }
  }

  return { n, vars, IDX, code: (S.codes && S.codes[idx]) || '', MEMBERS };
}

const FUNCS = {
  MA: ([x, n]) => ma(toSeries(x, 0), num(n)),
  EMA: ([x, n]) => ema(toSeries(x, 0), num(n)),
  SMA: ([x, n, m]) => sma(toSeries(x, 0), num(n), num(m)),
  REF: ([x, n]) => ref(toSeries(x, 0), num(n)),
  HHV: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => Math.max(...s.filter(Number.isFinite))),
  LLV: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => Math.min(...s.filter(Number.isFinite))),
  SUM: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => s.reduce((a, b) => a + (Number.isFinite(b) ? b : 0), 0)),
  COUNT: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => s.filter((v) => v > 0).length),
  EXIST: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => (s.some((v) => v > 0) ? 1 : 0)),
  EVERY: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => (s.every((v) => v > 0) ? 1 : 0)),
  STD: ([x, n]) => std(toSeries(x, 0), num(n)),
  CROSS: ([a, b]) => cross(toSeries(a, 0), toSeries(b, 0)),
  UPNDAY: ([x, n]) => rolling(toSeries(x, 0), num(n) + 1, (s) => {
    for (let i = 1; i < s.length; i++) if (!(s[i] > s[i - 1])) return 0;
    return 1;
  }),
  DOWNNDAY: ([x, n]) => rolling(toSeries(x, 0), num(n) + 1, (s) => {
    for (let i = 1; i < s.length; i++) if (!(s[i] < s[i - 1])) return 0;
    return 1;
  }),
  BARSLAST: ([x]) => {
    const a = toSeries(x, 0);
    const out = nanArray(a.length);
    let last = -1;
    for (let i = 0; i < a.length; i++) { if (a[i] > 0) last = i; out[i] = last < 0 ? NaN : i - last; }
    return out;
  },
  IF: ([c, a, b]) => {
    const cc = toSeries(c, 0), aa = toSeries(a, 0), bb = toSeries(b, 0);
    return cc.map((v, i) => (v > 0 ? aa[i] : bb[i]));
  },
  ABS: ([x]) => toSeries(x, 0).map((v) => Math.abs(v)),
  MAX: ([a, b]) => { const x = toSeries(a, 0), y = toSeries(b, 0); return x.map((v, i) => Math.max(v, y[i])); },
  MIN: ([a, b]) => { const x = toSeries(a, 0), y = toSeries(b, 0); return x.map((v, i) => Math.min(v, y[i])); },
  SQRT: ([x]) => toSeries(x, 0).map((v) => Math.sqrt(v)),
  LOG: ([x]) => toSeries(x, 0).map((v) => Math.log(v)),
  POW: ([a, b]) => { const x = toSeries(a, 0), y = toSeries(b, 0); return x.map((v, i) => Math.pow(v, y[i])); },

  // ---- 形态（之字转向 / 波峰波谷）----
  ZIG: ([x, p]) => zig(toSeries(x, 0), num(p) / 100),
  PEAK: ([x, p, m]) => peakOrTrough(toSeries(x, 0), num(p) / 100, num(m) || 1, false, true),
  TROUGH: ([x, p, m]) => peakOrTrough(toSeries(x, 0), num(p) / 100, num(m) || 1, false, false),
  PEAKBARS: ([x, p, m]) => peakOrTrough(toSeries(x, 0), num(p) / 100, num(m) || 1, true, true),
  TROUGHBARS: ([x, p, m]) => peakOrTrough(toSeries(x, 0), num(p) / 100, num(m) || 1, true, false),

  // ---- 信号连续计数 / 过滤 ----
  BARSLASTCOUNT: ([x]) => {
    const a = toSeries(x, 0);
    const out = new Array(a.length).fill(0);
    let cnt = 0;
    for (let i = 0; i < a.length; i++) { cnt = a[i] > 0 ? cnt + 1 : 0; out[i] = cnt; }
    return out;
  },
  FILTER: ([x, n]) => filterSig(toSeries(x, 0), Math.max(1, num(n))),
  FILTERX: ([x, n]) => filterSig(toSeries(x, 0), Math.max(1, num(n))),
  BACKSET: ([x, n]) => backset(toSeries(x, 0), Math.max(1, num(n))),
  LONGCROSS: ([a, b, n]) => {
    const A = toSeries(a, 0), B = toSeries(b, 0), k = Math.max(1, num(n));
    const out = new Array(A.length).fill(0);
    for (let i = k; i < A.length; i++) {
      if (!(A[i] > B[i] && A[i - 1] <= B[i - 1])) continue;
      let ok = true;
      for (let j = 1; j <= k; j++) if (!(A[i - j] < B[i - j])) { ok = false; break; }
      out[i] = ok ? 1 : 0;
    }
    return out;
  },

  // ---- 线性回归 ----
  SLOPE: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => {
    const r = linreg(s);
    return r ? r.b : NaN;
  }),
  FORCAST: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => {
    const r = linreg(s);
    return r ? r.a + r.b * (s.length - 1) : NaN;
  }),

  // ---- 统计 ----
  AVEDEV: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => {
    const v = s.filter(Number.isFinite);
    if (!v.length) return NaN;
    const m = v.reduce((a, b) => a + b, 0) / v.length;
    return v.reduce((a, b) => a + Math.abs(b - m), 0) / v.length;
  }),
  DEVSQ: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => {
    const v = s.filter(Number.isFinite);
    if (!v.length) return NaN;
    const m = v.reduce((a, b) => a + b, 0) / v.length;
    return v.reduce((a, b) => a + (b - m) * (b - m), 0);
  }),
  VAR: ([x, n]) => rolling(toSeries(x, 0), num(n), (s) => {
    const v = s.filter(Number.isFinite);
    if (v.length < 2) return NaN;
    const m = v.reduce((a, b) => a + b, 0) / v.length;
    return v.reduce((a, b) => a + (b - m) * (b - m), 0) / (v.length - 1);
  }),
};

function num(v) { return Array.isArray(v) ? v[v.length - 1] : v; }

function evalNode(node, env) {
  switch (node.k) {
    case 'num': return node.v;
    case 'str': return node.v;
    case 'var': {
      if (Object.prototype.hasOwnProperty.call(env.vars, node.name)) return env.vars[node.name];
      throw new Error(`未知变量 ${node.name}`);
    }
    case 'un': {
      if (node.op === 'NOT') return toSeries(evalNode(node.e, env), env.n).map((v) => (v > 0 ? 0 : 1));
      return toSeries(evalNode(node.e, env), env.n).map((v) => -v);
    }
    case 'bin': {
      const L = evalNode(node.l, env);
      const R = evalNode(node.r, env);
      if (node.op === 'AND' || node.op === 'OR') {
        const a = toSeries(L, env.n), b = toSeries(R, env.n);
        return a.map((v, i) => {
          const x = v > 0, y = b[i] > 0;
          return node.op === 'AND' ? (x && y ? 1 : 0) : (x || y ? 1 : 0);
        });
      }
      const a = toSeries(L, env.n), b = toSeries(R, env.n);
      return a.map((v, i) => {
        const w = b[i];
        switch (node.op) {
          case '+': return v + w;
          case '-': return v - w;
          case '*': return v * w;
          case '/': return w === 0 ? NaN : v / w;
          case '>': return v > w ? 1 : 0;
          case '<': return v < w ? 1 : 0;
          case '>=': return v >= w ? 1 : 0;
          case '<=': return v <= w ? 1 : 0;
          case '=': return v === w ? 1 : 0;
          case '!=': return v !== w ? 1 : 0;
          default: throw new Error(`未知运算符 ${node.op}`);
        }
      });
    }
    case 'call': {
      const name = node.name;

      // ---- 需要序列长度/上下文的内置值 ----
      if (name === 'BARPOS') {
        const a = new Array(env.n);
        for (let i = 0; i < env.n; i++) a[i] = i + 1;
        return a;
      }
      if (name === 'CURRBARSCOUNT') {
        const a = new Array(env.n);
        for (let i = 0; i < env.n; i++) a[i] = env.n - i;
        return a;
      }
      if (name === 'BARSCOUNT') {
        const x = toSeries(node.args.length ? evalNode(node.args[0], env) : 1, env.n);
        const out = new Array(env.n).fill(0);
        let c = 0;
        for (let i = 0; i < env.n; i++) { if (Number.isFinite(x[i])) c++; out[i] = c; }
        return out;
      }
      if (name === 'ISLASTBAR') {
        const a = new Array(env.n).fill(0);
        a[env.n - 1] = 1;
        return a;
      }
      if (name === 'DRAWNULL') return new Array(env.n).fill(NaN);

      // ---- 板块归属（需要 block_members 数据）----
      if (name === 'INBLOCK') {
        const arg = node.args[0];
        const blockName = arg && arg.k === 'str' ? arg.v : null;
        if (!blockName) throw new Error("INBLOCK 需要板块名参数，如 INBLOCK('ChatGPT概念')");
        const list = env.MEMBERS && env.MEMBERS.codes ? env.MEMBERS.codes[env.code] : null;
        const hit = list && list.indexOf(blockName) >= 0 ? 1 : 0;
        return new Array(env.n).fill(hit);
      }
      if (name === 'BLOCKCOUNT') {
        const list = env.MEMBERS && env.MEMBERS.codes ? env.MEMBERS.codes[env.code] : null;
        return new Array(env.n).fill(list ? list.length : 0);
      }
      if (name === 'BLOCKNAME') {
        const list = env.MEMBERS && env.MEMBERS.codes ? env.MEMBERS.codes[env.code] : null;
        return new Array(env.n).fill(list && list.length ? 1 : 0);
      }

      // ---- 筹码分布（用成交量加权近似）----
      if (name === 'WINNER') {
        const P = num(evalNode(node.args[0], env));
        const C = env.vars.C, V = env.vars.V;
        const out = new Array(env.n).fill(NaN);
        const W = Math.min(120, env.n);
        for (let i = 0; i < env.n; i++) {
          let tot = 0, below = 0;
          for (let j = Math.max(0, i - W + 1); j <= i; j++) {
            const vv = V[j];
            if (!Number.isFinite(vv) || !Number.isFinite(C[j])) continue;
            tot += vv;
            if (C[j] <= P) below += vv;
          }
          if (tot > 0) out[i] = below / tot * 100;
        }
        return out;
      }
      if (name === 'COST') {
        const pct = Math.min(100, Math.max(0, num(evalNode(node.args[0], env))));
        const C = env.vars.C, V = env.vars.V;
        const out = new Array(env.n).fill(NaN);
        const W = Math.min(120, env.n);
        for (let i = 0; i < env.n; i++) {
          const pts = [];
          for (let j = Math.max(0, i - W + 1); j <= i; j++) {
            if (Number.isFinite(C[j]) && Number.isFinite(V[j])) pts.push([C[j], V[j]]);
          }
          if (!pts.length) continue;
          pts.sort((a, b) => a[0] - b[0]);
          const tot = pts.reduce((s, p) => s + p[1], 0);
          if (tot <= 0) continue;
          let acc = 0, val = pts[pts.length - 1][0];
          for (const [pr, vv] of pts) {
            acc += vv;
            if (acc / tot * 100 >= pct) { val = pr; break; }
          }
          out[i] = val;
        }
        return out;
      }

      // 复合指标需要 C/H/L
      if (name === 'DIF') {
        const n1 = node.args.length ? num(evalNode(node.args[0], env)) : 12;
        const n2 = node.args.length > 1 ? num(evalNode(node.args[1], env)) : 26;
        const c = env.vars.C;
        const a = ema(c, n1), b = ema(c, n2);
        return a.map((v, i) => v - b[i]);
      }
      if (name === 'DEA') {
        const n1 = node.args.length ? num(evalNode(node.args[0], env)) : 12;
        const n2 = node.args.length > 1 ? num(evalNode(node.args[1], env)) : 26;
        const n3 = node.args.length > 2 ? num(evalNode(node.args[2], env)) : 9;
        const c = env.vars.C;
        const ea = ema(c, n1), eb = ema(c, n2);
        const dif = ea.map((v, i) => v - eb[i]);
        return ema(dif, n3);
      }
      if (name === 'MACD') {
        const n1 = node.args.length ? num(evalNode(node.args[0], env)) : 12;
        const n2 = node.args.length > 1 ? num(evalNode(node.args[1], env)) : 26;
        const n3 = node.args.length > 2 ? num(evalNode(node.args[2], env)) : 9;
        const c = env.vars.C;
        const e1 = ema(c, n1), e2 = ema(c, n2);
        const dif = e1.map((v, i) => v - e2[i]);
        const dea = ema(dif, n3);
        return dif.map((v, i) => 2 * (v - dea[i]));
      }
      if (name === 'K' || name === 'D' || name === 'J') {
        const n = node.args.length ? num(evalNode(node.args[0], env)) : 9;
        const hh = rolling(env.vars.H, n, (s) => Math.max(...s.filter(Number.isFinite)));
        const ll = rolling(env.vars.L, n, (s) => Math.min(...s.filter(Number.isFinite)));
        const rsv = env.vars.C.map((v, i) => {
          const d = hh[i] - ll[i];
          return d === 0 ? 50 : (v - ll[i]) / d * 100;
        });
        const k = sma(rsv, 3, 1);
        if (name === 'K') return k;
        const d = sma(k, 3, 1);
        if (name === 'D') return d;
        return k.map((v, i) => 3 * v - 2 * d[i]);
      }
      if (name === 'RSI') {
        const n = node.args.length ? num(evalNode(node.args[0], env)) : 6;
        const c = env.vars.C;
        const lc = ref(c, 1);
        const up = c.map((v, i) => (Number.isFinite(lc[i]) ? Math.max(v - lc[i], 0) : NaN));
        const dn = c.map((v, i) => (Number.isFinite(lc[i]) ? Math.abs(Math.min(v - lc[i], 0)) : NaN));
        const su = sma(up, n, 1), sd = sma(dn, n, 1);
        return su.map((v, i) => { const t = v + sd[i]; return t === 0 ? NaN : v / t * 100; });
      }
      if (name === 'BOLL_UP' || name === 'BOLL_MID' || name === 'BOLL_LOW') {
        const n = node.args.length ? num(evalNode(node.args[0], env)) : 20;
        const mid = ma(env.vars.C, n);
        const sd = std(env.vars.C, n);
        if (name === 'BOLL_MID') return mid;
        return mid.map((v, i) => (name === 'BOLL_UP' ? v + 2 * sd[i] : v - 2 * sd[i]));
      }

      const fn = FUNCS[name];
      if (!fn) throw new Error(`未知函数 ${name}`);
      const args = node.args.map((a) => evalNode(a, env));
      return fn(args);
    }
    default:
      throw new Error(`内部错误：未知节点 ${node.k}`);
  }
}

// ---------------- 对外接口 ----------------
const KNOWN_VARS = new Set(['O', 'OPEN', 'H', 'HIGH', 'L', 'LOW', 'C', 'CLOSE', 'V', 'VOL', 'VOLUME',
  'BARPOS', 'CURRBARSCOUNT', 'ISLASTBAR', 'BLOCKCOUNT',
  'INDEXC', 'INDEXO', 'INDEXH', 'INDEXL', 'INDEXV', 'INDEXA']);
const KNOWN_FUNCS = new Set([
  'MA', 'EMA', 'SMA', 'REF', 'HHV', 'LLV', 'SUM', 'COUNT', 'EXIST', 'EVERY', 'STD',
  'CROSS', 'UPNDAY', 'DOWNNDAY', 'BARSLAST', 'IF', 'ABS', 'MAX', 'MIN', 'SQRT', 'LOG', 'POW',
  'DIF', 'DEA', 'MACD', 'K', 'D', 'J', 'RSI', 'BOLL_UP', 'BOLL_MID', 'BOLL_LOW',
  // 形态
  'ZIG', 'PEAK', 'TROUGH', 'PEAKBARS', 'TROUGHBARS',
  // 信号
  'BARSLASTCOUNT', 'FILTER', 'FILTERX', 'BACKSET', 'LONGCROSS',
  // 回归 / 统计
  'SLOPE', 'FORCAST', 'AVEDEV', 'DEVSQ', 'VAR',
  // 上下文
  'BARPOS', 'CURRBARSCOUNT', 'BARSCOUNT', 'ISLASTBAR', 'DRAWNULL',
  // 筹码
  'WINNER', 'COST',
  // 板块
  'INBLOCK', 'BLOCKCOUNT', 'BLOCKNAME',
]);

// 明确不支持的函数：需要财务/资金流/实时数据，本引擎算不了
const UNSUPPORTED = {
  FINANCE: '需要财务数据（净利润/营收/净资产等），当前数据源没有',
  GETREPTYPE: '需要财报类型数据',
  REP: '需要财报数据',
  REPDATE: '需要财报日期',
  DYNAINFO: '需要实时行情',
  BROKERINFO: '需要券商席位数据',
  ZSBLOCK: '需要自选板块目录（可后续接入）',
};

function validate(node) {
  if (!node) return;
  if (node.k === 'var' && !KNOWN_VARS.has(node.name)) {
    throw new Error(`未知变量 ${node.name}`);
  }
  if (node.k === 'call') {
    if (UNSUPPORTED[node.name]) {
      throw new Error(`${node.name} 暂不支持：${UNSUPPORTED[node.name]}`);
    }
    if (!KNOWN_FUNCS.has(node.name)) {
      throw new Error(`未知函数 ${node.name}`);
    }
  }
  if (node.k === 'bin') { validate(node.l); validate(node.r); }
  if (node.k === 'un') validate(node.e);
  if (node.k === 'call') node.args.forEach(validate);
  if (node.k === 'str') return;
}

function compile(src) {
  try {
    const ast = parse(tokenize(src));
    validate(ast);
    return { ok: true, ast };
  } catch (e) {
    return { ok: false, error: e.message };
  }
}

/** 对单只股票求值，返回最后一日是否成立；end 给定时按「前 end 天」的 asof 口径求值 */
function evalStock(ast, S, idx, IDX, MEMBERS, end) {
  const env = makeEnv(S, idx, IDX, MEMBERS, end);
  const v = evalNode(ast, env);
  const last = N_(v);
  return Number.isFinite(last) && last > 0;
}

module.exports = { compile, evalStock, tokenize, parse };

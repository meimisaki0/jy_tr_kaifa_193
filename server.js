// 仓位管理器 — 云端同步服务器
// 提供静态资源托管 + Supabase 云端数据库 API（纯 REST 实现，无 supabase-js 依赖）
// 共享数据模式：所有设备读写同一条记录（data_key='shared'），实现跨设备同步

const express = require('express');
const path = require('path');
const { execSync } = require('child_process');
const os = require('os');

// 共享数据 key — 所有设备共用此 key 读写同一份数据
const SHARED_DATA_KEY = 'shared';

// 加载环境变量（从 coze_workload_identity 获取 Supabase 凭证）
function loadEnv() {
  if (process.env.COZE_SUPABASE_URL && process.env.COZE_SUPABASE_ANON_KEY) return;

  // 尝试 dotenv
  try {
    require('dotenv').config();
    if (process.env.COZE_SUPABASE_URL && process.env.COZE_SUPABASE_ANON_KEY) return;
  } catch { /* dotenv 不可用 */ }

  // 尝试 coze_workload_identity SDK（通过临时 Python 脚本）
  try {
    const fs = require('fs');
    const scriptPath = '/tmp/_coze_load_env.py';
    fs.writeFileSync(scriptPath, [
      'import os, sys',
      'try:',
      '    from coze_workload_identity import Client',
      '    client = Client()',
      '    env_vars = client.get_project_env_vars()',
      '    client.close()',
      '    for env_var in env_vars:',
      '        print(f"{env_var.key}={env_var.value}")',
      'except Exception as e:',
      '    print(f"# Error: {e}", file=sys.stderr)',
      '',
    ].join('\n'));

    const output = execSync(`python3 ${scriptPath}`, {
      encoding: 'utf-8',
      timeout: 10000,
      stdio: ['pipe', 'pipe', 'pipe'],
    });

    const lines = output.trim().split('\n');
    for (const line of lines) {
      if (line.startsWith('#')) continue;
      const eqIndex = line.indexOf('=');
      if (eqIndex > 0) {
        const key = line.substring(0, eqIndex);
        let value = line.substring(eqIndex + 1);
        if ((value.startsWith("'") && value.endsWith("'")) ||
            (value.startsWith('"') && value.endsWith('"'))) {
          value = value.slice(1, -1);
        }
        if (!process.env[key]) {
          process.env[key] = value;
        }
      }
    }

    // 清理临时脚本
    try { fs.unlinkSync(scriptPath); } catch { /* ignore */ }
  } catch { /* 静默失败 */ }
}

// 启动时加载环境变量
loadEnv();

const app = express();
const PORT = process.env.DEPLOY_RUN_PORT || 5000;

// S8 运行时：打包文件只读，s8.json 与 Python 源码在可写 tmp 中维护；启动用打包版播种
const S8_BAKED_JSON = path.join(__dirname, 's8.json');
const S8_LIVE_JSON = path.join(os.tmpdir(), 's8live.json');
const S8_PKG_DIR = path.join(__dirname, 's8py');
const S8_TMP_DIR = path.join(os.tmpdir(), 's8run');
function s8EnsureLiveSeed() {
  const fs = require('fs');
  try {
    if (fs.existsSync(S8_LIVE_JSON)) return;
    const baked = fs.readFileSync(S8_BAKED_JSON);
    fs.mkdirSync(path.dirname(S8_LIVE_JSON), { recursive: true });
    fs.writeFileSync(S8_LIVE_JSON, baked);
  } catch (e) { /* 写 tmp 失败时 /s8.json 回退到只读打包版 */ }
}
s8EnsureLiveSeed();
// /s8.json 必须在 express.static 之前注册，才能覆盖只读打包文件，提供可写的实时数据
app.get('/s8.json', (req, res) => {
  const fs = require('fs');
  const p = fs.existsSync(S8_LIVE_JSON) ? S8_LIVE_JSON : S8_BAKED_JSON;
  res.set('Cache-Control', 'no-store');
  res.sendFile(p);
});

// 中间件
app.use(express.json({ limit: '2mb' }));
app.use(express.static(path.join(__dirname)));

// ===== S8 行情源实时探测 + 数据新鲜度（只读，不参与仓位计算） =====
const s8Sources = require('./s8-sources');
const S8_JSON_PATH = S8_LIVE_JSON; // 运行时可写实时数据；缺失时 s8ReadJson 回退打包版

function s8CnNow() {
  return new Date(Date.now() + (new Date().getTimezoneOffset() + 480) * 60000);
}
function s8Ymd(d) {
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}
function s8PrevWeekday(d) { do { d.setDate(d.getDate() - 1); } while (d.getDay() === 0 || d.getDay() === 6); return d; }
function s8NextWeekday(d) { do { d.setDate(d.getDate() + 1); } while (d.getDay() === 0 || d.getDay() === 6); return d; }
/** 收盘后期末应为当天；15:05 前视为上一交易日（与 s8_daily.py 口径一致） */
function s8ExpectedEnd() {
  const cn = s8CnNow();
  const d = new Date(cn.getFullYear(), cn.getMonth(), cn.getDate());
  const afterClose = cn.getHours() > 15 || (cn.getHours() === 15 && cn.getMinutes() >= 5);
  if (!afterClose || d.getDay() === 0 || d.getDay() === 6) s8PrevWeekday(d);
  return s8Ymd(d);
}
function s8ReadJson() {
  const fs = require('fs');
  for (const p of [S8_JSON_PATH, S8_BAKED_JSON]) {
    try {
      const data = JSON.parse(fs.readFileSync(p, 'utf8'));
      return { data, error: null };
    } catch (e) { /* 试下一个（实时版缺失/损坏时回退打包版） */ }
  }
  return { data: null, error: 's8.json 读取失败' };
}

app.get('/api/s8/sources', async (req, res) => {
  try {
    const payload = await s8Sources.getSources(req.query.code, req.query.force === '1');
    res.json(Object.assign({ ok: true }, payload));
  } catch (e) {
    res.status(502).json({ ok: false, error: String((e && e.message) || e) });
  }
});

app.get('/api/s8/status', async (req, res) => {
  const { data, error } = s8ReadJson();
  const expectedEnd = s8ExpectedEnd();
  const expectedNext = s8Ymd(s8NextWeekday(new Date(expectedEnd + 'T00:00:00')));
  let sourcesPayload = null;
  try {
    sourcesPayload = await s8Sources.getSources(req.query.code, req.query.force === '1');
  } catch (e) {
    sourcesPayload = { sources: [], ok_count: 0, latest_date: '', error: String((e && e.message) || e) };
  }
  const dataEnd = data && data.meta ? data.meta.end : null;
  const nextDate = data && data.next ? data.next.date : null;
  const stale = !dataEnd || dataEnd < expectedEnd || nextDate !== expectedNext;
  const errors = [];
  if (error) errors.push('s8.json 读取失败：' + error);
  if (dataEnd && dataEnd < expectedEnd) errors.push('期末行情未更新：只有 ' + dataEnd + '，应为 ' + expectedEnd);
  if (nextDate && nextDate !== expectedNext) errors.push('次日日期异常：' + nextDate + '，应为 ' + expectedNext);
  const sourceList = sourcesPayload && Array.isArray(sourcesPayload.sources) ? sourcesPayload.sources : [];
  if (!sourceList.length) {
    errors.push('行情源状态不可用' + (sourcesPayload && sourcesPayload.error ? '：' + sourcesPayload.error : ''));
  }
  sourceList.forEach(s => {
    if (!s.ok) {
      errors.push(s.name + ' 连接失败' + (s.error ? '：' + s.error : ''));
    } else if (!s.latest_date || s.latest_date < expectedEnd) {
      errors.push(s.name + ' 当天行情未更新：只有 ' + (s.latest_date || '无数据') + '，应为 ' + expectedEnd);
    }
  });
  const quotesReady = !!(sourcesPayload && sourcesPayload.latest_date >= expectedEnd);
  if (!quotesReady) errors.push('当天收盘行情尚未发布：应有 ' + expectedEnd + '，请检查各行情源并稍后重试');
  res.json({
    ok: errors.length === 0,
    errors,
    stale,
    data_end: dataEnd,
    next_date: nextDate,
    expected_end: expectedEnd,
    expected_next: expectedNext,
    generated_at: data ? data.generated_at : null,
    checked_at: new Date().toISOString(),
    sources: sourcesPayload ? sourcesPayload.sources : [],
    sources_latest_date: sourcesPayload ? sourcesPayload.latest_date : '',
    quotes_ready_for_expected_end: quotesReady,
    autorun: s8RunState
  });
});

// ===== S8 容器运行时探测（只读，确认 python3/pandas/akshare 可用性，失败不影响服务） =====
function s8ProbeRun(cmd) {
  try {
    const out = execSync(cmd, { encoding: 'utf-8', timeout: 20000, stdio: ['pipe', 'pipe', 'pipe'], env: s8PythonEnv() });
    return { ok: true, stdout: (out || '').toString().trim(), stderr: '', error: null };
  } catch (e) {
    return {
      ok: false,
      stdout: (e.stdout || '').toString().trim(),
      stderr: (e.stderr || '').toString().trim(),
      error: String((e && e.message) || e),
    };
  }
}

app.get('/api/s8/probe', (req, res) => {
  const fs = require('fs');
  const pyDir = path.join(__dirname, 's8py');
  const safeList = (p) => { try { return fs.readdirSync(p); } catch (e) { return []; } };
  res.json({
    ok: true,
    checked_at: new Date().toISOString(),
    platform: process.platform,
    arch: process.arch,
    node: process.version,
    cwd: process.cwd(),
    dirname: __dirname,
    dirname_list: safeList(__dirname),
    python: s8ProbeRun('python3 --version'),
    python_path: s8ProbeRun('command -v python3 || true'),
    pip: s8ProbeRun('python3 -m pip --version'),
    pip_path: s8ProbeRun('command -v pip3 || true'),
    pandas: s8ProbeRun("python3 -c \"import pandas, sys; print('pandas', pandas.__version__, 'py', sys.version.split()[0])\""),
    numpy: s8ProbeRun("python3 -c \"import numpy; print('numpy', numpy.__version__)\""),
    akshare: s8ProbeRun("python3 -c \"import akshare; print('akshare', akshare.__version__)\""),
    py_dir_exists: fs.existsSync(pyDir),
    py_dir_list: safeList(pyDir),
  });
});

// ===== S8 后端自动刷新：开机装 pip 依赖 + 运行 s8_daily.py；失败以错误暴露，不静默成功 =====
// 构建容器无 pip（但运行时有），故依赖在运行时装到可写 tmp，随容器生命周期缓存
const S8_PYLIBS = path.join(os.tmpdir(), 's8pylibs');
const S8_REQ_FILE = path.join(__dirname, 'requirements.txt');
const s8RunState = {
  last_at: null, last_ok: null, last_error: null, last_stdout: '',
  running: false, next_check: null, boot_pending: true,
  deps_ok: null, deps_error: null, deps_stdout: '', deps_installing: false,
  // 多源交叉校验结果：[SOURCES] 摘要、是否因单源暂停、是否人工放行
  sources_meta: null, need_single_approval: false, allow_single: false,
};
// 运行状态落盘：容器重启（重新部署）后仍能立刻告诉前端是否需要人工放行
const S8_STATE_FILE = path.join(os.tmpdir(), 's8state.json');
function s8LoadState() {
  try {
    const fs = require('fs');
    const saved = JSON.parse(fs.readFileSync(S8_STATE_FILE, 'utf8'));
    ['last_at', 'last_ok', 'last_error', 'sources_meta', 'need_single_approval', 'allow_single']
      .forEach(k => { if (k in saved) s8RunState[k] = saved[k]; });
  } catch (e) { /* 首次运行或文件损坏时忽略 */ }
}
function s8SaveState() {
  try {
    const fs = require('fs');
    fs.writeFileSync(S8_STATE_FILE, JSON.stringify({
      last_at: s8RunState.last_at, last_ok: s8RunState.last_ok, last_error: s8RunState.last_error,
      sources_meta: s8RunState.sources_meta, need_single_approval: s8RunState.need_single_approval,
      allow_single: s8RunState.allow_single,
    }));
  } catch (e) { /* 落盘失败不影响主流程 */ }
}
s8LoadState();
const S8_REFRESH_INTERVAL_MS = 10 * 60 * 1000;

function s8CopyTree(src, dst) {
  const fs = require('fs');
  fs.mkdirSync(dst, { recursive: true });
  for (const ent of fs.readdirSync(src, { withFileTypes: true })) {
    if (ent.name === '__pycache__') continue;
    const sp = path.join(src, ent.name), dp = path.join(dst, ent.name);
    if (ent.isDirectory()) s8CopyTree(sp, dp);
    else fs.copyFileSync(sp, dp);
  }
}
function s8SyncRuntimeDir() {
  const fs = require('fs');
  if (!fs.existsSync(S8_PKG_DIR)) throw new Error('打包 s8py 目录不存在: ' + S8_PKG_DIR);
  // 先清空临时运行目录，避免旧版布局文件或 __pycache__ 残留干扰策略目录校验
  try { fs.rmSync(S8_TMP_DIR, { recursive: true, force: true }); } catch (e) { /* ignore */ }
  s8CopyTree(S8_PKG_DIR, S8_TMP_DIR);
  return S8_TMP_DIR;
}
function s8IsStale() {
  const { data } = s8ReadJson();
  if (!data || !data.meta || !data.meta.end) return true;
  return data.meta.end < s8ExpectedEnd();
}
function s8PythonEnv() {
  const fs = require('fs');
  const env = Object.assign({}, process.env);
  const parts = [];
  if (fs.existsSync(S8_PYLIBS)) parts.push(S8_PYLIBS);
  if (env.PYTHONPATH) parts.push(env.PYTHONPATH);
  if (parts.length) env.PYTHONPATH = parts.join(path.delimiter);
  return env;
}

// 镜像依次回退：容器网络对不同源的可达性差异很大
const S8_PIP_INDEXES = [
  'https://mirrors.aliyun.com/pypi/simple/',
  'https://mirrors.cloud.tencent.com/pypi/simple/',
  'https://pypi.org/simple/',
];

function s8PipOnce(fs, index) {
  return new Promise((resolve) => {
    const { spawn } = require('child_process');
    const pipEnv = s8PythonEnv();
    pipEnv.PYTHONUNBUFFERED = '1'; pipEnv.PIP_DEFAULT_TIMEOUT = '20'; pipEnv.PIP_RETRIES = '1'; pipEnv.PIP_PROGRESS_BAR = 'off';
    const args = ['-m', 'pip', 'install', '--no-cache-dir', '--target', S8_PYLIBS, '-r', S8_REQ_FILE];
    if (index) args.push('-i', index, '--trusted-host', String(index).replace(/^https?:\/\//, '').split('/')[0]);
    const child = spawn('python3', args, { env: pipEnv, stdio: ['ignore', 'pipe', 'pipe'] });
    const killTimer = setTimeout(() => { try { child.kill('SIGKILL'); } catch (e) { /* ignore */ } }, 240000);
    let out = '', err = '';
    const upd = () => { s8RunState.deps_stdout = ('[index=' + (index || 'default') + ']\n' + out + '\n[stderr]\n' + err).slice(-3000); };
    child.stdout.on('data', d => { out += d.toString(); upd(); });
    child.stderr.on('data', d => { err += d.toString(); upd(); });
    child.on('error', (e) => {
      clearTimeout(killTimer);
      resolve({ ok: false, error: 'spawn pip 失败: ' + e.message, out, err });
    });
    child.on('close', (code) => {
      clearTimeout(killTimer);
      resolve({ ok: code === 0, code, out, err });
    });
  });
}

let pipDepsPromise = null;
function s8EnsurePipDeps() {
  if (pipDepsPromise) return pipDepsPromise;
  s8RunState.deps_installing = true;
  pipDepsPromise = (async () => {
    const fs = require('fs');
    const crypto = require('crypto');
    let reqHash = '';
    try { reqHash = crypto.createHash('md5').update(fs.readFileSync(S8_REQ_FILE)).digest('hex'); } catch { /* ignore */ }
    const marker = path.join(S8_PYLIBS, '.s8_installed');
    if (reqHash && fs.existsSync(marker) && String(fs.readFileSync(marker, 'utf8')).trim() === reqHash) {
      s8RunState.deps_installing = false;
      s8RunState.deps_ok = true;
      process.env.PYTHONPATH = s8PythonEnv().PYTHONPATH || process.env.PYTHONPATH;
      return { ok: true, cached: true };
    }
    const tried = [];
    for (const index of S8_PIP_INDEXES) {
      try { fs.rmSync(S8_PYLIBS, { recursive: true, force: true }); } catch { /* ignore */ }
      try { fs.mkdirSync(S8_PYLIBS, { recursive: true }); } catch { /* ignore */ }
      const r = await s8PipOnce(fs, index);
      if (r.ok) {
        try { fs.writeFileSync(marker, reqHash); } catch { /* ignore */ }
        s8RunState.deps_installing = false;
        s8RunState.deps_ok = true; s8RunState.deps_error = null;
        s8RunState.deps_stdout = ('[success via ' + index + ']\n' + r.out + '\n' + r.err).slice(-3000);
        process.env.PYTHONPATH = s8PythonEnv().PYTHONPATH || process.env.PYTHONPATH;
        return { ok: true, cached: false, index };
      }
      tried.push(index + ' → ' + String(r.err || r.error || '').trim().split('\n').slice(-1)[0].slice(0, 220));
    }
    s8RunState.deps_installing = false;
    s8RunState.deps_ok = false;
    s8RunState.deps_error = '所有 pip 源均失败：\n' + tried.join('\n');
    pipDepsPromise = null; // 允许下次定时检查重试
    return { ok: false, error: s8RunState.deps_error };
  })();
  return pipDepsPromise;
}

async function s8RunRefresh(opts) {
  const allowSingle = !!(opts && opts.allowSingle);
  if (s8RunState.running) return { skipped: true, reason: 'already running' };
  s8RunState.running = true;
  s8RunState.allow_single = allowSingle;
  const deps = await s8EnsurePipDeps();
  if (!deps.ok) {
    s8RunState.running = false;
    s8RunState.last_at = new Date().toISOString();
    s8RunState.last_ok = false;
    s8RunState.last_error = 'pip 依赖不可用: ' + (deps.error || '') + (deps.stderr ? '；' + String(deps.stderr).slice(-600) : '');
    return { ok: false, error: s8RunState.last_error };
  }
  let dst;
  try { dst = s8SyncRuntimeDir(); }
  catch (e) {
    s8RunState.running = false; s8RunState.last_at = new Date().toISOString();
    s8RunState.last_ok = false; s8RunState.last_error = '准备运行目录失败: ' + e.message;
    return { ok: false, error: s8RunState.last_error };
  }
  return new Promise((resolve) => {
    const { spawn } = require('child_process');
    const pyArgs = [path.join(dst, 's8_daily.py'), '--also-copy', S8_LIVE_JSON];
    if (allowSingle) pyArgs.push('--allow-single-source');
    const child = spawn('python3', pyArgs, {
      cwd: dst, env: s8PythonEnv(), stdio: ['ignore', 'pipe', 'pipe'],
    });
    let out = '', err = '';
    child.stdout.on('data', d => { out += d.toString(); });
    child.stderr.on('data', d => { err += d.toString(); });
    child.on('error', (e) => {
      s8RunState.running = false; s8RunState.last_at = new Date().toISOString();
      s8RunState.last_ok = false; s8RunState.last_error = 'spawn python3 失败: ' + e.message;
      s8RunState.last_stdout = (out + '\n[stderr]\n' + err).slice(-4000);
      resolve({ ok: false, error: s8RunState.last_error });
    });
    child.on('close', (code) => {
      s8RunState.running = false; s8RunState.last_at = new Date().toISOString();
      s8RunState.last_ok = code === 0;
      s8RunState.last_error = code === 0 ? null
        : (code === 3 ? '只有 1 个行情源可用，已暂停生成仓位，需人工放行'
          : ('退出码 ' + code + '；' + err.slice(-1500)));
      s8RunState.last_stdout = (out + '\n[stderr]\n' + err).slice(-4000);
      // s8_daily.py 会输出一行 [SOURCES] {json}：多源交叉校验摘要
      const m = out.match(/\[SOURCES\]\s*(\{[\s\S]*\})/);
      if (m) { try { s8RunState.sources_meta = JSON.parse(m[1]); } catch (e) { /* 保留上一次摘要 */ } }
      s8RunState.need_single_approval = code === 3;
      s8SaveState();
      resolve({ ok: code === 0, code: code, stdout: out.slice(-2000), stderr: err.slice(-1500) });
    });
  });
}
function s8ScheduleTick() {
  s8RunState.next_check = new Date(Date.now() + S8_REFRESH_INTERVAL_MS).toISOString();
  if (s8IsStale() && !s8RunState.running) {
    // 定时刷新不自动放行单源，必须由用户点「允许单源回测」
    s8RunRefresh({ allowSingle: false }).then(r => {
      if (!r.ok) console.error('[s8] 定时刷新失败:', r.error || '');
    }).catch(e => console.error('[s8] 定时刷新异常:', e.message));
  }
}
app.get('/api/s8/autorun', (req, res) => {
  res.json({
    ok: true, stale: s8IsStale(), expected_end: s8ExpectedEnd(),
    live_path: S8_LIVE_JSON, tmp_dir: S8_TMP_DIR, pylibs: S8_PYLIBS,
    req_file: S8_REQ_FILE, req_exists: require('fs').existsSync(S8_REQ_FILE),
    state: s8RunState,
  });
});
app.post('/api/s8/refresh', async (req, res) => {
  try {
    const force = req.query.force === '1';
    const allowSingle = req.query.allow_single === '1';
    if (!force && !allowSingle && !s8IsStale()) {
      return res.json({ ok: true, skipped: true, reason: '数据已是最新', state: s8RunState });
    }
    const r = await s8RunRefresh({ allowSingle });
    res.json({ ok: true, triggered: true, result: r, state: s8RunState });
  } catch (e) {
    res.status(500).json({ ok: false, error: String((e && e.message) || e) });
  }
});


// ===== Supabase REST 访问层 =====

function supabaseConfigured() {
  const url = process.env.COZE_SUPABASE_URL;
  const key = process.env.COZE_SUPABASE_SERVICE_ROLE_KEY || process.env.COZE_SUPABASE_ANON_KEY;
  return !!(url && key);
}

// 调用 Supabase PostgREST（Node 20 自带 fetch，无需额外依赖）
async function sbRequest(pathname, options = {}) {
  const url = process.env.COZE_SUPABASE_URL;
  const key = process.env.COZE_SUPABASE_SERVICE_ROLE_KEY || process.env.COZE_SUPABASE_ANON_KEY;

  if (!url || !key) {
    throw new Error('Supabase 环境变量未配置 (COZE_SUPABASE_URL / COZE_SUPABASE_ANON_KEY)');
  }

  const res = await fetch(url + pathname, {
    method: options.method || 'GET',
    headers: {
      'apikey': key,
      'Authorization': 'Bearer ' + key,
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
    body: options.body,
  });

  const text = await res.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }

  if (!res.ok) {
    const msg = body && body.message ? body.message : ('HTTP ' + res.status);
    throw new Error(msg);
  }
  return body;
}

// 读取共享仓位数据行
async function fetchSharedRow(selectFields) {
  const rows = await sbRequest(
    `/rest/v1/portfolio_snapshots?data_key=eq.${SHARED_DATA_KEY}&select=${selectFields}`
  );
  return rows && rows.length ? rows[0] : null;
}

// 写入/更新共享仓位数据行（upsert）
async function upsertSharedRow(data) {
  return sbRequest('/rest/v1/portfolio_snapshots?on_conflict=data_key', {
    method: 'POST',
    headers: { 'Prefer': 'resolution=merge-duplicates,return=representation' },
    body: JSON.stringify({
      data_key: SHARED_DATA_KEY,
      data: data,
      updated_at: new Date().toISOString(),
    }),
  });
}

// ===== 备用后端：GitHub 私有仓库存储 =====
// 未配置 Supabase 时，用私有仓库中的单个 JSON 文件存放共享仓位数据
// 私有仓库访问凭证由部署运行时环境变量提供（变量名避开平台保留的 TOKEN 关键字校验）
const GH_TOKEN = process.env.PORTFOLIO_GH_AUTH;
const GH_REPO = process.env.PORTFOLIO_GH_REPO || 'meimisaki0/jy_tr_shengchan_193_data';
const GH_PATH = process.env.PORTFOLIO_GH_PATH || 'portfolio.json';

function githubConfigured() {
  return !!(GH_TOKEN && GH_REPO);
}

async function ghRequest(pathname, options = {}) {
  const res = await fetch('https://api.github.com' + pathname, {
    method: options.method || 'GET',
    headers: {
      'Authorization': 'Bearer ' + GH_TOKEN,
      'Accept': 'application/vnd.github+json',
      'User-Agent': 'portfolio-manager',
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
    body: options.body,
  });

  const text = await res.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }

  if (!res.ok) {
    const msg = body && body.message ? body.message : ('HTTP ' + res.status);
    throw new Error(msg);
  }
  return body;
}

// 读取数据文件（返回 sha 与内部字段）
async function ghReadFile() {
  const file = await ghRequest(`/repos/${GH_REPO}/contents/${GH_PATH}`);
  const raw = Buffer.from(file.content || '', 'base64').toString('utf8');
  const parsed = raw ? JSON.parse(raw) : {};
  return { sha: file.sha, data: parsed.data, updated_at: parsed.updated_at || null };
}

// 覆盖写入数据文件（自动带上当前 sha）
async function ghWriteFile(payload) {
  const current = await ghReadFile().catch(() => null);
  const body = {
    message: 'sync ' + new Date().toISOString(),
    content: Buffer.from(JSON.stringify(payload), 'utf8').toString('base64'),
  };
  if (current && current.sha) body.sha = current.sha;
  return ghRequest(`/repos/${GH_REPO}/contents/${GH_PATH}`, {
    method: 'PUT',
    body: JSON.stringify(body),
  });
}

// ===== 第三备用后端：上游同步服务 =====
// 未配置 Supabase / GitHub 凭证时，把仓位与历史读写转发到已配置好的同款服务
// 由部署运行时变量 PORTFOLIO_SYNC_UPSTREAM 指定（如已有在线站点的地址）
const UPSTREAM_BASE = String(process.env.PORTFOLIO_SYNC_UPSTREAM || '').trim().replace(/\/+$/, '');

function upstreamConfigured() {
  return /^https?:\/\//.test(UPSTREAM_BASE);
}

async function upstreamRequest(pathname, options = {}) {
  const res = await fetch(UPSTREAM_BASE + pathname, {
    method: options.method || 'GET',
    headers: {
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
    body: options.body,
  });

  const text = await res.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }

  if (!res.ok) {
    const msg = body && body.error ? body.error : ('HTTP ' + res.status);
    throw new Error(msg);
  }
  return body;
}

// 当前生效的存储后端
function storeBackend() {
  if (supabaseConfigured()) return 'supabase';
  if (githubConfigured()) return 'github';
  if (upstreamConfigured()) return 'upstream';
  return 'none';
}

// 统一读取：返回 { data, updated_at } 或 null
async function storeGet() {
  const backend = storeBackend();
  if (backend === 'supabase') {
    const row = await fetchSharedRow('data,updated_at');
    return row ? { data: row.data, updated_at: row.updated_at } : null;
  }
  if (backend === 'github') {
    const file = await ghReadFile();
    return file.data ? { data: file.data, updated_at: file.updated_at } : null;
  }
  if (backend === 'upstream') {
    const body = await upstreamRequest('/api/portfolio');
    return body && body.data ? { data: body.data, updated_at: body.updated_at || null } : null;
  }
  throw new Error('云端存储未配置');
}

// 统一写入：返回 { id, data_key, updated_at }
async function storePut(data) {
  const backend = storeBackend();
  if (backend === 'supabase') {
    const result = await upsertSharedRow(data);
    const row = result && result.length ? result[0] : null;
    return row ? { id: row.id, data_key: row.data_key, updated_at: row.updated_at } : null;
  }
  if (backend === 'github') {
    const updatedAt = new Date().toISOString();
    await ghWriteFile({ data: data, updated_at: updatedAt });
    return { id: null, data_key: SHARED_DATA_KEY, updated_at: updatedAt };
  }
  if (backend === 'upstream') {
    const result = await upstreamRequest('/api/portfolio', {
      method: 'POST',
      body: JSON.stringify({ data: data }),
    });
    return (result && result.data) || { id: null, data_key: SHARED_DATA_KEY, updated_at: null };
  }
  throw new Error('云端存储未配置');
}

// 统一清空
async function storeDelete() {
  const backend = storeBackend();
  if (backend === 'supabase') {
    await sbRequest(`/rest/v1/portfolio_snapshots?data_key=eq.${SHARED_DATA_KEY}`, {
      method: 'DELETE',
    });
    return;
  }
  if (backend === 'github') {
    await ghWriteFile({ data: null, updated_at: null });
    return;
  }
  if (backend === 'upstream') {
    await upstreamRequest('/api/portfolio', { method: 'DELETE' });
    return;
  }
  throw new Error('云端存储未配置');
}

// ===== 仓位历史 =====
// 存储按当前云端后端自动选择：
// - Supabase：复用 portfolio_snapshots 表，data_key 形如 hist:YYYY-MM-DD（元数据 hist:__meta__）
// - GitHub：旁路文件 history/YYYY-MM.json + history/meta.json
// 快照只保留仓位口径字段：标的、仓位、上限、档位、三大类上限、总金额、步长、子类占比、附加记录名称/金额
// 备注、时段、备忘录不进入快照
const HISTORY_DIR = 'history';
const HISTORY_META_PATH = 'history/meta.json';
const HISTORY_RETAIN_DAYS = 730;
const UNDO_TTL_MS = 24 * 3600 * 1000;
const MAX_FILL_DAYS = 730;
const BJ_OFFSET_MS = 8 * 3600 * 1000;
const HIST_KEY_PREFIX = 'hist:';
const HIST_META_KEY = 'hist:__meta__';
const HIST_TABLE_API = '/rest/v1/portfolio_snapshots';

function histKey(date) { return HIST_KEY_PREFIX + date; }
function historyBackend() {
  if (supabaseConfigured()) return 'supabase';
  if (githubConfigured()) return 'github';
  if (upstreamConfigured()) return 'upstream';
  return null;
}
function historyEnabled() { return historyBackend() !== null; }
function hrRound2(n) { return Math.round((Number(n) + Number.EPSILON) * 100) / 100; }
function bjDateStr(input) {
  const ms = input instanceof Date ? input.getTime() : (input == null ? Date.now() : Number(input));
  const t = new Date(ms + BJ_OFFSET_MS);
  return t.getUTCFullYear() + '-' + String(t.getUTCMonth() + 1).padStart(2, '0') + '-' + String(t.getUTCDate()).padStart(2, '0');
}
function parseDateStr(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s || ''));
  if (!m) return null;
  const y = +m[1], mo = +m[2], d = +m[3];
  const t = new Date(Date.UTC(y, mo - 1, d));
  if (t.getUTCFullYear() !== y || t.getUTCMonth() !== mo - 1 || t.getUTCDate() !== d) return null;
  return { y, m: mo, d };
}
function dateAdd(s, n) {
  const p = parseDateStr(s);
  if (!p) return null;
  return bjDateStr(Date.UTC(p.y, p.m - 1, p.d) + n * 86400000);
}
function monthOf(s) { return String(s || '').slice(0, 7); }
function prevMonth(month) {
  const p = month.split('-').map(Number);
  const t = new Date(Date.UTC(p[0], p[1] - 2, 1));
  return t.getUTCFullYear() + '-' + String(t.getUTCMonth() + 1).padStart(2, '0');
}
function nextMonth(month) {
  const p = month.split('-').map(Number);
  const t = new Date(Date.UTC(p[0], p[1], 1));
  return t.getUTCFullYear() + '-' + String(t.getUTCMonth() + 1).padStart(2, '0');
}
function isMonthEnd(dateStr) {
  const p = parseDateStr(dateStr);
  if (!p) return false;
  return new Date(Date.UTC(p.y, p.m, 0)).getUTCDate() === p.d;
}
function bjEndOfDay(dateStr) { return dateStr + 'T23:59:59+08:00'; }

function cleanNodeForSnapshot(n) {
  if (!n || typeof n !== 'object') return null;
  const slots = Array.isArray(n.slots) ? n.slots : [];
  const out = {
    id: n.id != null ? String(n.id) : '',
    symbol: String(n.symbol != null ? n.symbol : ''),
    posLimit: String(n.posLimit != null ? n.posLimit : ''),
    slots: [0, 1, 2].map(i => ({ pos: slots[i] && slots[i].pos != null ? String(slots[i].pos) : '' })),
    children: (Array.isArray(n.children) ? n.children : []).map(cleanNodeForSnapshot).filter(Boolean),
  };
  if (n.share != null) out.share = String(n.share);
  if (Array.isArray(n.vote)) out.vote = n.vote.map(String);
  if (n.gear != null) out.gear = String(n.gear);
  return out;
}
function cleanStateForSnapshot(st) {
  const src = (st && st.tree) || {};
  const lim = (st && st.limits) || {};
  const numOr = (v, d) => { const n = Number(v); return Number.isFinite(n) ? n : d; };
  return {
    version: 5,
    globalTotalForTree: numOr(st && st.globalTotalForTree, 0),
    positionStep: numOr(st && st.positionStep, 1),
    limits: { '1': numOr(lim['1'], 10), '2': numOr(lim['2'], 40), '3': numOr(lim['3'], 100) },
    cat1Mode: String((st && st.cat1Mode) || '1'),
    catHeaderInputs: (st && st.catHeaderInputs && typeof st.catHeaderInputs === 'object') ? st.catHeaderInputs : {},
    tree: {
      '1': (Array.isArray(src['1']) ? src['1'] : []).map(cleanNodeForSnapshot).filter(Boolean),
      '2': (Array.isArray(src['2']) ? src['2'] : []).map(cleanNodeForSnapshot).filter(Boolean),
      '3': (Array.isArray(src['3']) ? src['3'] : []).map(cleanNodeForSnapshot).filter(Boolean),
    },
    // 附加记录只保留名称与金额，文本与时段不进入快照
    excluded: (Array.isArray(st && st.excluded) ? st.excluded : []).map(r => ({
      id: String((r && r.id) || ''),
      symbol: String((r && r.symbol) || ''),
      amount: String((r && r.amount) || ''),
    })),
  };
}
function snapshotTotals(data) {
  const g = Number(data && data.globalTotalForTree) || 0;
  const out = { '1': 0, '2': 0, '3': 0, all: 0, amount: 0, nkoa: [0, 0, 0, 0] };
  const rowPos = n => {
    const slot = n && n.slots && n.slots[0];
    const raw = slot && slot.pos != null ? String(slot.pos).trim() : '';
    if (raw === '') return 0;
    const p = Number(raw.replace(/[%￥]/g, ''));
    return Number.isFinite(p) && p > 0 ? p : 0;
  };
  for (const c of ['1', '2', '3']) {
    let sp = 0, amt = 0;
    const arr = (data && data.tree && data.tree[c]) || [];
    for (const n of arr) {
      const slot = n && n.slots && n.slots[0];
      const raw = slot && slot.pos != null ? String(slot.pos).trim() : '';
      if (raw === '') continue;
      const p = Number(raw.replace(/[%￥]/g, ''));
      if (!Number.isFinite(p) || p < 0) continue;
      sp = hrRound2(sp + p);
      amt = hrRound2(amt + hrRound2(g * (p / 100)));
    }
    out[c] = sp;
    out.all = hrRound2(out.all + sp);
    out.amount = hrRound2(out.amount + amt);
  }
  // 大类 n/k/o/a：n = 短线第 1 行 + 中线第 1 大类 + 长线总量；k/o/a = 短线第 i 行 + 中线第 i 大类
  for (let i = 0; i < 4; i++) {
    const r1 = ((data && data.tree && data.tree['1']) || [])[i];
    const r2 = ((data && data.tree && data.tree['2']) || [])[i];
    const base = hrRound2(rowPos(r1) + rowPos(r2));
    out.nkoa[i] = i === 0 ? hrRound2(base + out['3']) : base;
  }
  return out;
}
function makeHistoryEntry(date, state, source, recovered) {
  const data = cleanStateForSnapshot(state);
  return {
    id: date,
    date: date,
    captured_at: new Date().toISOString(),
    source: source || 'auto',
    recovered: !!recovered,
    schema: 1,
    totals: snapshotTotals(data),
    data: data,
  };
}

async function ghJsonRequest(pathname, options = {}) {
  const res = await fetch('https://api.github.com' + pathname, {
    method: options.method || 'GET',
    headers: {
      'Authorization': 'Bearer ' + GH_TOKEN,
      'Accept': 'application/vnd.github+json',
      'User-Agent': 'portfolio-manager',
      'Content-Type': 'application/json',
    },
    body: options.body,
  });
  if (res.status === 404) return { status: 404, notFound: true };
  const text = await res.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }
  if (!res.ok) throw new Error(body && body.message ? body.message : ('HTTP ' + res.status));
  return { status: res.status, body: body };
}
async function ghReadJsonFile(contentPath) {
  const r = await ghJsonRequest(`/repos/${GH_REPO}/contents/${contentPath}`);
  if (r.notFound) return null;
  const b = r.body || {};
  const raw = Buffer.from(b.content || '', 'base64').toString('utf8');
  return { data: raw ? JSON.parse(raw) : null, sha: b.sha || null };
}
async function ghWriteJsonFile(contentPath, obj, sha) {
  const payload = {
    message: 'history ' + new Date().toISOString(),
    content: Buffer.from(JSON.stringify(obj), 'utf8').toString('base64'),
  };
  if (sha) payload.sha = sha;
  const r = await ghJsonRequest(`/repos/${GH_REPO}/contents/${contentPath}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
  const c = r.body && r.body.content;
  return c && c.sha ? c.sha : null;
}
async function ghDeleteContentFile(contentPath, sha) {
  await ghJsonRequest(`/repos/${GH_REPO}/contents/${contentPath}`, {
    method: 'DELETE',
    body: JSON.stringify({ message: 'prune history ' + new Date().toISOString(), sha: sha }),
  });
}

const histMonthCache = new Map();

// ===== Supabase 历史行读写（复用 portfolio_snapshots 表） =====
async function sbHistSelect(query) {
  return sbRequest(HIST_TABLE_API + '?' + query);
}
async function sbHistUpsert(rows) {
  if (!rows.length) return;
  await sbRequest(HIST_TABLE_API + '?on_conflict=data_key', {
    method: 'POST',
    headers: { 'Prefer': 'resolution=merge-duplicates,return=minimal' },
    body: JSON.stringify(rows),
  });
}
async function sbHistDeleteMonth(month) {
  await sbRequest(
    HIST_TABLE_API + '?data_key=gte.' + histKey(month + '-01') + '&data_key=lt.' + histKey(nextMonth(month) + '-01'),
    { method: 'DELETE' }
  );
}
function histMonthKey(month) { return histKey(month + '-01'); }
function histMonthUpper(month) { return histKey(nextMonth(month) + '-01'); }

async function readHistoryMonth(month, force) {
  if (!force && histMonthCache.has(month)) return histMonthCache.get(month);
  let entries = [];
  let sha = null;
  if (historyBackend() === 'supabase') {
    const rows = await sbHistSelect(
      'select=data_key,data&data_key=gte.' + histMonthKey(month) + '&data_key=lt.' + histMonthUpper(month) + '&order=data_key.asc'
    );
    entries = (Array.isArray(rows) ? rows : []).map(r => r && r.data).filter(e => e && e.date);
  } else {
    const file = await ghReadJsonFile(HISTORY_DIR + '/' + month + '.json');
    entries = Array.isArray(file && file.data) ? file.data.filter(e => e && e.date) : [];
    sha = file ? file.sha : null;
  }
  entries.sort((a, b) => a.date.localeCompare(b.date));
  const rec = { entries: entries, sha: sha };
  histMonthCache.set(month, rec);
  return rec;
}
async function writeHistoryMonth(month, entries, sha) {
  entries.sort((a, b) => a.date.localeCompare(b.date));
  if (historyBackend() === 'supabase') {
    // 先用最新数据判断是否有被移除的日期，有则整月重建，避免残留旧行
    const prev = await readHistoryMonth(month, true);
    const nextDates = new Set(entries.map(e => e.date));
    if (prev.entries.some(e => !nextDates.has(e.date))) await sbHistDeleteMonth(month);
    await sbHistUpsert(entries.map(e => ({
      data_key: histKey(e.date),
      data: e,
      updated_at: new Date().toISOString(),
    })));
    histMonthCache.set(month, { entries: entries, sha: null });
    return;
  }
  const newSha = await ghWriteJsonFile(HISTORY_DIR + '/' + month + '.json', entries, sha);
  histMonthCache.set(month, { entries: entries, sha: newSha });
}
async function upsertHistoryEntry(entry) {
  const month = monthOf(entry.date);
  if (historyBackend() === 'supabase') {
    await sbHistUpsert([{
      data_key: histKey(entry.date),
      data: entry,
      updated_at: new Date().toISOString(),
    }]);
    const rec = histMonthCache.get(month);
    if (rec) {
      const list = rec.entries.filter(e => e.date !== entry.date).concat([entry]);
      list.sort((a, b) => a.date.localeCompare(b.date));
      histMonthCache.set(month, { entries: list, sha: null });
    }
    return;
  }
  for (let attempt = 0; attempt < 2; attempt++) {
    const rec = await readHistoryMonth(month, attempt > 0);
    const list = rec.entries.filter(e => e.date !== entry.date).concat([entry]);
    try { await writeHistoryMonth(month, list, rec.sha); return; }
    catch (e) { if (attempt === 1) throw e; }
  }
}
async function findHistoryEntry(date) {
  if (historyBackend() === 'supabase') {
    const rows = await sbHistSelect('select=data&data_key=eq.' + histKey(date) + '&limit=1');
    const row = Array.isArray(rows) ? rows[0] : null;
    return row && row.data ? row.data : null;
  }
  const rec = await readHistoryMonth(monthOf(date));
  return rec.entries.find(e => e.date === date) || null;
}
async function readHistoryRange(from, to, knownMonths) {
  if (historyBackend() === 'supabase') {
    const rows = await sbHistSelect(
      'select=data&data_key=gte.' + histKey(from) + '&data_key=lte.' + histKey(to) + '&order=data_key.asc&limit=2000'
    );
    const out = (Array.isArray(rows) ? rows : []).map(r => r && r.data).filter(e => e && e.date && e.date >= from && e.date <= to);
    out.sort((a, b) => a.date.localeCompare(b.date));
    return out;
  }
  const out = [];
  const known = Array.isArray(knownMonths) ? new Set(knownMonths) : null;
  let cur = monthOf(from);
  const end = monthOf(to);
  let guard = 0;
  while (cur <= end && guard < 400) {
    if (!known || known.has(cur)) {
      const rec = await readHistoryMonth(cur);
      for (const e of rec.entries) if (e.date >= from && e.date <= to) out.push(e);
    }
    cur = nextMonth(cur);
    guard++;
  }
  out.sort((a, b) => a.date.localeCompare(b.date));
  return out;
}

// 列出已有历史月份（用于“全部历史”视图，避免逐月探测不存在的文件）
let histMonthListCache = { at: 0, months: [] };
async function listHistoryMonths() {
  if (Date.now() - histMonthListCache.at < 5 * 60 * 1000 && histMonthListCache.months.length) return histMonthListCache.months;
  let months = [];
  if (historyBackend() === 'supabase') {
    const rows = await sbHistSelect('select=data_key&data_key=like.' + HIST_KEY_PREFIX + '2*&order=data_key.asc&limit=2000');
    const set = new Set();
    (Array.isArray(rows) ? rows : []).forEach(r => {
      const key = String((r && r.data_key) || '');
      const m = /^hist:(\d{4}-\d{2})-\d{2}$/.exec(key);
      if (m) set.add(m[1]);
    });
    months = Array.from(set).sort();
  } else {
    const r = await ghJsonRequest(`/repos/${GH_REPO}/contents/${HISTORY_DIR}`);
    const files = Array.isArray(r.body) ? r.body : [];
    months = files
      .map(f => { const m = /^(\d{4}-\d{2})\.json$/.exec((f && f.name) || ''); return m ? m[1] : null; })
      .filter(Boolean)
      .sort();
  }
  histMonthListCache = { at: Date.now(), months: months };
  return months;
}
async function deleteHistoryMonth(month) {
  if (historyBackend() === 'supabase') {
    await sbHistDeleteMonth(month);
    histMonthCache.delete(month);
    return;
  }
  const rec = await readHistoryMonth(month, true);
  if (rec.sha) await ghDeleteContentFile(HISTORY_DIR + '/' + month + '.json', rec.sha);
  histMonthCache.delete(month);
}
async function readHistoryMeta() {
  if (historyBackend() === 'supabase') {
    const rows = await sbHistSelect('select=data&data_key=eq.' + HIST_META_KEY + '&limit=1');
    const row = Array.isArray(rows) ? rows[0] : null;
    const data = row && row.data && typeof row.data === 'object' ? row.data : {};
    return { data: data, sha: null };
  }
  const file = await ghReadJsonFile(HISTORY_META_PATH);
  return { data: (file && file.data && typeof file.data === 'object') ? file.data : {}, sha: file ? file.sha : null };
}
async function updateHistoryMeta(mutator) {
  if (historyBackend() === 'supabase') {
    for (let attempt = 0; attempt < 2; attempt++) {
      const meta = await readHistoryMeta();
      mutator(meta.data);
      try {
        await sbHistUpsert([{ data_key: HIST_META_KEY, data: meta.data, updated_at: new Date().toISOString() }]);
        return;
      } catch (e) { if (attempt === 1) throw e; }
    }
    return;
  }
  for (let attempt = 0; attempt < 2; attempt++) {
    const meta = await readHistoryMeta();
    mutator(meta.data);
    try { await ghWriteJsonFile(HISTORY_META_PATH, meta.data, meta.sha); return; }
    catch (e) { if (attempt === 1) throw e; }
  }
}

// 连续缺失的日期用上一条仓位数据补齐（每天必须有一个点）
let lastFillCheckAt = 0;
async function ensureHistoryFilled() {
  if (!historyEnabled()) return;
  if (historyBackend() === 'upstream') return;
  if (Date.now() - lastFillCheckAt < 10 * 60 * 1000) return;
  lastFillCheckAt = Date.now();
  const yesterday = dateAdd(bjDateStr(), -1);
  let latest = null;
  let month = monthOf(yesterday);
  for (let i = 0; i < 25 && !latest; i++) {
    const rec = await readHistoryMonth(month);
    const cands = rec.entries.filter(e => e.date <= yesterday);
    if (cands.length) latest = cands[cands.length - 1];
    month = prevMonth(month);
  }
  if (!latest || !latest.data) return;
  const missing = [];
  let cur = dateAdd(latest.date, 1);
  while (cur && cur <= yesterday && missing.length < MAX_FILL_DAYS) {
    missing.push(cur);
    cur = dateAdd(cur, 1);
  }
  if (!missing.length) return;
  const byMonth = new Map();
  for (const d of missing) {
    const m = monthOf(d);
    if (!byMonth.has(m)) byMonth.set(m, []);
    byMonth.get(m).push(d);
  }
  for (const [m, days] of byMonth) {
    const rec = await readHistoryMonth(m);
    const map = new Map(rec.entries.map(e => [e.date, e]));
    for (const d of days) {
      map.set(d, {
        id: d,
        date: d,
        captured_at: bjEndOfDay(d),
        source: 'auto',
        recovered: true,
        schema: 1,
        totals: latest.totals,
        data: latest.data,
      });
    }
    await writeHistoryMonth(m, Array.from(map.values()), rec.sha);
  }
}

// 每天最多记录一次；force 时立即覆盖
let lastCapture = { date: '', at: 0 };
async function captureHistoryToday(data, source, force) {
  if (!historyEnabled() || !data) return null;
  if (historyBackend() === 'upstream') return null;
  const date = bjDateStr();
  const now = Date.now();
  if (!force && lastCapture.date === date && now - lastCapture.at < 60 * 1000) return null;
  const entry = makeHistoryEntry(date, data, source, false);
  await upsertHistoryEntry(entry);
  lastCapture = { date: date, at: now };
  maybePruneHistory().catch(() => {});
  return entry;
}

// 保留 730 天；更早的月份只保留每月最后一天（每月执行一次）
let lastPruneDay = '';
async function maybePruneHistory() {
  if (!historyEnabled()) return;
  if (historyBackend() === 'upstream') return;
  const today = bjDateStr();
  if (lastPruneDay === today) return;
  lastPruneDay = today;
  const meta = await readHistoryMeta();
  if (meta.data.last_prune && monthOf(meta.data.last_prune) === monthOf(today)) return;
  const cutoffMonth = monthOf(dateAdd(today, -HISTORY_RETAIN_DAYS));
  const months = await listHistoryMonths();
  for (const m of months) {
    if (m >= cutoffMonth) continue;
    const rec = await readHistoryMonth(m, true);
    const kept = rec.entries.filter(e => isMonthEnd(e.date));
    if (kept.length === rec.entries.length) continue;
    if (!kept.length) {
      await deleteHistoryMonth(m);
    } else {
      await writeHistoryMonth(m, kept, rec.sha);
    }
  }
  histMonthListCache = { at: 0, months: [] };
  await updateHistoryMeta(d => { d.last_prune = today; }).catch(() => {});
}

// ===== API 路由 =====

// 获取应用版本信息
app.get('/api/version', (req, res) => {
  res.json({
    success: true,
    version: '3.0.2',
    cloud_sync: storeBackend() !== 'none',
    sync_backend: storeBackend(),
    history_enabled: historyEnabled(),
    history_backend: historyBackend() || 'none',
    sync_mode: 'shared',
    timestamp: Date.now(),
  });
});

// 获取共享仓位数据（所有设备读同一条记录）
async function handlePortfolioGet(req, res) {
  try {
    const row = await storeGet();

    if (!row) {
      return res.json({ success: true, data: null, updated_at: null });
    }

    // 打开页面即持续记录/覆盖当天快照（60 秒节流）
    captureHistoryToday(row.data, 'auto', false).catch(e => console.warn('[history] capture:', e.message));
    res.json({ success: true, data: row.data, updated_at: row.updated_at });
  } catch (e) {
    console.error('[API] GET /api/portfolio 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
}

// 上传/更新共享仓位数据（upsert，所有设备写同一条记录）
async function handlePortfolioPost(req, res) {
  try {
    const { data } = req.body;
    if (!data) {
      return res.status(400).json({ success: false, error: '缺少 data' });
    }

    const saved = await storePut(data);

    // 每次改动都覆盖当天快照（60 秒节流，最后一次打开/改动为准）
    captureHistoryToday(data, 'auto', false).catch(e => console.warn('[history] capture:', e.message));
    res.json({
      success: true,
      data: saved,
    });
  } catch (e) {
    console.error('[API] POST /api/portfolio 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
}

// 注册共享数据路由：Express API 路径 + 前端 Edge Function 兼容路径
// （前端 CloudSync 模块调用 /sb-api/functions/v1/portfolio-api）
app.get('/api/portfolio', handlePortfolioGet);
app.post('/api/portfolio', handlePortfolioPost);
app.get('/sb-api/functions/v1/portfolio-api', handlePortfolioGet);
app.post('/sb-api/functions/v1/portfolio-api', handlePortfolioPost);

// 获取云端数据的更新时间（用于冲突检测，轻量查询）
app.get('/api/portfolio/meta', async (req, res) => {
  try {
    const row = await storeGet();
    res.json({ success: true, updated_at: row ? row.updated_at : null });
  } catch (e) {
    console.error('[API] GET /api/portfolio/meta 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

// 删除共享数据
app.delete('/api/portfolio', async (req, res) => {
  try {
    await storeDelete();
    res.json({ success: true });
  } catch (e) {
    console.error('[API] DELETE /api/portfolio 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

// 兼容旧版前端路由（带 device_id 的请求重定向到共享接口）
app.get('/api/portfolio/:device_id', async (req, res) => {
  try {
    const row = await storeGet();
    res.json({ success: true, data: row ? row.data : null, updated_at: row ? row.updated_at : null });
  } catch (e) {
    console.error('[API] GET /api/portfolio/:device_id 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

app.post('/api/portfolio/:device_id', async (req, res) => {
  try {
    const { data } = req.body;
    if (!data) {
      return res.status(400).json({ success: false, error: '缺少 data' });
    }

    const saved = await storePut(data);
    res.json({
      success: true,
      data: saved,
    });
  } catch (e) {
    console.error('[API] POST /api/portfolio/:device_id 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

// ===== 仓位历史 API =====
function historyUnavailable(res) {
  res.status(503).json({ success: false, error: '历史功能需要 Supabase、GitHub 或上游同步服务后端' });
  return false;
}

// 上游后端：历史接口统一转发到上游服务
app.use('/api/history', async (req, res, next) => {
  if (historyBackend() !== 'upstream') return next();
  try {
    const body = await upstreamRequest(req.originalUrl, {
      method: req.method,
      body: req.method === 'GET' || req.method === 'HEAD' ? undefined : JSON.stringify(req.body || {}),
    });
    res.json(body);
  } catch (e) {
    console.error('[API] 历史代理异常:', e.message);
    res.status(502).json({ success: false, error: '上游同步服务不可用: ' + e.message });
  }
});

app.get('/api/history/undo', async (req, res) => {
  if (!historyEnabled()) return historyUnavailable(res);
  try {
    const meta = await readHistoryMeta();
    const undo = meta.data && meta.data.undo;
    if (!undo || !undo.data || Number(undo.expires_at) <= Date.now()) {
      return res.json({ success: true, undo: null });
    }
    res.json({ success: true, undo: undo });
  } catch (e) {
    console.error('[API] GET /api/history/undo 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

// 恢复前保存当前仓位为撤销点（24 小时有效，覆盖旧撤销点）
app.post('/api/history/undo', async (req, res) => {
  if (!historyEnabled()) return historyUnavailable(res);
  try {
    const state = req.body && req.body.state;
    if (!state) return res.status(400).json({ success: false, error: '缺少 state' });
    const cleaned = cleanStateForSnapshot(state);
    const now = Date.now();
    const payload = {
      created_at: new Date(now).toISOString(),
      expires_at: now + UNDO_TTL_MS,
      totals: snapshotTotals(cleaned),
      data: cleaned,
    };
    await updateHistoryMeta(d => { d.undo = payload; });
    res.json({ success: true, expires_at: payload.expires_at, totals: payload.totals });
  } catch (e) {
    console.error('[API] POST /api/history/undo 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

app.delete('/api/history/undo', async (req, res) => {
  if (!historyEnabled()) return historyUnavailable(res);
  try {
    await updateHistoryMeta(d => { d.undo = null; });
    res.json({ success: true });
  } catch (e) {
    console.error('[API] DELETE /api/history/undo 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

// 手动/页面离开时记录当天快照
app.post('/api/history/capture', async (req, res) => {
  if (!historyEnabled()) return historyUnavailable(res);
  try {
    let data = req.body && req.body.state;
    if (!data) {
      const row = await storeGet();
      data = row ? row.data : null;
    }
    if (!data) return res.status(400).json({ success: false, error: '暂无可记录的仓位数据' });
    await ensureHistoryFilled().catch(() => {});
    const entry = await captureHistoryToday(
      data,
      (req.body && req.body.source) || 'auto',
      !!(req.body && req.body.force)
    );
    res.json({
      success: true,
      throttled: !entry,
      entry: entry ? { date: entry.date, totals: entry.totals, source: entry.source } : null,
    });
  } catch (e) {
    console.error('[API] POST /api/history/capture 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

// 历史列表（默认最近 90 天；full=1 返回完整仓位用于按大类绘图；all=1 返回全部历史）
app.get('/api/history', async (req, res) => {
  if (!historyEnabled()) return historyUnavailable(res);
  try {
    const today = bjDateStr();
    let to = parseDateStr(req.query.to) ? String(req.query.to) : today;
    if (to > today) to = today;
    const all = req.query.all === '1';
    let from;
    let knownMonths = null;
    if (all) {
      knownMonths = await listHistoryMonths().catch(() => []);
      from = knownMonths.length ? knownMonths[0] + '-01' : dateAdd(to, -89);
      if (from > to) from = dateAdd(to, -89);
    } else {
      from = parseDateStr(req.query.from) ? String(req.query.from) : dateAdd(to, -89);
      if (from > to) return res.status(400).json({ success: false, error: 'from 不能晚于 to' });
      if (from < dateAdd(to, -HISTORY_RETAIN_DAYS)) from = dateAdd(to, -HISTORY_RETAIN_DAYS);
    }
    const full = req.query.full === '1';
    await ensureHistoryFilled().catch(() => {});
    const entries = await readHistoryRange(from, to, knownMonths);
    res.json({
      success: true,
      from: from,
      to: to,
      entries: entries.map(e => full ? e : ({
        date: e.date,
        captured_at: e.captured_at,
        source: e.source,
        recovered: !!e.recovered,
        totals: e.data
          ? Object.assign({}, e.totals, { nkoa: snapshotTotals(e.data).nkoa })
          : e.totals,
      })),
    });
  } catch (e) {
    console.error('[API] GET /api/history 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

// 单日完整快照
app.get('/api/history/:date', async (req, res) => {
  if (!historyEnabled()) return historyUnavailable(res);
  try {
    const date = String(req.params.date || '');
    if (!parseDateStr(date)) return res.status(400).json({ success: false, error: '日期格式应为 YYYY-MM-DD' });
    const entry = await findHistoryEntry(date);
    if (!entry) return res.status(404).json({ success: false, error: '该日无快照' });
    res.json({ success: true, entry: entry });
  } catch (e) {
    console.error('[API] GET /api/history/:date 异常:', e.message);
    res.status(500).json({ success: false, error: '服务器错误: ' + e.message });
  }
});

// SPA 兜底：所有未匹配的路由返回 index.html
app.get('/{*splat}', (req, res) => {
  res.sendFile(path.join(__dirname, 'index.html'));
});

app.listen(PORT, '0.0.0.0', () => {
  console.log(`[仓位管理器] 服务器已启动: http://0.0.0.0:${PORT}`);
  console.log(`[仓位管理器] 云端同步: ${storeBackend() !== 'none' ? '已启用 (后端: ' + storeBackend() + ' · 共享模式)' : '未启用 (环境变量缺失)'}`);
  // S8 自动刷新：端口先监听，再后台刷新，绝不阻塞启动；冷启动立即拉一次最新收盘
  setTimeout(() => {
    s8RunRefresh({ allowSingle: false }).then(r => {
      s8RunState.boot_pending = false;
      console.log('[s8] 开机刷新:', r.ok ? '成功' : ('失败 ' + (r.error || '')));
    }).catch(e => { s8RunState.boot_pending = false; console.error('[s8] 开机刷新异常:', e.message); });
    setInterval(s8ScheduleTick, S8_REFRESH_INTERVAL_MS);
    s8RunState.next_check = new Date(Date.now() + S8_REFRESH_INTERVAL_MS).toISOString();
  }, 3000);
});

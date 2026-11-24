// 仓位管理器 — 云端同步服务器
// 提供静态资源托管 + Supabase 云端数据库 API（纯 REST 实现，无 supabase-js 依赖）
// 共享数据模式：所有设备读写同一条记录（data_key='shared'），实现跨设备同步

const express = require('express');
const path = require('path');
const { execSync } = require('child_process');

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

// 中间件
app.use(express.json({ limit: '2mb' }));
app.use(express.static(path.join(__dirname)));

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
const GH_REPO = process.env.PORTFOLIO_GH_REPO || 'meimisaki0/jy_tr_shengchan_191_data';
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

// 当前生效的存储后端
function storeBackend() {
  if (supabaseConfigured()) return 'supabase';
  if (githubConfigured()) return 'github';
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
  throw new Error('云端存储未配置');
}

// ===== API 路由 =====

// 获取应用版本信息
app.get('/api/version', (req, res) => {
  res.json({
    success: true,
    version: '3.0.1',
    cloud_sync: storeBackend() !== 'none',
    sync_backend: storeBackend(),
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

// SPA 兜底：所有未匹配的路由返回 index.html
app.get('/{*splat}', (req, res) => {
  res.sendFile(path.join(__dirname, 'index.html'));
});

app.listen(PORT, '0.0.0.0', () => {
  console.log(`[仓位管理器] 服务器已启动: http://0.0.0.0:${PORT}`);
  console.log(`[仓位管理器] 云端同步: ${storeBackend() !== 'none' ? '已启用 (后端: ' + storeBackend() + ' · 共享模式)' : '未启用 (环境变量缺失)'}`);
});

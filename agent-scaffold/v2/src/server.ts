import express from 'express';
import * as http from 'http';
import * as fs from 'fs';
import * as path from 'path';
import * as net from 'net';
import {
  DEFAULT_BASE_URL, DEFAULT_MODEL, DEFAULT_VISION_MODEL, VERSION, ENV_PATH, ENV_CANDIDATES, maskKey, resolveUseMock, sanitizeApiKey,
} from './config';
import { initMemory, ensureConversation, renameConversation, addMessage, getRecentHistory, getConversationMessages, listConversations, getAllFacts, resetMemory, storageMode, orphanUserCutIndex, deleteMessagesFrom, listLlmLogs } from './memory';
import { runAgent } from './agent/engine';
import { listTools } from './skills';
import { getWorkDir } from './tools';

/**
 * /chat 双超时（毫秒）：
 *  - IDLE：距上一个 SSE 事件超过该时长（LLM 卡死/工具挂起）→ 中断。事件持续流动即不断续期，
 *    coding 多步任务（写文件/跑命令）可能远超旧版 120s 硬上限，不再用「总时长」一刀切。
 *  - ABSOLUTE：单次请求绝对上限，防无限流。
 */
const CHAT_IDLE_TIMEOUT_MS = parseInt(process.env.CHAT_IDLE_TIMEOUT_MS || '180000', 10);
const TOTAL_TIMEOUT_MS = parseInt(process.env.CHAT_TIMEOUT_MS || '600000', 10);

function pickPort(preferred: number, maxTry = 20): Promise<number> {
  return new Promise((resolve) => {
    const tryOnce = (p: number) => {
      const s = net.createServer();
      s.once('error', () => (p < preferred + maxTry ? tryOnce(p + 1) : resolve(preferred)));
      s.once('listening', () => s.close(() => resolve(p)));
      s.listen(p, '0.0.0.0');
    };
    tryOnce(preferred);
  });
}

function parseEnvFile(p: string): Record<string, string> {
  const out: Record<string, string> = {};
  if (!fs.existsSync(p)) return out;
  for (const line of fs.readFileSync(p, 'utf-8').split('\n')) {
    const s = line.trim();
    if (!s || s.startsWith('#') || !s.includes('=')) continue;
    const i = s.indexOf('=');
    out[s.slice(0, i).trim()] = s.slice(i + 1).trim();
  }
  return out;
}

/**
 * 逐个候选路径尝试写入，返回最终成功的路径。
 * Windows 受控环境下对 AppData 写入可能抛 EPERM，必须回退而不是让接口 500。
 */
function writeEnvFile(values: Record<string, string>): string {
  const lines = ['# Mini Agent Workbench V2 大模型配置（由界面设置自动保存）。'];
  for (const [k, v] of Object.entries(values)) lines.push(`${k}=${v}`);
  const content = lines.join('\n') + '\n';
  const errors: string[] = [];
  for (const p of [ENV_PATH, ...ENV_CANDIDATES]) {
    try {
      fs.mkdirSync(path.dirname(p), { recursive: true });
      fs.writeFileSync(p, content, 'utf-8');
      return p;
    } catch (e: any) {
      errors.push(`${p}: ${e?.code || e?.message}`);
    }
  }
  throw new Error('所有候选路径均不可写 -> ' + errors.join(' | '));
}

export async function startServer(): Promise<http.Server> {
  initMemory();
  const app = express();
  app.use(express.json());
  app.use((_req, res, next) => { res.header('Access-Control-Allow-Origin', '*'); res.header('Access-Control-Allow-Headers', '*'); res.header('Access-Control-Allow-Methods', '*'); next(); });

  // 静态前端（Electron 窗口直接 loadURL 这个端口，必须能拿到 index.html）
  // 打包后 frontend 走 asarUnpack 解包到真实文件系统 app.asar.unpacked/frontend，
  // 因为 express.static 在 asar 虚拟路径下不可靠（serve-static 对 asar 的 fs 操作会 404/ENOENT）。
  // 优先用解包后的真实路径；dev 态（process.resourcesPath 不存在）直接回退 __dirname/.. 真实目录。
  const unpackedFrontend = process.resourcesPath
    ? path.join(process.resourcesPath, 'app.asar.unpacked', 'frontend')
    : path.join(__dirname, '..', 'frontend');
  const frontendRoot = fs.existsSync(unpackedFrontend)
    ? unpackedFrontend
    : path.join(__dirname, '..', 'frontend');
  console.log(`[static] frontendRoot=${frontendRoot} exists=${fs.existsSync(frontendRoot)}`);
  app.use(express.static(frontendRoot));

  // 工具列表：前端初始化时单独 GET /api/tools 用来填工具下拉；不能只塞在 server-info 里
  app.get('/api/tools', (_req, res) => {
    res.json({ ok: true, tools: listTools() });
  });

  app.get('/api/server-info', (_req, res) => {
    const mock = resolveUseMock();
    res.json({
      ok: true,
      version: VERSION,
      backend_url: `http://127.0.0.1:${PORT}`,
      use_mock: mock.useMock,
      use_mock_reason: mock.reason,
      // has_api_key 必须用消毒后的真值判断，否则 .env 里残留 "null" 会显示「已配置」→ 与引擎 401 打架
      has_api_key: !!sanitizeApiKey(process.env.OPENAI_API_KEY),
      api_key_invalid: !!process.env.OPENAI_API_KEY && !sanitizeApiKey(process.env.OPENAI_API_KEY),
      api_key_masked: maskKey(process.env.OPENAI_API_KEY || ''),
      base_url: process.env.OPENAI_BASE_URL || DEFAULT_BASE_URL,
      model: process.env.MODEL || DEFAULT_MODEL,
      vision_model: process.env.VISION_MODEL || DEFAULT_VISION_MODEL,
      default_base_url: DEFAULT_BASE_URL,
      default_model: DEFAULT_MODEL,
      default_vision_model: DEFAULT_VISION_MODEL,
      storage_mode: storageMode(),
      env_path: ENV_PATH,
      work_dir: getWorkDir(),
      max_steps: parseInt(process.env.MAX_STEPS || '12', 10),
      tools: listTools(),
    });
  });

  // Electron 原生「选择文件夹」对话框（纯 node 环境无 dialog 时返回 ok:false，前端回退手输）
  app.get('/api/pick-dir', async (_req, res) => {
    try {
      const electron = require('electron');
      const dialog = electron?.dialog;
      if (!dialog) return res.json({ ok: false, message: '当前运行环境无原生对话框，请手动输入路径' });
      const { BrowserWindow } = electron;
      const win = BrowserWindow?.getAllWindows?.()[0];
      const r = win
        ? await dialog.showOpenDialog(win, { title: '选择工作目录', properties: ['openDirectory', 'createDirectory'] })
        : await dialog.showOpenDialog({ title: '选择工作目录', properties: ['openDirectory', 'createDirectory'] });
      if (r.canceled || !r.filePaths?.length) return res.json({ ok: false, canceled: true });
      res.json({ ok: true, path: r.filePaths[0] });
    } catch (e: any) {
      res.json({ ok: false, message: String(e?.message || e) });
    }
  });

  // 设置工作目录：校验/自动创建 → 热更新 process.env.WORK_DIR → 持久化到 .env
  app.post('/api/workdir', (req, res) => {
    const p = String(req.body?.path || '').trim();
    if (!p) return res.json({ ok: false, message: '路径为空' });
    let resolved: string;
    try { resolved = path.resolve(p); } catch { return res.json({ ok: false, message: '路径非法' }); }
    try {
      fs.mkdirSync(resolved, { recursive: true });
      if (!fs.statSync(resolved).isDirectory()) throw new Error('不是目录');
    } catch (e: any) {
      return res.json({ ok: false, message: '目录不可用: ' + (e?.message || e) });
    }
    process.env.WORK_DIR = resolved.replace(/\\/g, '/');
    let persisted = false;
    try {
      const values = parseEnvFile(ENV_PATH);
      values.WORK_DIR = process.env.WORK_DIR!;
      writeEnvFile(values);
      persisted = true;
    } catch {}
    res.json({ ok: true, work_dir: getWorkDir(), message: persisted ? '工作目录已更新并持久化' : '工作目录已更新（本次运行生效）' });
  });

  app.post('/api/config', (req, res) => {
    const body = req.body || {};
    const values = parseEnvFile(ENV_PATH);
    // 铁律：空值/占位值（null / '' / 'null' / 'undefined' / 过短）一律「保留原值」，
    // 绝不能写进 .env —— 历史上前端未填 Key 时传 null，把字面量 "null" 写成 Key，导致全部请求 401。
    const KEY_NULLISH = (v: any) => v === undefined || v === null || String(v).trim() === '';
    const skipped: string[] = [];
    const ak = KEY_NULLISH(body.api_key) ? '' : String(body.api_key).trim();
    if (ak) {
      if (sanitizeApiKey(ak)) values.OPENAI_API_KEY = ak;
      else skipped.push('OPENAI_API_KEY（值无效，已保留原值）');
    } else {
      skipped.push('OPENAI_API_KEY（未填写，已保留原值）');
    }
    if (!KEY_NULLISH(body.base_url)) values.OPENAI_BASE_URL = String(body.base_url).trim();
    if (!KEY_NULLISH(body.model)) values.MODEL = String(body.model).trim();
    if (!KEY_NULLISH(body.vision_model)) values.VISION_MODEL = String(body.vision_model).trim();
    if (body.use_mock !== undefined) values.USE_MOCK = body.use_mock ? '1' : '0';
    if (body.max_steps !== undefined && body.max_steps > 0) values.MAX_STEPS = String(body.max_steps);
    let savedTo = '';
    try {
      savedTo = writeEnvFile(values);
    } catch (e: any) {
      // 不 500：把可写性与原因回给前端，便于用户换目录或检查权限
      return res.json({ ok: false, message: '配置写入失败：' + (e?.message || String(e)), env_path: ENV_PATH, candidates: ENV_CANDIDATES });
    }
    // 运行时热更新（下次请求生效）
    for (const [k, v] of Object.entries(values)) process.env[k] = v;
    const extra = skipped.length ? `；${skipped.join('、')}` : '';
    res.json({ ok: true, message: `配置已保存，下次启动自动加载；当前进程立即生效${extra}。`, env_path: savedTo, has_api_key: !!sanitizeApiKey(values.OPENAI_API_KEY || process.env.OPENAI_API_KEY) });
  });

  app.post('/chat', async (req, res) => {
    const message = req.body?.message || '';
    // 多模态附件：[{data:'data:image/png;base64,...', name?, mime?}]
    // 入库时只存 text，图片作为当轮 multimodal content 临时注入 engine（不进 history，避免 SQLite 巨型化）
    const rawImages = Array.isArray(req.body?.images) ? req.body.images : [];
    const images = rawImages
      .filter((x: any) => x && typeof x.data === 'string' && x.data.startsWith('data:'))
      // 单张 8MB 上限（base64 体积约为原文件 4/3），多图总 32MB 上限；超出丢弃避免 OOM
      .slice(0, 8)
      .filter((x: any) => x.data.length <= 8 * 1024 * 1024);
    if (images.length < rawImages.length) {
      console.warn(`[chat] 丢弃 ${rawImages.length - images.length} 个过大/非法图片附件`);
    }
    const convId = req.body?.conv_id || 'default';
    ensureConversation(convId);
    // 首条消息自动命名会话（对标 WorkBuddy 会话列表）
    renameConversation(convId, message.replace(/\s+/g, ' ').slice(0, 24));
    addMessage(convId, 'user', message);
    res.setHeader('Content-Type', 'text/event-stream');
    res.setHeader('Cache-Control', 'no-cache');
    res.setHeader('Connection', 'keep-alive');
    res.setHeader('X-Accel-Buffering', 'no');
    // 首包：立刻建立响应头，避免首帧前长时间挂起导致客户端拿到 HTTP 000
    res.write(`data: ${JSON.stringify({ type: 'start', conv_id: convId })}\n\n`);
    if (typeof res.flushHeaders === 'function') res.flushHeaders();

    const history = getRecentHistory(convId, 20);
    let assistant = '';
    // 双超时兜底：事件活动即续期（空闲 IDLE 阈值才中断），另有绝对上限防无限流
    let finished = false;
    let lastActive = Date.now();
    const startTs = Date.now();
    const guard = setInterval(() => {
      if (finished) return;
      const idle = Date.now() - lastActive;
      const total = Date.now() - startTs;
      if (idle > CHAT_IDLE_TIMEOUT_MS || total > TOTAL_TIMEOUT_MS) {
        try {
          const why = idle > CHAT_IDLE_TIMEOUT_MS
            ? `空闲超时（${Math.round(CHAT_IDLE_TIMEOUT_MS / 1000)}s 无响应），已中断`
            : `执行超时（${Math.round(TOTAL_TIMEOUT_MS / 1000)}s 上限），已中断`;
          res.write(`data: ${JSON.stringify({ type: 'error', text: why })}\n\n`);
          res.end();
        } catch {}
        finished = true;
        clearInterval(guard);
      }
    }, 5000);
    try {
      for await (const evt of runAgent(message, convId, history, images)) {
        lastActive = Date.now();
        if (evt.type === 'token' || evt.type === 'token_delta') assistant += evt.text;
        res.write(`data: ${JSON.stringify(evt)}\n\n`);
      }
    } catch (e: any) {
      res.write(`data: ${JSON.stringify({ type: 'error', text: e?.message || String(e) })}\n\n`);
    }
    clearInterval(guard);
    if (assistant.trim()) addMessage(convId, 'assistant', assistant);
    // 空响应兜底后自愈：物理删除 SQLite 中末尾孤立 user 配对，让下次发新 prompt 干净起步
    // （触发条件：本轮 assistant 为空，且 messages 数量 > 0）
    if (!assistant.trim()) {
      const all = getConversationMessages(convId);
      const cutIdx = orphanUserCutIndex(all);
      if (cutIdx < all.length) {
        const removed = deleteMessagesFrom(convId, cutIdx);
        if (removed > 0) console.log(`[memory] 已清理 ${convId} 末尾 ${removed} 条孤立 user 消息（空响应兜底）`);
      }
    }
    if (!finished) { finished = true; res.end(); }
  });

  app.get('/api/memory', (_req, res) => {
    res.json({ ok: true, conversations: listConversations(), facts: getAllFacts(), storage_mode: storageMode() });
  });

  app.get('/api/memory/conv/:id', (req, res) => {
    res.json({ ok: true, conv_id: req.params.id, messages: getConversationMessages(req.params.id) });
  });

  // LLM 调用留痕列表（模型地址 + token 消耗），?limit=N 控制条数，默认 100
  app.get('/api/llm/logs', (req, res) => {
    const limit = parseInt(String(req.query.limit || '100'), 10) || 100;
    res.json({ ok: true, logs: listLlmLogs(limit) });
  });

  app.post('/api/memory/reset', (_req, res) => {
    resetMemory();
    res.json({ ok: true, message: '记忆已重置' });
  });

  const PORT = await pickPort(parseInt(process.env.MINIAGENT_PORT || '8000', 10));
  (global as any).PORT = PORT;
  process.env.MINIAGENT_PORT = String(PORT);
  const server = app.listen(PORT, '127.0.0.1', () => {
    console.log(`✅ Mini Agent Workbench V2 已启动: http://127.0.0.1:${PORT}  (存储:${storageMode()})`);
  });
  // pickPort 探测与实际监听之间存在竞态：极端情况下仍可能 EADDRINUSE，不兜底会让主进程无声崩溃
  server.on('error', (e: any) => {
    console.error(`❌ 端口 ${PORT} 监听失败:`, e?.message || e);
    process.exit(1);
  });
  return server;
}

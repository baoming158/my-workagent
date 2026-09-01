import * as fs from 'fs';
import * as path from 'path';
import { APP_SUPPORT_DIR } from './config';

/**
 * 持久记忆模块（对标 WorkBuddy 的 better-sqlite3 本地持久化）。
 * 优先用 SQLite；若 better-sqlite3 不可用（如未编译），自动回退 JSON 文件存储，保证服务可启动。
 *
 * 表/结构：
 *  - conversations(id, title, created_at)        会话
 *  - messages(id, conv_id, role, content, ts)    跨轮对话历史（解决"每次从零"）
 *  - memory_facts(key, value, updated_at)        长期用户偏好/事实
 *  - tool_logs(id, ts, tool, args, result, ok)   工具调用审计（对标 WorkBuddy 审计留痕）
 *  - llm_logs(id, ts, conv_id, question, model, base_url, prompt_tokens, completion_tokens,
 *             total_tokens, duration_ms, ok, error)   每次 LLM 调用留痕（模型地址 + token 消耗）
 */

let db: any = null;
let useJson = false;
const jsonPath = path.join(APP_SUPPORT_DIR, 'memory.json');
let json: any = { conversations: {}, facts: {}, toolLogs: [], llmLogs: [] };

export function initMemory() {
  try {
    const Database = require('better-sqlite3');
    db = new Database(path.join(APP_SUPPORT_DIR, 'memory.db'));
    db.exec(`
      CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY, title TEXT, created_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conv_id TEXT, role TEXT, content TEXT, ts INTEGER
      );
      CREATE TABLE IF NOT EXISTS memory_facts (
        key TEXT PRIMARY KEY, value TEXT, updated_at INTEGER
      );
      CREATE TABLE IF NOT EXISTS tool_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts INTEGER, tool TEXT, args TEXT, result TEXT, ok INTEGER
      );
      CREATE TABLE IF NOT EXISTS llm_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts INTEGER, conv_id TEXT, question TEXT,
        model TEXT, base_url TEXT,
        prompt_tokens INTEGER, completion_tokens INTEGER, total_tokens INTEGER,
        duration_ms INTEGER, ok INTEGER, error TEXT
      );
    `);
    console.log('[memory] SQLite 持久化已启用');
  } catch (e: any) {
    useJson = true;
    try {
      if (fs.existsSync(jsonPath)) json = JSON.parse(fs.readFileSync(jsonPath, 'utf-8'));
    } catch {}
    console.warn('[memory] better-sqlite3 不可用，回退 JSON 存储:', e?.message || e);
  }
}

function persistJson() {
  try {
    fs.writeFileSync(jsonPath, JSON.stringify(json, null, 2));
  } catch {}
}

export function newConversationId(): string {
  return 'conv_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
}

export function ensureConversation(id: string, title = '') {
  if (useJson) {
    if (!json.conversations[id]) json.conversations[id] = { id, title, created_at: Date.now() };
    persistJson();
    return;
  }
  db.prepare('INSERT OR IGNORE INTO conversations(id, title, created_at) VALUES(?,?,?)').run(id, title, Date.now());
}

/** 会话标题为空时才补标题（首条消息前 N 字自动命名，对标 WorkBuddy 会话列表） */
export function renameConversation(id: string, title: string) {
  if (useJson) {
    if (json.conversations[id] && !json.conversations[id].title) {
      json.conversations[id].title = title;
      persistJson();
    }
    return;
  }
  db.prepare("UPDATE conversations SET title=? WHERE id=? AND (title IS NULL OR title='')").run(title, id);
}

export function getConversationMessages(convId: string): { role: string; content: string; ts: number }[] {
  if (useJson) return (json.conversations[convId]?.messages || []).map((x: any) => ({ role: x.role, content: x.content, ts: x.ts }));
  return db.prepare('SELECT role, content, ts FROM messages WHERE conv_id=? ORDER BY id').all(convId);
}

export function addMessage(convId: string, role: string, content: string) {
  if (useJson) {
    if (!json.conversations[convId]) ensureConversation(convId);
    (json.conversations[convId].messages = json.conversations[convId].messages || []).push({ role, content, ts: Date.now() });
    persistJson();
    return;
  }
  db.prepare('INSERT INTO messages(conv_id, role, content, ts) VALUES(?,?,?,?)').run(convId, role, content, Date.now());
}

/**
 * 取最近 N 条历史，**返回完整 user↔assistant 配对**（裁掉末尾孤立的 user）。
 * 解决「4 条 user + 0 条 assistant 的非法历史喂给 LLM 返回空 content」的根因。
 * 算法：从尾部找第一条 user 之前的所有消息，按原顺序返回。
 *   - 末尾是 user（孤立）→ 丢掉，包括它之后没有 assistant 配对的所有尾部片段
 *   - 末尾是 assistant 或工具消息 → 整段保留
 */
export function getRecentHistory(convId: string, limit = 20): { role: string; content: string }[] {
  const raw = useJson
    ? (json.conversations[convId]?.messages || []).slice(-limit).map((x: any) => ({ role: x.role, content: x.content }))
    : db
        .prepare('SELECT role, content FROM messages WHERE conv_id=? ORDER BY id DESC LIMIT ?')
        .all(convId, limit)
        .reverse();
  if (!raw.length) return raw;
  // 从尾部遍历找到第一个 user 的位置之前的所有消息（保留配对）
  const lastUserIdx = (() => {
    for (let i = raw.length - 1; i >= 0; i--) if (raw[i].role === 'user') return i;
    return -1;
  })();
  if (lastUserIdx < 0) return raw;                       // 没有任何 user，正常返回
  // 从 lastUserIdx 开始往前找上一个 assistant/tool 的位置；只返回 [0..prevAssistant] + user 之前的那段
  let safeEnd = lastUserIdx;                            // 末尾孤立 user 的位置将被排除
  for (let i = lastUserIdx - 1; i >= 0; i--) {
    if (raw[i].role === 'assistant' || raw[i].role === 'tool') {
      safeEnd = i + 1;                                  // 包含这条 assistant/tool
      break;
    }
    if (raw[i].role === 'user') safeEnd = i;            // 串联 user 也算前端边界（不常见，但兜底）
  }
  // 若最后一条其实是合法的 user（前面有 assistant 配对），保留它
  if (raw[lastUserIdx - 1]?.role === 'assistant' || raw[lastUserIdx - 1]?.role === 'tool') {
    safeEnd = lastUserIdx + 1;
  }
  return raw.slice(0, safeEnd);
}

/**
 * 计算"末尾孤立 user 配对"的最终合法边界（同 getRecentHistory 算法，可独立调用）。
 * 用于在检测到 LLM 空响应时物理清理 SQLite 中的孤立 user，让会话自愈。
 */
export function orphanUserCutIndex(rows: { role: string }[]): number {
  if (!rows.length) return 0;
  const lastUserIdx = (() => {
    for (let i = rows.length - 1; i >= 0; i--) if (rows[i].role === 'user') return i;
    return -1;
  })();
  if (lastUserIdx < 0) return rows.length;
  let safeEnd = lastUserIdx;
  for (let i = lastUserIdx - 1; i >= 0; i--) {
    if (rows[i].role === 'assistant' || rows[i].role === 'tool') { safeEnd = i + 1; break; }
    if (rows[i].role === 'user') safeEnd = i;
  }
  if (rows[lastUserIdx - 1]?.role === 'assistant' || rows[lastUserIdx - 1]?.role === 'tool') {
    safeEnd = lastUserIdx + 1;
  }
  return safeEnd;
}

/** 物理删除 SQLite/JSON 中从索引 cutIndex 之后的所有消息（用于空响应兜底后的孤立 user 清理） */
export function deleteMessagesFrom(convId: string, cutIndex: number): number {
  if (useJson) {
    const arr = json.conversations[convId]?.messages || [];
    if (!arr.length || cutIndex >= arr.length) return 0;
    const removed = arr.length - cutIndex;
    json.conversations[convId].messages = arr.slice(0, cutIndex);
    return removed;
  }
  // SQLite：按 id 删除 cutIndex 之后的所有消息
  const all = db.prepare('SELECT id FROM messages WHERE conv_id=? ORDER BY id').all(convId) as { id: number }[];
  if (cutIndex >= all.length) return 0;
  const ids = all.slice(cutIndex).map((r) => r.id);
  if (!ids.length) return 0;
  const placeholders = ids.map(() => '?').join(',');
  const info = db.prepare(`DELETE FROM messages WHERE id IN (${placeholders})`).run(...ids);
  return info.changes || 0;
}

export function setFact(key: string, value: string) {
  if (useJson) {
    json.facts[key] = { value, updated_at: Date.now() };
    persistJson();
    return;
  }
  db.prepare('INSERT OR REPLACE INTO memory_facts(key, value, updated_at) VALUES(?,?,?)').run(key, value, Date.now());
}

export function getFact(key: string): string | null {
  if (useJson) return json.facts[key]?.value ?? null;
  const row = db.prepare('SELECT value FROM memory_facts WHERE key=?').get(key);
  return row ? row.value : null;
}

/** 全部长期事实（注入 System Prompt 用，让记忆真正影响对话） */
export function getAllFacts(): { key: string; value: string; updated_at: number }[] {
  if (useJson) return Object.entries(json.facts).map(([key, f]: any) => ({ key, value: f.value, updated_at: f.updated_at }));
  return db.prepare('SELECT key, value, updated_at FROM memory_facts ORDER BY updated_at DESC').all();
}

export function logTool(tool: string, args: any, result: string, ok: boolean) {
  if (useJson) {
    json.toolLogs.push({ ts: Date.now(), tool, args, result: String(result).slice(0, 2000), ok });
    if (json.toolLogs.length > 500) json.toolLogs.shift();
    persistJson();
    return;
  }
  db.prepare('INSERT INTO tool_logs(ts, tool, args, result, ok) VALUES(?,?,?,?,?)').run(
    Date.now(),
    tool,
    JSON.stringify(args),
    String(result).slice(0, 2000),
    ok ? 1 : 0
  );
}

export function listConversations() {
  if (useJson) return Object.values(json.conversations).map((c: any) => ({ id: c.id, title: c.title, created_at: c.created_at, messages: (c.messages || []).length }));
  return db.prepare('SELECT id, title, created_at, (SELECT COUNT(*) FROM messages m WHERE m.conv_id=c.id) AS messages FROM conversations c ORDER BY created_at DESC').all();
}

/**
 * 每次 LLM 调用留痕（真实引擎每 step 一次；mock 引擎记一条 model='mock'）。
 * ok=0 时 error 记录失败原因，token 字段可为 null（部分 provider 流式不回 usage）。
 */
export function logLlmCall(rec: {
  conv_id: string; question: string; model: string; base_url: string;
  prompt_tokens?: number | null; completion_tokens?: number | null; total_tokens?: number | null;
  duration_ms: number; ok: boolean; error?: string;
}) {
  const row = {
    ts: Date.now(),
    conv_id: rec.conv_id,
    question: String(rec.question || '').slice(0, 200),
    model: rec.model || '',
    base_url: rec.base_url || '',
    prompt_tokens: rec.prompt_tokens ?? null,
    completion_tokens: rec.completion_tokens ?? null,
    total_tokens: rec.total_tokens ?? null,
    duration_ms: Math.round(rec.duration_ms || 0),
    ok: rec.ok ? 1 : 0,
    error: rec.error ? String(rec.error).slice(0, 500) : null,
  };
  if (useJson) {
    json.llmLogs.push(row);
    if (json.llmLogs.length > 500) json.llmLogs.shift();
    persistJson();
    return;
  }
  db.prepare(
    `INSERT INTO llm_logs(ts, conv_id, question, model, base_url, prompt_tokens, completion_tokens,
      total_tokens, duration_ms, ok, error) VALUES(?,?,?,?,?,?,?,?,?,?,?)`
  ).run(row.ts, row.conv_id, row.question, row.model, row.base_url, row.prompt_tokens,
    row.completion_tokens, row.total_tokens, row.duration_ms, row.ok, row.error);
}

/** 最近 N 条 LLM 调用记录（倒序） */
export function listLlmLogs(limit = 100) {
  const l = Math.max(1, Math.min(limit, 500));
  if (useJson) return [...json.llmLogs].reverse().slice(0, l);
  return db.prepare('SELECT * FROM llm_logs ORDER BY id DESC LIMIT ?').all(l);
}

export function resetMemory() {
  if (useJson) {
    json = { conversations: {}, facts: {}, toolLogs: [], llmLogs: [] };
    persistJson();
    return;
  }
  db.exec('DELETE FROM messages; DELETE FROM conversations; DELETE FROM memory_facts; DELETE FROM tool_logs; DELETE FROM llm_logs;');
}

export function storageMode(): string {
  return useJson ? 'json' : 'sqlite';
}

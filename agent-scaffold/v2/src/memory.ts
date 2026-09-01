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
 */

let db: any = null;
let useJson = false;
const jsonPath = path.join(APP_SUPPORT_DIR, 'memory.json');
let json: any = { conversations: {}, facts: {}, toolLogs: [] };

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

export function getRecentHistory(convId: string, limit = 20): { role: string; content: string }[] {
  if (useJson) {
    const m = json.conversations[convId]?.messages || [];
    return m.slice(-limit).map((x: any) => ({ role: x.role, content: x.content }));
  }
  return db
    .prepare('SELECT role, content FROM messages WHERE conv_id=? ORDER BY id DESC LIMIT ?')
    .all(convId, limit)
    .reverse();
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

export function resetMemory() {
  if (useJson) {
    json = { conversations: {}, facts: {}, toolLogs: [] };
    persistJson();
    return;
  }
  db.exec('DELETE FROM messages; DELETE FROM conversations; DELETE FROM memory_facts; DELETE FROM tool_logs;');
}

export function storageMode(): string {
  return useJson ? 'json' : 'sqlite';
}

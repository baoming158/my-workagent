import * as fs from 'fs';
import * as path from 'path';

/**
 * 工具/技能注册表（对标 WorkBuddy 的 Skill + MCP 双机制）。
 * - 内置工具在 tools.ts 加载时注册
 * - 用户/内置 Skill 在 loadSkills() 时从 skills/ 目录动态加载（重启即加载，行为同 WorkBuddy ~/.workbuddy/skills/）
 * - MCP 工具在 loadMcpServers() 时从 .mcp.json 启动外部 stdio server 后注册
 */

export interface ToolDef {
  name: string;
  description: string;
  parameters: any; // JSON Schema
  run: (args: any) => Promise<string> | string;
  source?: 'builtin' | 'skill' | 'mcp';
}

const registry = new Map<string, ToolDef>();

export function registerTool(t: ToolDef) {
  registry.set(t.name, { source: 'builtin', ...t });
}

export function registerTools(tools: ToolDef[], source: ToolDef['source'] = 'skill') {
  for (const t of tools) registry.set(t.name, { source, ...t });
}

export function getTool(name: string): ToolDef | undefined {
  return registry.get(name);
}

export function getToolSchemas(): any[] {
  return [...registry.values()].map((t) => ({
    type: 'function',
    function: { name: t.name, description: t.description, parameters: t.parameters },
  }));
}

export async function executeTool(name: string, args: any): Promise<string> {
  const t = registry.get(name);
  if (!t) return `[未知工具] ${name}`;
  try {
    const result = await t.run(args || {});
    return String(result);
  } catch (e: any) {
    return `[工具执行出错] ${e?.message || e}`;
  }
}

export function listTools(): { name: string; source?: string; description: string }[] {
  return [...registry.values()].map((t) => ({ name: t.name, source: t.source, description: t.description }));
}

// ---------------- Skill 加载器 ----------------
interface SkillMeta {
  name: string;
  description: string;
  trigger?: string[];
  version?: string;
}

function parseSkillMd(md: string): SkillMeta {
  // 简易 frontmatter 解析（--- key: value ---）
  const m = md.match(/^---\s*\n([\s\S]*?)\n---/);
  const meta: SkillMeta = { name: '', description: '' };
  if (m) {
    for (const line of m[1].split('\n')) {
      const idx = line.indexOf(':');
      if (idx < 0) continue;
      const k = line.slice(0, idx).trim().toLowerCase();
      const v = line.slice(idx + 1).trim();
      if (k === 'name') meta.name = v;
      else if (k === 'description') meta.description = v;
      else if (k === 'trigger') meta.trigger = v.split(/[,\s]+/).filter(Boolean);
      else if (k === 'version') meta.version = v;
    }
  }
  return meta;
}

/**
 * 扫描 skills/ 目录：每个子目录 = 一个 skill。
 * 必须有 SKILL.md（含 frontmatter）；可选 handler.js（CommonJS，导出 async run(args)）。
 * 行为与 WorkBuddy 一致：放入目录即注册，需重启加载。
 */
export function loadSkills(dir?: string) {
  // 默认目录：build/ 的上一级（= 项目根；Electron 打包后 = asar 根）。
  // 不能用 process.cwd()：双击 exe 时 cwd 是 exe 所在目录，找不到 asar 内的 skills/。
  const root = path.resolve(__dirname, '..', 'skills');
  const base = dir || (fs.existsSync(root) ? root : path.resolve(process.cwd(), 'skills'));
  if (!fs.existsSync(base)) {
    console.log('[skills] 未找到 skills 目录，跳过:', base);
    return;
  }
  let count = 0;
  for (const entry of fs.readdirSync(base, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const skillDir = path.join(base, entry.name);
    const mdPath = path.join(skillDir, 'SKILL.md');
    if (!fs.existsSync(mdPath)) continue;
    const meta = parseSkillMd(fs.readFileSync(mdPath, 'utf-8'));
    if (!meta.name) meta.name = entry.name;
    const handlerPath = path.join(skillDir, 'handler.js');
    let run: ToolDef['run'] = async () => `[skill ${meta.name}] 未提供 handler.js`;
    if (fs.existsSync(handlerPath)) {
      try {
        const mod = require(handlerPath);
        if (typeof mod.run === 'function') run = mod.run;
      } catch (e: any) {
        console.warn(`[skills] 加载 ${meta.name} handler 失败:`, e.message);
      }
    }
    registerTool({
      name: meta.name,
      description: meta.description || meta.name,
      parameters: (require(handlerPath)?.parameters) || { type: 'object', properties: {}, required: [] },
      run,
      source: 'skill',
    });
    count++;
  }
  if (count) console.log(`[skills] 已加载 ${count} 个技能`);
}

import { spawn, ChildProcessWithoutNullStreams } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import { registerTool, ToolDef } from './skills';

/**
 * 极简 MCP Host（手写 stdio JSON-RPC，避免 @modelcontextprotocol/sdk 的 ESM/CJS 摩擦）。
 * 对标 WorkBuddy：解析 .mcp.json 启动外部 stdio MCP server，把其 tools 暴露给 Agent。
 *
 * .mcp.json 形如：
 * {
 *   "mcpServers": {
 *     "demo": { "command": "node", "args": ["mcp-server-demo.js"] }
 *   }
 * }
 */

interface McpServerCfg { command: string; args?: string[]; env?: Record<string, string>; }

let msgId = 1;
const nextId = () => msgId++;

class McpClient {
  private proc: ChildProcessWithoutNullStreams;
  private buffer = '';
  private pending = new Map<number, (r: any) => void>();
  private toolList: { name: string; description: string; inputSchema: any }[] = [];

  constructor(cfg: McpServerCfg) {
    this.proc = spawn(cfg.command, cfg.args || [], {
      env: { ...process.env, ...(cfg.env || {}) },
      stdio: ['pipe', 'pipe', 'ignore'],
    });
    this.proc.stdout.on('data', (d) => this.onData(d.toString()));
    this.proc.stderr.on('data', () => {});
  }

  private onData(chunk: string) {
    this.buffer += chunk;
    let idx: number;
    while ((idx = this.buffer.indexOf('\n')) >= 0) {
      const line = this.buffer.slice(0, idx).trim();
      this.buffer = this.buffer.slice(idx + 1);
      if (!line) continue;
      try {
        const msg = JSON.parse(line);
        if (msg.id && this.pending.has(msg.id)) {
          const cb = this.pending.get(msg.id)!;
          this.pending.delete(msg.id);
          cb(msg);
        }
      } catch {}
    }
  }

  private request(method: string, params: any): Promise<any> {
    const id = nextId();
    return new Promise((resolve) => {
      this.pending.set(id, resolve);
      this.proc.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
    });
  }

  async init() {
    await this.request('initialize', {
      protocolVersion: '2024-11-05',
      capabilities: {}, clientInfo: { name: 'mini-agent-workbench', version: '2.0.0' },
    });
    const list = await this.request('tools/list', {});
    this.toolList = list?.result?.tools || [];
  }

  getTools(): ToolDef[] {
    return this.toolList.map((t) => ({
      name: t.name,
      description: t.description || t.name,
      parameters: t.inputSchema || { type: 'object', properties: {}, required: [] },
      source: 'mcp' as const,
      run: async (args: any) => {
        const res = await this.request('tools/call', { name: t.name, arguments: args || {} });
        const content = res?.result?.content;
        if (Array.isArray(content)) return content.map((c: any) => c.text || '').join('\n');
        return JSON.stringify(res?.result || res?.error || {});
      },
    }));
  }
}

export function loadMcpServers(configPath?: string) {
  const p = configPath || path.resolve(process.cwd(), '.mcp.json');
  if (!fs.existsSync(p)) return;
  let cfg: any;
  try { cfg = JSON.parse(fs.readFileSync(p, 'utf-8')); } catch { return; }
  const servers: Record<string, McpServerCfg> = cfg.mcpServers || {};
  for (const [name, sc] of Object.entries(servers)) {
    try {
      const client = new McpClient(sc as McpServerCfg);
      client.init().then(() => {
        registerTool;
        registerTool.length; // noop ref
        const tools = client.getTools();
        for (const t of tools) registerTool(t);
        console.log(`[mcp] 已连接 ${name}，注册 ${tools.length} 个工具`);
      }).catch((e) => console.warn(`[mcp] ${name} 初始化失败:`, e?.message || e));
    } catch (e: any) {
      console.warn(`[mcp] ${name} 启动失败:`, e?.message || e);
    }
  }
}

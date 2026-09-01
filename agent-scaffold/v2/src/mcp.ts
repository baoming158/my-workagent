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
    // command 为 "node" 时用当前进程的可执行文件（不依赖 PATH，Electron 打包后同样成立）
    const bin = cfg.command === 'node' ? process.execPath : cfg.command;
    this.proc = spawn(bin, cfg.args || [], {
      env: { ...process.env, ...(cfg.env || {}) },
      // 注意：第三个 'pipe' 而非 'ignore' —— stderr 必须保留为流，否则 proc.stderr 为 null，
      // 下面 .on('data') 会抛 "Cannot read properties of null"
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    this.proc.stdout.on('data', (d) => this.onData(d.toString()));
    // 保留 stderr 便于排查远端 server 报错（如 node 崩溃堆栈）
    this.proc.stderr.on('data', (d) => console.warn(`[mcp] stderr: ${d.toString().trim()}`));
    // 二进制不存在 / 启动即崩：不监听 error 会触发 unhandled 'error' 使宿主进程崩溃
    this.proc.on('error', (e: any) => console.warn(`[mcp] 子进程启动失败: ${bin} ->`, e?.message || e));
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

  private request(method: string, params: any, timeout = 15000): Promise<any> {
    const id = nextId();
    return new Promise((resolve, reject) => {
      // 超时兜底：server 挂死 / 协议不匹配时不能永久 pending
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`MCP 请求超时(${timeout / 1000}s): ${method}`));
      }, timeout);
      this.pending.set(id, (msg) => {
        clearTimeout(timer);
        resolve(msg);
      });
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
        const tools = client.getTools();
        for (const t of tools) registerTool(t);
        console.log(`[mcp] ✅ 已连接 "${name}"，注册 ${tools.length} 个工具: ${tools.map((t) => t.name).join(', ')}`);
      }).catch((e) => console.warn(`[mcp] ✗ "${name}" 初始化失败:`, e?.message || e));
    } catch (e: any) {
      console.warn(`[mcp] ✗ "${name}" 启动失败:`, e?.message || e);
    }
  }
}

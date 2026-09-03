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

// 所有 MCP 子进程实例登记表：退出时统一回收（shutdownMcpServers）
const clients: McpClient[] = [];

class McpClient {
  private proc: ChildProcessWithoutNullStreams;
  private buffer = '';
  private pending = new Map<number, (r: any) => void>();
  private toolList: { name: string; description: string; inputSchema: any }[] = [];

  /** 结束 MCP server 子进程（应用退出时必须调用，否则子进程成孤儿残留——映像名同为 MiniAgentWorkbenchV2.exe，用户会在任务管理器看到"退不干净"） */
  dispose() {
    try { this.proc.kill(); } catch {}
    // pending 的请求不再有意义，直接清空避免退出时定时器/回调悬挂
    this.pending.clear();
  }

  constructor(cfg: McpServerCfg) {
    const env: Record<string, string> = { ...process.env, ...(cfg.env || {}) };
    let bin: string;
    if (cfg.command === 'node') {
      bin = process.execPath; // 不依赖 PATH
      // Electron 环境下 execPath 是 Electron exe（打包后是 MiniAgentWorkbenchV2.exe），
      // 直接 spawn 会把整个 app 重新拉起（随即被单实例锁干掉）。必须以纯 Node 模式运行。
      if ((process.versions as any)?.electron) env.ELECTRON_RUN_AS_NODE = '1';
    } else {
      bin = cfg.command;
    }
    this.proc = spawn(bin, cfg.args || [], {
      env,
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

/**
 * 把相对的脚本参数解析为绝对路径（相对 .mcp.json 所在目录）。
 * Electron 打包后配置在 asar 内，而子进程（纯 Node 模式）读不到 asar 里的文件，
 * 因此 asar 内路径自动改写为 asarUnpack 产物路径（app.asar.unpacked/...）。
 */
function resolveScriptArg(a: string, baseDir: string): string {
  if (!/\.(m?c?js)$/i.test(a) || path.isAbsolute(a)) return a;
  const p = path.resolve(baseDir, a);
  if (!fs.existsSync(p)) return a;
  if (/(^|[\\/])app\.asar([\\/])/.test(p)) {
    const unpacked = p.replace(/app\.asar([\\/])/, 'app.asar.unpacked$1');
    if (fs.existsSync(unpacked)) return unpacked;
  }
  return p;
}

export function loadMcpServers(configPath?: string) {
  // 默认：build/ 的上一级（= 项目根 / asar 根），双击 exe 时 cwd 不可用
  const defaultPath = path.resolve(__dirname, '..', '.mcp.json');
  const p = configPath || (fs.existsSync(defaultPath) ? defaultPath : path.resolve(process.cwd(), '.mcp.json'));
  if (!fs.existsSync(p)) return;
  let cfg: any;
  try { cfg = JSON.parse(fs.readFileSync(p, 'utf-8')); } catch { return; }
  const baseDir = path.dirname(p);
  const servers: Record<string, McpServerCfg> = cfg.mcpServers || {};
  for (const [name, rawCfg] of Object.entries(servers)) {
    try {
      const sc = { ...(rawCfg as McpServerCfg) };
      // 相对脚本路径 → 相对配置目录的绝对路径（兼容 asar unpack 改写）
      if (sc.args?.length) sc.args = sc.args.map((a) => resolveScriptArg(a, baseDir));
      const client = new McpClient(sc);
      clients.push(client);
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

/** 退出时统一回收所有 MCP 子进程（由 Electron main 的 will-quit 调用） */
export function shutdownMcpServers() {
  for (const c of clients) c.dispose();
  clients.length = 0;
}

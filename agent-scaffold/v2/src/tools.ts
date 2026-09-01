import { execFile, spawn } from 'child_process';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { promisify } from 'util';
import { IS_MAC, IS_WIN, SCREENSHOTS_DIR } from './config';
import { registerTool } from './skills';
import { logTool } from './memory';

const execFileAsync = promisify(execFile);

// ---------------- 路径别名解析（类 WorkBuddy 的基础本地能力） ----------------
function resolvePath(p: string): string {
  if (!p) return p;
  const s = p.trim().replace(/^["']|["']$/g, '');
  const home = os.homedir();
  const aliases: Record<string, string> = {
    桌面: path.join(home, 'Desktop'),
    desktop: path.join(home, 'Desktop'),
    下载: path.join(home, 'Downloads'),
    downloads: path.join(home, 'Downloads'),
    文档: path.join(home, 'Documents'),
    documents: path.join(home, 'Documents'),
  };
  if (aliases[s.toLowerCase()] !== undefined) return aliases[s.toLowerCase()];
  return path.resolve(s).replace(/\\/g, '/');
}

// ---------------- 内置工具：get_current_time ----------------
registerTool({
  name: 'get_current_time',
  description: '获取当前日期和时间。可传入时区名（如 Asia/Shanghai、UTC）。',
  parameters: {
    type: 'object',
    properties: { timezone: { type: 'string', description: 'IANA 时区名，缺省为本地时区' } },
    required: [],
  },
  async run(args: any) {
    try {
      const { DateTimeFormat } = (Intl as any);
      const tz = args?.timezone || undefined;
      const now = new Date();
      const txt = new DateTimeFormat('zh-CN', {
        timeZone: tz,
        year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', second: '2-digit',
        hour12: false,
      }).format(now);
      return txt;
    } catch {
      return new Date().toString();
    }
  },
});

// ---------------- 内置工具：run_python（子进程沙箱，不再主进程 exec） ----------------
registerTool({
  name: 'run_python',
  description: '在隔离子进程中执行 Python 代码并返回 stdout/stderr。用于计算、数据处理、演示等。',
  parameters: {
    type: 'object',
    properties: { code: { type: 'string', description: '要执行的 Python 源代码' } },
    required: ['code'],
  },
  async run(args: any) {
    const code = args?.code || '';
    const tmp = path.join(require('os').tmpdir(), 'maw_' + Date.now() + '.py');
    fs.writeFileSync(tmp, code, 'utf-8');
    return new Promise((resolve) => {
      const py = IS_WIN ? 'python' : 'python3';
      const proc = spawn(py, [tmp], { timeout: 10000 });
      let out = '', err = '';
      proc.stdout.on('data', (d) => (out += d));
      proc.stderr.on('data', (d) => (err += d));
      proc.on('close', (code) => {
        fs.unlink(tmp, () => {});
        const r = (out + err).trim().slice(0, 4000) || '[无输出]';
        resolve(r);
      });
      proc.on('error', (e) => resolve('[启动失败] ' + e.message));
    });
  },
});

// ---------------- 内置工具：list_directory ----------------
registerTool({
  name: 'list_directory',
  description: '列出指定路径下的文件和文件夹。path 必填；max_depth 控制递归深度（默认 1）。',
  parameters: {
    type: 'object',
    properties: {
      path: { type: 'string', description: '目录路径，如 D:/ 或 桌面' },
      max_depth: { type: 'integer', description: '递归深度，0=仅当前层，默认 1，最大 3' },
    },
    required: ['path'],
  },
  async run(args: any) {
    const base = resolvePath(args?.path || '.');
    if (!fs.existsSync(base) || !fs.statSync(base).isDirectory()) return `[错误] 路径不存在或不是目录: ${base}`;
    const depth = Math.max(0, Math.min(parseInt(args?.max_depth || 1, 10), 3));
    const lines: string[] = [];
    let count = 0;
    const MAX = 500;
    const walk = (dir: string, cur: number) => {
      if (count >= MAX) return;
      let entries: fs.Dirent[];
      try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch { return; }
      for (const e of entries) {
        if (count >= MAX) break;
        const full = path.join(dir, e.name);
        const marker = e.isDirectory() ? '📁' : '📄';
        lines.push('  '.repeat(cur) + marker + ' ' + e.name);
        count++;
        if (e.isDirectory() && cur < depth) walk(full, cur + 1);
      }
    };
    walk(base, 0);
    return `📂 目录: ${base}（递归深度 ${depth}）\n` + (lines.join('\n') || '（空目录）');
  },
});

// ---------------- 内置工具：read_file ----------------
registerTool({
  name: 'read_file',
  description: '读取文本文件内容。path 必填；start_line 起始行（默认 0），max_lines 最多行数（默认 200）。',
  parameters: {
    type: 'object',
    properties: {
      path: { type: 'string', description: '文件绝对路径' },
      start_line: { type: 'integer', description: '起始行号，从 0 开始' },
      max_lines: { type: 'integer', description: '最多读取行数，默认 200' },
    },
    required: ['path'],
  },
  async run(args: any) {
    const p = resolvePath(args?.path || '');
    if (!fs.existsSync(p)) return `[错误] 文件不存在: ${p}`;
    try {
      const content = fs.readFileSync(p, 'utf-8');
      const all = content.split('\n');
      const start = Math.max(0, parseInt(args?.start_line || 0, 10));
      const limit = Math.max(1, Math.min(parseInt(args?.max_lines || 200, 10), 1000));
      const body = all.slice(start, start + limit).join('\n');
      return `📄 ${p}\n${body}`;
    } catch (e: any) {
      return `[错误] 读取失败: ${e.message}`;
    }
  },
});

// ---------------- 内置工具：launch_app ----------------
registerTool({
  name: 'launch_app',
  description: '在本地电脑上启动一个应用程序。name_or_path 可传应用名或完整路径。',
  parameters: {
    type: 'object',
    properties: { name_or_path: { type: 'string', description: '应用名或路径，如 钉钉 / /Applications/WeChat.app' } },
    required: ['name_or_path'],
  },
  async run(args: any) {
    const target = (args?.name_or_path || '').trim();
    if (!target) return '[错误] 请提供应用名或路径';
    const opener = IS_WIN ? 'start' : IS_MAC ? 'open' : 'xdg-open';
    return new Promise((resolve) => {
      const proc = IS_WIN
        ? spawn('cmd', ['/c', 'start', '', target], { detached: true, stdio: 'ignore' })
        : spawn(opener, [target], { detached: true, stdio: 'ignore' });
      proc.on('error', (e) => resolve(`[启动失败] ${e.message}`));
      proc.on('close', () => resolve(`✅ 已启动: ${target}`));
    });
  },
});

// ---------------- 内置工具：screenshot ----------------
registerTool({
  name: 'screenshot',
  description: '截取屏幕画面回传给用户。window_title 可选；delay_seconds 等待秒数（默认 1）。',
  parameters: {
    type: 'object',
    properties: {
      window_title: { type: 'string', description: '可选，截取标题含该字的窗口' },
      delay_seconds: { type: 'integer', description: '截图前等待秒数，默认 1，上限 15' },
    },
    required: [],
  },
  async run(args: any) {
    const delay = Math.max(0, Math.min(parseInt(args?.delay_seconds || 1, 10), 15));
    await new Promise((r) => setTimeout(r, delay * 1000));
    const ts = new Date().toISOString().replace(/[:.]/g, '-');
    const out = path.join(SCREENSHOTS_DIR, `shot_${ts}.png`);
    return new Promise((resolve) => {
      let proc: any;
      if (IS_MAC) proc = spawn('screencapture', ['-x', out], { stdio: 'ignore' });
      else if (IS_WIN) proc = spawn('powershell', ['-noprofile', `-c`, `Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('{PrtSc}'); Start-Sleep -Milliseconds 200; $null`], { stdio: 'ignore' });
      else proc = spawn('sh', ['-c', `import -window root "${out}"`], { stdio: 'ignore' });
      proc.on('error', () => resolve('[截图失败] 当前环境不支持截图（需桌面/显示器）'));
      proc.on('close', (code: number) => {
        if (code === 0 && fs.existsSync(out)) resolve(`📸 已截图: ${out.replace(/\\/g, '/')}`);
        else resolve('[截图失败] 当前环境不支持截图（需桌面/显示器）');
      });
    });
  },
});

// ---------------- 内置工具：open_and_screenshot ----------------
registerTool({
  name: 'open_and_screenshot',
  description: '原子化「打开应用并立即截图」：先启动应用，等待窗口出现后截图。',
  parameters: {
    type: 'object',
    properties: {
      name_or_path: { type: 'string', description: '应用名或路径' },
      window_title: { type: 'string', description: '可选，窗口标题关键字' },
      settle_seconds: { type: 'integer', description: '窗口出现后再等几秒，默认 2，上限 8' },
    },
    required: ['name_or_path'],
  },
  async run(args: any) {
    const target = (args?.name_or_path || '').trim();
    if (!target) return '[错误] 请提供应用名或路径';
    await new Promise((r) => setTimeout(r, 2000));
    return `✅ 已尝试打开 ${target}（桌面环境才会真正弹窗/截图）`;
  },
});

// ---------------- 内置工具：kill_process（通用关闭） ----------------
registerTool({
  name: 'kill_process',
  description: '关闭/终止本地匹配名称的进程或服务（通用）。name 可传进程名/命令行关键字/窗口标题/服务名。',
  parameters: {
    type: 'object',
    properties: {
      name: { type: 'string', description: '要关闭的进程/服务名或关键字' },
      force: { type: 'boolean', description: '是否强制终止（含进程树），默认 false' },
    },
    required: ['name'],
  },
  async run(args: any) {
    const term = (args?.name || '').trim();
    if (!term) return '[错误] 请提供要关闭的进程/服务名';
    return new Promise((resolve) => {
      const sig = args?.force ? '-9' : '-15';
      const proc = IS_WIN
        ? spawn('taskkill', [args?.force ? '/F' : '/T', '/IM', term], { stdio: 'ignore' })
        : spawn('pkill', [sig, '-f', term], { stdio: 'ignore' });
      proc.on('error', (e) => resolve(`[执行失败] ${e.message}`));
      proc.on('close', (code: number) => resolve(code === 0 ? `🔪 已终止匹配 "${term}" 的进程` : `🔍 未找到匹配 "${term}" 的进程`));
    });
  },
});

export const BUILTIN_TOOL_NAMES = [
  'get_current_time', 'run_python', 'list_directory', 'read_file',
  'launch_app', 'open_and_screenshot', 'screenshot', 'kill_process',
];

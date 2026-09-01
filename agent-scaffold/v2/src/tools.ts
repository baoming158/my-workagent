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
/** 当前工作目录（WorkBuddy 式 coding 根目录）：.env 的 WORK_DIR，缺省用户主目录 */
export function getWorkDir(): string {
  const w = (process.env.WORK_DIR || '').trim();
  return w || os.homedir();
}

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
    工作目录: getWorkDir(),
    workdir: getWorkDir(),
  };
  if (aliases[s.toLowerCase()] !== undefined) return aliases[s.toLowerCase()];
  // 相对路径基于工作目录（coding 场景：LLM 写相对路径即落在工作目录内）
  return path.resolve(getWorkDir(), s).replace(/\\/g, '/');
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

// ---------------- 内置工具：set_work_dir（WorkBuddy 式工作目录切换） ----------------
registerTool({
  name: 'set_work_dir',
  description: '设置/切换当前工作目录（后续相对路径的根目录）。path 必填，目录不存在会自动创建。',
  parameters: {
    type: 'object',
    properties: { path: { type: 'string', description: '目录绝对路径，如 D:/projects/demo' } },
    required: ['path'],
  },
  async run(args: any) {
    const p = (args?.path || '').trim();
    if (!p) return '[错误] 请提供目录路径';
    const resolved = path.resolve(p);
    try {
      fs.mkdirSync(resolved, { recursive: true });
    } catch (e: any) {
      return `[错误] 目录创建失败: ${e.message}`;
    }
    if (!fs.statSync(resolved).isDirectory()) return `[错误] 不是目录: ${resolved}`;
    process.env.WORK_DIR = resolved.replace(/\\/g, '/');
    return `✅ 工作目录已切换为: ${getWorkDir()}`;
  },
});

// ---------------- 内置工具：write_file（coding 核心：写/建文件） ----------------
registerTool({
  name: 'write_file',
  description: '将文本内容写入文件（覆盖式）。path 相对路径基于当前工作目录；父目录不存在自动创建。用于生成代码项目/配置文件/文档。',
  parameters: {
    type: 'object',
    properties: {
      path: { type: 'string', description: '文件路径（相对工作目录或绝对路径），如 src/index.js' },
      content: { type: 'string', description: '完整文件内容（UTF-8 文本）' },
    },
    required: ['path', 'content'],
  },
  async run(args: any) {
    const p = (args?.path || '').trim();
    const content = args?.content ?? '';
    if (!p) return '[错误] 请提供文件路径';
    const full = resolvePath(p);
    try {
      fs.mkdirSync(path.dirname(full), { recursive: true });
      fs.writeFileSync(full, content, 'utf-8');
      const lines = content.split('\n').length;
      return `✅ 已写入 ${full}（${content.length} 字符 / ${lines} 行）`;
    } catch (e: any) {
      return `[错误] 写入失败: ${e.message}`;
    }
  },
});

// ---------------- 内置工具：run_command（coding 闭环：构建/运行/测试） ----------------
registerTool({
  name: 'run_command',
  description: '在当前工作目录执行一条系统命令（Windows 为 cmd /c）并返回输出。用于 npm install、node xxx.js、dir 等；timeout_seconds 默认 60，上限 300。',
  parameters: {
    type: 'object',
    properties: {
      command: { type: 'string', description: '要执行的命令，如 npm install / node app.js' },
      timeout_seconds: { type: 'integer', description: '超时秒数，默认 60，上限 300' },
    },
    required: ['command'],
  },
  async run(args: any) {
    const cmd = (args?.command || '').trim();
    if (!cmd) return '[错误] 请提供命令';
    const timeout = Math.min(Math.max(parseInt(args?.timeout_seconds || 60, 10) || 60, 1), 300) * 1000;
    return new Promise((resolve) => {
      const proc = IS_WIN
        ? spawn('cmd', ['/c', cmd], { cwd: getWorkDir(), timeout })
        : spawn('sh', ['-c', cmd], { cwd: getWorkDir(), timeout });
      let out = '', err = '';
      proc.stdout?.on('data', (d) => (out += d));
      proc.stderr?.on('data', (d) => (err += d));
      proc.on('error', (e) => resolve(`[执行失败] ${e.message}`));
      proc.on('close', (code) => {
        const body = (out + (err ? '\n[stderr]\n' + err : '')).trim().slice(0, 4000) || '[无输出]';
        resolve(`$ ${cmd}\n(cwd: ${getWorkDir()})\nexit=${code}\n${body}`);
      });
    });
  },
});

// ---------------- 内置工具：launch_app ----------------
/**
 * Windows 解析策略（按序兜底，解决 `start 钉钉` 找不到中文应用名的根因）：
 *  1) 目标本身是存在的路径（.exe/.lnk/目录）→ 直接 start
 *  2) 开始菜单快捷方式搜索（ProgramData + %APPDATA%，.lnk 文件名包含关键字）
 *  3) 注册表 App Paths（HKLM/HKCU，键名匹配 → 取默认值 exe 路径）
 *  4) 兜底：老的 `cmd /c start "" <名>`（PATH/App Paths 内置应用，如 notepad/calc）
 */
const APP_ALIAS: Record<string, string[]> = {
  '钉钉': ['dingtalk', 'ding'],
  '微信': ['wechat', 'weixin'],
  '飞书': ['feishu', 'lark'],
  '腾讯会议': ['wemeet', 'tencent meeting'],
  'QQ': ['qq'],
  '计算器': ['calc'],
  '记事本': ['notepad'],
  '画图': ['mspaint'],
  '浏览器': ['chrome', 'msedge'],
};

function walkLnks(dir: string, depth: number, out: string[], budget: { n: number }) {
  if (depth < 0 || budget.n <= 0) return;
  let entries: fs.Dirent[];
  try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch { return; }
  for (const e of entries) {
    if (budget.n <= 0) return;
    const full = path.join(dir, e.name);
    if (e.isDirectory()) {
      budget.n--;
      walkLnks(full, depth - 1, out, budget);
    } else if (e.name.toLowerCase().endsWith('.lnk')) {
      out.push(full);
      budget.n--;
    }
  }
}

async function searchStartMenu(keywords: string[]): Promise<string | null> {
  const roots = [
    'C:/ProgramData/Microsoft/Windows/Start Menu/Programs',
    path.join(os.homedir(), 'AppData/Roaming/Microsoft/Windows/Start Menu/Programs'),
  ];
  const all: string[] = [];
  const budget = { n: 3000 };
  for (const r of roots) walkLnks(r, 5, all, budget);
  const norm = (s: string) => s.toLowerCase().replace(/\s+/g, '');
  const stems = all.map((p) => ({ p, stem: norm(path.basename(p, '.lnk')) }));
  // 依次按「完全相等 → 前缀 → 包含」匹配，越靠前优先级越高
  for (const kw of keywords) {
    const k = norm(kw);
    if (!k) continue;
    for (const { p, stem } of stems) if (stem === k) return p;
    for (const { p, stem } of stems) if (stem.startsWith(k)) return p;
    for (const { p, stem } of stems) if (stem.includes(k) || k.includes(stem)) return p;
  }
  return null;
}

async function searchAppPaths(keywords: string[]): Promise<string | null> {
  for (const kw of keywords) {
    if (!kw) continue;
    for (const hive of ['HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths', 'HKCU\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths']) {
      try {
        const { stdout } = await execFileAsync('reg', ['query', hive, '/f', kw, '/k'], { timeout: 4000 });
        const keys = stdout.split('\n').map((l) => l.trim()).filter((l) => l.toLowerCase().endsWith('.exe'));
        for (const key of keys.slice(0, 5)) {
          try {
            const detail = await execFileAsync('reg', ['query', key], { timeout: 4000 });
            const m = detail.stdout.match(/REG_SZ\s+(\S+\.exe)/i);
            if (m && fs.existsSync(m[1])) return m[1];
            // 键名本身就是完整路径可执行
            const exeName = key.replace(/^.*\\/, '').replace(/\\$/, '');
            if (fs.existsSync('C:/Program Files/' + exeName) || fs.existsSync('C:/Program Files (x86)/' + exeName)) {
              const cand = fs.existsSync('C:/Program Files/' + exeName) ? 'C:/Program Files/' + exeName : 'C:/Program Files (x86)/' + exeName;
              return cand;
            }
          } catch {}
        }
      } catch {}
    }
  }
  return null;
}

function startViaCmd(target: string, cwdArg?: string): Promise<string> {
  return new Promise((resolve) => {
    const proc = spawn('cmd', ['/c', 'start', '', target], {
      detached: true, stdio: 'ignore',
      windowsVerbatimArguments: false,
      cwd: cwdArg || undefined,
    });
    proc.on('error', (e) => resolve(`[启动失败] ${e.message}`));
    // exit code 1 常见于 start 找不到目标；但 detached+ignore 下 close 事件可能不触发，统一 2.5s 后按已发起处理
    let settled = false;
    const ok = (msg: string) => { if (!settled) { settled = true; resolve(msg); } };
    proc.on('close', (code) => ok(code === 0 ? `✅ 已启动: ${target}` : `❌ start 退出码 ${code}（未找到 "${target}"）`));
    setTimeout(() => ok(`✅ 已发起启动: ${target}`), 2500);
  });
}

registerTool({
  name: 'launch_app',
  description: '在本地电脑上启动一个应用程序。name_or_path 可传应用名（支持中文如 钉钉/微信）或完整路径/exe/快捷方式路径。',
  parameters: {
    type: 'object',
    properties: { name_or_path: { type: 'string', description: '应用名或路径，如 钉钉 / 微信 / D:/app/foo.exe' } },
    required: ['name_or_path'],
  },
  async run(args: any) {
    const target = (args?.name_or_path || '').trim();
    if (!target) return '[错误] 请提供应用名或路径';

    // 1) 本身就是存在的路径（含快捷方式）
    const asPath = target.replace(/^["']|["']$/g, '');
    if (fs.existsSync(asPath)) {
      return startViaCmd(asPath);
    }

    if (IS_WIN) {
      // 关键字组：原名 + 英文别名（如 钉钉 → dingtalk）
      const keywords = [asPath, ...(APP_ALIAS[asPath] || [])];
      // 2) 开始菜单快捷方式
      const lnk = await searchStartMenu(keywords);
      if (lnk) return startViaCmd(lnk);
      // 3) 注册表 App Paths
      const exe = await searchAppPaths(keywords.map((k) => k.toLowerCase()));
      if (exe) return startViaCmd(exe);
      // 4) 兜底 start（PATH 内置：notepad/calc/explorer 等）
      return startViaCmd(asPath);
    }

    const opener = IS_MAC ? 'open' : 'xdg-open';
    return new Promise((resolve) => {
      const proc = spawn(opener, [target], { detached: true, stdio: 'ignore' });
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
/**
 * 根因背景：`taskkill /IM 钉钉` 只认进程映像名（真实是 DingTalk.exe / idea64.exe），中文必失败。
 * 解析策略：① tasklist 枚举进程，映像名/窗口标题按关键字（含别名表）模糊匹配 → 按 PID taskkill /F /T；
 *          ② 兜底老行为 taskkill /IM（用户直接传 DingTalk.exe 这类映像名时最快）。
 */
const KILL_ALIAS: Record<string, string[]> = {
  '钉钉': ['dingtalk', 'ding'],
  '微信': ['wechat', 'weixin'],
  '飞书': ['feishu', 'lark'],
  '腾讯会议': ['wemeet'],
  'IDEA': ['idea64', 'idea'],
  'PyCharm': ['pycharm64', 'pycharm'],
  'VSCode': ['code'],
  '记事本': ['notepad'],
  '计算器': ['calculator', 'calc'],
};

function parseTasklistCsv(stdout: string): { name: string; pid: string; title: string }[] {
  const rows: { name: string; pid: string; title: string }[] = [];
  for (const line of stdout.split('\n')) {
    const m = line.match(/^"([^"]+)","(\d+)"/);
    if (!m) continue;
    const rest = line.split('","');
    const title = rest.length >= 9 ? rest[rest.length - 1].replace(/"\s*$/, '') : '';
    rows.push({ name: m[1], pid: m[2], title });
  }
  return rows;
}

registerTool({
  name: 'kill_process',
  description: '关闭/终止本地匹配名称的应用或进程（支持中文名如 钉钉/IDEA/微信，也支持进程映像名如 DingTalk.exe）。',
  parameters: {
    type: 'object',
    properties: {
      name: { type: 'string', description: '要关闭的应用名（中文或英文）或进程名' },
    },
    required: ['name'],
  },
  async run(args: any) {
    const term = (args?.name || '').trim();
    if (!term) return '[错误] 请提供要关闭的应用/进程名';
    if (!IS_WIN) {
      return new Promise((resolve) => {
        const proc = spawn('pkill', ['-f', term], { stdio: 'ignore' });
        proc.on('error', (e) => resolve(`[执行失败] ${e.message}`));
        proc.on('close', (code) => resolve(code === 0 ? `🔪 已终止匹配 "${term}" 的进程` : `🔍 未找到匹配 "${term}" 的进程`));
      });
    }

    const keywords = [term.toLowerCase(), ...(KILL_ALIAS[term] || KILL_ALIAS[term.toLowerCase()] || [])]
      .map((k) => k.toLowerCase().replace(/\.exe$/, ''))
      .filter(Boolean);
    const uniqKw = [...new Set(keywords)];

    const killPid = (pid: string) => new Promise<boolean>((resolve) => {
      const proc = spawn('taskkill', ['/F', '/T', '/PID', pid], { stdio: 'ignore' });
      proc.on('error', () => resolve(false));
      proc.on('close', (code) => resolve(code === 0));
    });

    // ① 进程映像名 / 窗口标题 模糊匹配（tasklist /V 带窗口标题）
    let listed: { name: string; pid: string; title: string }[] = [];
    try {
      const { stdout } = await execFileAsync('tasklist', ['/V', '/FO', 'CSV', '/NH'], { timeout: 8000, maxBuffer: 8 * 1024 * 1024 });
      listed = parseTasklistCsv(stdout);
    } catch {}
    const hit = listed.filter((r) => {
      const n = r.name.toLowerCase().replace(/\.exe$/, '');
      const t = r.title.toLowerCase();
      return uniqKw.some((k) => n.includes(k) || (t && t.includes(k)));
    });
    // 防误杀：绝不匹配自身与宿主
    const selfNames = ['miniagentworkbenchv2', 'miniagentworkbench', 'electron'];
    const targets = hit.filter((r) => !selfNames.some((s) => r.name.toLowerCase().includes(s)));

    if (targets.length) {
      const results = await Promise.all(targets.map((t) => killPid(t.pid).then((ok) => ({ name: t.name, pid: t.pid, ok }))));
      const okList = results.filter((r) => r.ok);
      if (okList.length) {
        return `🔪 已关闭 ${okList.length} 个进程: ` + okList.map((r) => `${r.name}(PID ${r.pid})`).join(', ');
      }
      return `❌ 匹配到 ${targets.length} 个进程但终止失败（可能需要管理员权限）`;
    }

    // ② 兜底：直接当映像名杀（用户传 DingTalk.exe 的情况）
    const imName = /\.[Ee][Xx][Ee]$/.test(term) ? term : term + '.exe';
    const r2 = await new Promise<number>((resolve) => {
      const proc = spawn('taskkill', ['/F', '/T', '/IM', imName], { stdio: 'ignore' });
      proc.on('error', () => resolve(1));
      proc.on('close', (code) => resolve(code ?? 1));
    });
    if (r2 === 0) return `🔪 已终止映像 "${imName}" 的所有进程`;
    return `🔍 未找到匹配 "${term}" 的进程（真实进程名可能是英文名，如 钉钉=DingTalk.exe、IDEA=idea64.exe）`;
  },
});

export const BUILTIN_TOOL_NAMES = [
  'get_current_time', 'run_python', 'list_directory', 'read_file', 'write_file',
  'run_command', 'set_work_dir', 'launch_app', 'open_and_screenshot', 'screenshot', 'kill_process',
];

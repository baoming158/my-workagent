import os
import sys
import json
import subprocess
import shutil
import tempfile
import datetime
import io
import contextlib
import time
import zoneinfo
from config import TOOL_TIMEOUT, SCREENSHOTS_DIR

# 工具注册表：每个工具 = 一份给 LLM 看的 JSON Schema 描述 + 一个本地执行函数。
TOOL_REGISTRY = {}


def tool(name, description, parameters):
    def deco(fn):
        TOOL_REGISTRY[name] = {
            "function": {
                "name": name,
                "description": description,
                "parameters": parameters,
            },
            "fn": fn,
        }
        return fn
    return deco


@tool(
    "get_current_time",
    "获取当前日期和时间。可传入时区名（如 Asia/Shanghai、UTC）。",
    {
        "type": "object",
        "properties": {
            "timezone": {"type": "string", "description": "IANA 时区名，缺省为本地时区"}
        },
        "required": [],
    },
)
def get_current_time(timezone=None):
    try:
        tz = zoneinfo.ZoneInfo(timezone) if timezone else None
    except Exception:
        tz = None
    now = datetime.datetime.now(tz)
    return now.strftime("%Y-%m-%d %H:%M:%S %Z")


@tool(
    "run_python",
    "在隔离子进程中执行 Python 代码并返回 stdout/stderr。用于计算、数据处理、演示等。",
    {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "要执行的 Python 源代码"}
        },
        "required": ["code"],
    },
)
def _inline_run_python(code: str) -> str:
    """frozen 态（PyInstaller 打包）的 inline 执行路径。

    原因：打包后 sys.executable = MiniAgentWorkbench.exe，
    原 subprocess.run([sys.executable, codefile]) 会派生一个完全相同的 exe，
    它会再次创建 pywebview 窗口 + 启动 uvicorn，永远不会自然退出，
    直到 TOOL_TIMEOUT 触发 -> 用户看到"执行超时"。

    解决：在 main 进程里直接 exec(code, sandbox_globals) + 收集 stdout/stderr。
    风险：没有 OS 级 sandbox 边界；这是给本机用户跑的演示工具，信任度高，可接受。
    """
    buf_out, buf_err = io.StringIO(), io.StringIO()
    g = {"__name__": "__sandbox__", "__builtins__": __builtins__}
    try:
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            exec(code, g)
    except SystemExit as e:
        return f"[执行退出] SystemExit: {e.code}"
    except Exception as e:
        return f"[执行出错] {type(e).__name__}: {e}"
    out = (buf_out.getvalue() + buf_err.getvalue()).strip()
    return out[:4000] or "[无输出]"


def run_python(code: str):
    if getattr(sys, "frozen", False):
        # 打包态：走 inline exec，避免子进程又开 webview 永远 hang
        return _inline_run_python(code)
    fd, path = tempfile.mkstemp(suffix=".py")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(code)
        try:
            proc = subprocess.run(
                [sys.executable, path],
                capture_output=True,
                text=True,
                timeout=TOOL_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            return f"[执行超时] 超过 {TOOL_TIMEOUT} 秒被终止"
        out = (proc.stdout or "") + (proc.stderr or "")
        return out.strip()[:4000] or "[无输出]"
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def tools_for_llm():
    return [v["function"] for v in TOOL_REGISTRY.values()]


def execute_tool(name, args):
    entry = TOOL_REGISTRY.get(name)
    if not entry:
        return f"[未知工具] {name}"
    try:
        return str(entry["fn"](**args))
    except Exception as e:
        return f"[工具执行出错] {type(e).__name__}: {e}"


# ---------- 文件系统工具（类 WorkBuddy 的基础本地能力） ----------

# 安全上限：防止一次读出几 GB 把上下文撑爆
MAX_READ_BYTES = 50_000
MAX_DIR_ENTRIES = 500


def _resolve_path(path: str) -> str:
    """把 ~、常见别名（桌面/Desktop）、相对路径展开成绝对路径，统一用正斜杠。"""
    if not path:
        return path
    s = path.strip().strip('"').strip("'")
    # 别名：桌面/Desktop -> 当前用户的桌面目录（覆盖最常见误用）
    home = os.path.expanduser("~")
    aliases = {
        "桌面": os.path.join(home, "Desktop"),
        "desktop": os.path.join(home, "Desktop"),
        "~/桌面": os.path.join(home, "Desktop"),
        "~/desktop": os.path.join(home, "Desktop"),
        "~/Desktop": os.path.join(home, "Desktop"),
        "下载": os.path.join(home, "Downloads"),
        "downloads": os.path.join(home, "Downloads"),
        "~/下载": os.path.join(home, "Downloads"),
        "~/Downloads": os.path.join(home, "Downloads"),
        "文档": os.path.join(home, "Documents"),
        "documents": os.path.join(home, "Documents"),
        "~/文档": os.path.join(home, "Documents"),
        "~/Documents": os.path.join(home, "Documents"),
    }
    if s in aliases:
        s = aliases[s]
    else:
        # 大小写不敏感兜底（Desktop/ desktop/ DESKTOP 都行）
        lower = s.lower()
        for k, v in aliases.items():
            if k.lower() == lower:
                s = v
                break
    return os.path.abspath(os.path.expanduser(s)).replace("\\", "/")


@tool(
    "list_directory",
    "列出指定路径下的文件和文件夹。path 必填；max_depth 控制递归深度（0=只列当前层，默认 1），show_hidden 是否显示隐藏文件（默认 false）。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "要查看的目录路径，如 D:\\ 或 D:/git_work"},
            "max_depth": {"type": "integer", "description": "递归深度，0=仅当前层，默认 1，最大 3"},
            "show_hidden": {"type": "boolean", "description": "是否包含隐藏/系统文件，默认 false"},
        },
        "required": ["path"],
    },
)
def list_directory(path: str, max_depth: int = 1, show_hidden: bool = False):
    base = _resolve_path(path)
    if not os.path.isdir(base):
        return f"[错误] 路径不存在或不是目录: {base}"

    depth = max(0, min(int(max_depth or 0), 3))
    lines = []
    count = 0

    def walk(dir_path: str, cur: int):
        nonlocal count
        if count >= MAX_DIR_ENTRIES:
            return
        try:
            entries = sorted(os.listdir(dir_path), key=lambda x: (not os.path.isdir(os.path.join(dir_path, x)), x.lower()))
        except PermissionError:
            lines.append(f"{'  ' * cur}[无权限访问] {dir_path}")
            return
        except OSError as e:
            lines.append(f"{'  ' * cur}[读取失败] {dir_path}: {e}")
            return
        for name in entries:
            if not show_hidden and (name.startswith(".") or name.startswith("$")):
                continue
            full = os.path.join(dir_path, name)
            try:
                is_dir = os.path.isdir(full)
            except OSError:
                continue
            marker = "📁" if is_dir else "📄"
            lines.append(f"{'  ' * cur}{marker} {name}")
            count += 1
            if count >= MAX_DIR_ENTRIES:
                lines.append(f"{'  ' * cur}... 已达 {MAX_DIR_ENTRIES} 条上限，截断")
                return
            if is_dir and cur < depth:
                walk(full, cur + 1)

    walk(base, 0)
    header = f"📂 目录: {base}（递归深度 {depth}）"
    return header + "\n" + "\n".join(lines) if lines else header + "\n（空目录）"


@tool(
    "read_file",
    "读取文本文件内容。path 必填；start_line 从第几行开始（默认 0），max_lines 限制最多读多少行（默认 200）。单次最多读 50KB，适合看代码/配置文件/小文档。",
    {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件绝对路径"},
            "start_line": {"type": "integer", "description": "起始行号，从 0 开始，默认 0"},
            "max_lines": {"type": "integer", "description": "最多读取行数，默认 200，最大 1000"},
        },
        "required": ["path"],
    },
)
def read_file(path: str, start_line: int = 0, max_lines: int = 200):
    p = _resolve_path(path)
    if not os.path.isfile(p):
        return f"[错误] 文件不存在: {p}"
    start = max(0, int(start_line or 0))
    limit = max(1, min(int(max_lines or 200), 1000))
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            chunk = f.read(MAX_READ_BYTES + 1)
    except PermissionError:
        return f"[错误] 无权限读取: {p}"
    except OSError as e:
        return f"[错误] 读取失败: {type(e).__name__}: {e}"

    truncated = len(chunk) > MAX_READ_BYTES
    if truncated:
        chunk = chunk[:MAX_READ_BYTES]

    lines = chunk.splitlines()
    body = "\n".join(lines[start:start + limit])
    note = []
    if start:
        note.append(f"已跳过前 {start} 行")
    if len(lines) > start + limit:
        note.append(f"仅显示第 {start+1}–{start+limit} 行（共 {len(lines)} 行）")
    if truncated:
        note.append(f"⚠️ 文件超过 50KB，已截断；请用 start_line 续读")
    suffix = ("\n\n[" + "；".join(note) + "]") if note else ""
    return f"📄 {p}\n{body}{suffix}"


# ---------- 启动本地应用（类 WorkBuddy 的"打开软件"能力） ----------

# 常见应用的标准安装路径（命中率高的优先候选）
_KNOWN_APPS = {
    "钉钉": [
        r"C:\Program Files (x86)\DingTalk\DingTalk.exe",
        r"C:\Program Files\DingTalk\DingTalk.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\DingTalk\DingTalk.exe"),
    ],
    "微信": [
        r"C:\Program Files (x86)\Tencent\WeChat\WeChat.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\WeChat\WeChat.exe"),
    ],
    "qq": [r"C:\Program Files (x86)\Tencent\QQ\Bin\QQ.exe"],
    "浏览器": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"],
}

# macOS 常见应用的中英映射（bundle 显示名 -> 候选 .app 包名）
_KNOWN_APPS_MAC = {
    "微信": ["WeChat"],
    "wechat": ["WeChat"],
    "钉钉": ["DingTalk", "DingTalkLite"],
    "dingtalk": ["DingTalk"],
    "qq": ["QQ"],
    "企业微信": ["WeCom", "企业微信"],
    "wxwork": ["WeCom"],
    "浏览器": ["Google Chrome", "Safari", "Microsoft Edge", "Arc"],
    "chrome": ["Google Chrome"],
    "safari": ["Safari"],
    "edge": ["Microsoft Edge"],
    "firefox": ["Firefox"],
    "vscode": ["Visual Studio Code"],
    "vs code": ["Visual Studio Code"],
    "记事本": ["TextEdit"],
    "notepad": ["TextEdit"],
}


@tool(
    "launch_app",
    "在本地电脑上启动一个应用程序。name_or_path 可传应用完整路径（Windows 传 .exe / macOS 传 .app），也可传应用名（钉钉/微信/QQ/浏览器/Chrome/Safari 等）。会后台启动，不阻塞对话。",
    {
        "type": "object",
        "properties": {
            "name_or_path": {
                "type": "string",
                "description": "应用名或应用绝对路径，例如 钉钉、微信、/Applications/WeChat.app、C:\\Program Files (x86)\\DingTalk\\DingTalk.exe",
            }
        },
        "required": ["name_or_path"],
    },
)
def launch_app(name_or_path: str):
    target = (name_or_path or "").strip()
    if not target:
        return "[错误] 请提供应用名或路径"

    exe = _find_app(target)
    if not exe:
        return f"[未找到] 无法定位应用: {target}。请直接提供应用的完整路径，或确认该软件已安装。"

    try:
        if sys.platform == "darwin":
            # macOS：用 Launch Services 非阻塞启动；支持 .app 路径或 bundle 名
            if os.path.isdir(exe) and exe.endswith(".app"):
                subprocess.Popen(["open", exe], shell=False)
            else:
                subprocess.Popen(["open", "-a", exe], shell=False)
            return f"✅ 已启动: {exe}"
        if os.name == "nt":
            os.startfile(exe)  # Windows 原生非阻塞打开，支持 exe/lnk/url/文件
        else:
            subprocess.Popen([exe], shell=False)
        return f"✅ 已启动: {exe}"
    except Exception as e:
        # 兜底：用 subprocess 启动
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-a", exe], shell=False)
            elif os.name == "nt":
                os.startfile(exe)
            else:
                subprocess.Popen([exe], shell=False)
            return f"✅ 已启动（备用方式）: {exe}"
        except Exception as e2:
            return f"[启动失败] 主方式: {type(e).__name__}: {e}；备用: {type(e2).__name__}: {e2}"


def _find_app(target: str):
    """按 路径 → 已知映射 → 系统应用目录 → Spotlight → open 兜底的顺序定位应用。"""
    if sys.platform == "darwin":
        return _find_app_macos(target)

    # 1. 直接当作路径
    if os.path.isfile(_resolve_path(target)):
        return _resolve_path(target)

    key = target.lower()
    # 2. 已知应用名映射
    for app_name, paths in _KNOWN_APPS.items():
        if key in (app_name.lower(), app_name):
            for p in paths:
                if os.path.isfile(p):
                    return p
    # 2b. target 形如某个已知应用的 exe 名
    for paths in _KNOWN_APPS.values():
        for p in paths:
            base = os.path.basename(p).lower()
            if base == key or base == key + ".exe":
                if os.path.isfile(p):
                    return p

    # 3. 在 PATH 中查找
    exe_name = target if target.lower().endswith(".exe") else target + ".exe"
    found = shutil.which(exe_name)
    if found:
        return found

    # 4. 在常见安装根的第一层子目录找 <target>.exe
    roots = [
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("LOCALAPPDATA", r"C:\Users\Administrator\AppData\Local"),
    ]
    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            for sub in os.listdir(root):
                cand = os.path.join(root, sub, exe_name)
                if os.path.isfile(cand):
                    return cand
        except OSError:
            continue

    # 5. 在开始菜单快捷方式（.lnk）里找同名项：可启动 Store/UWP/普通应用，无需管理员权限
    start_roots = [
        os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
        r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs",
    ]
    for sr in start_roots:
        if not os.path.isdir(sr):
            continue
        try:
            for dp, dn, fn in os.walk(sr, onerror=lambda e: None):
                if dp[len(sr):].count(os.sep) > 3:
                    dn[:] = []
                    continue
                for f in fn:
                    fl = f.lower()
                    if not fl.endswith(".lnk"):
                        continue
                    if key not in fl and key.replace(".exe", "") not in fl:
                        continue
                    # 排除卸载/帮助/官网等附属快捷方式，避免误启动
                    if any(b in fl for b in ("卸载", "uninstall", "帮助", "help",
                                             "readme", "网址", "website", "官网", "修复", "official")):
                        continue
                    return os.path.join(dp, f)
        except OSError:
            continue
    return None


def _find_app_macos(target: str):
    """macOS 应用定位：.app 路径 / 中英别名 / Applications 目录 / Spotlight / open -a 兜底。"""
    t = (target or "").strip()
    key = t.lower()
    home = os.path.expanduser("~")

    # 0. 直接给 .app 路径或内部二进制路径
    resolved = _resolve_path(t)
    if os.path.isdir(resolved) and resolved.endswith(".app"):
        return resolved
    if os.path.isfile(resolved):
        return resolved

    # 0b. 相对 .app 名（如 WeChat.app）去常见 Applications 目录找
    if t.endswith(".app"):
        for base in ["/Applications", "/System/Applications", os.path.join(home, "Applications")]:
            full = os.path.join(base, t)
            if os.path.isdir(full):
                return full

    # 1. 已知别名映射：命中中文/英文关键词 → 返回真实 .app 路径或 bundle 名
    for app_name, bundle_names in _KNOWN_APPS_MAC.items():
        if key in (app_name.lower(), app_name):
            for bn in bundle_names:
                for base in ["/Applications", "/System/Applications", os.path.join(home, "Applications")]:
                    full = os.path.join(base, bn + ".app")
                    if os.path.isdir(full):
                        return full
            # 应用已安装但不在常规目录时，交给 Launch Services 兜底
            return bundle_names[0]

    # 2. 在 Applications 目录里按包名模糊匹配
    candidates = []
    search_roots = ["/Applications", "/System/Applications", os.path.join(home, "Applications")]
    for root in search_roots:
        if not os.path.isdir(root):
            continue
        try:
            for name in os.listdir(root):
                if not name.endswith(".app"):
                    continue
                bundle = name[:-4]
                bl = bundle.lower()
                if bl == key or key in bl or key.replace(" ", "") in bl.replace(" ", ""):
                    candidates.append((root, name, bundle))
        except OSError:
            continue
    if candidates:
        # 精确匹配优先
        for root, name, bundle in candidates:
            if bundle.lower() == key:
                return os.path.join(root, name)
        return os.path.join(candidates[0][0], candidates[0][1])

    # 3. Spotlight（mdfind）按显示名搜索
    try:
        out = subprocess.run(
            ["mdfind", f'kMDItemKind == "Application" && kMDItemDisplayName == "{t}"*'],
            capture_output=True, text=True, timeout=5,
        ).stdout
        for line in out.splitlines():
            line = line.strip()
            if line.endswith(".app") and os.path.isdir(line):
                return line
    except Exception:
        pass

    # 4. 最终兜底：让 open -a 自己通过 Launch Services 解析
    return t


def _launch_macos(exe: str):
    """macOS 非阻塞启动应用：.app 包路径用 `open`，bundle 名用 `open -a`。"""
    if os.path.isdir(exe) and exe.endswith(".app"):
        subprocess.Popen(["open", exe], shell=False)
    else:
        subprocess.Popen(["open", "-a", exe], shell=False)


# ---------- 窗口 / 强制刷新辅助 ----------
def _find_window_by_title(sub: str):
    """查找当前可见窗口。Windows 返回 (hwnd, rect)；macOS 返回 (win_dict, rect)。"""
    if sys.platform == "darwin":
        return _find_window_by_title_mac(sub)
    try:
        import win32gui
    except Exception:
        return None, None
    found = [None]

    def _cb(h, _):
        t = win32gui.GetWindowText(h)
        if sub in t and win32gui.IsWindowVisible(h) and not found[0]:
            found[0] = h

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    if found[0]:
        return found[0], win32gui.GetWindowRect(found[0])
    return None, None


def _find_window_by_title_mac(sub: str):
    """macOS：匹配 kCGWindowName（窗口标题）或 kCGWindowOwnerName（应用进程名）。
    支持中文别名（如「钉钉」→ 匹配 owner='DingTalk'）。

    注意：现代 macOS 应用窗口的 kCGWindowName 通常为空（统一交通灯按钮左侧无文字），
    必须依赖 kCGWindowOwnerName 匹配。"""
    try:
        import Quartz
    except Exception:
        return None, None

    # 构造匹配关键字集合：原名 + 中文别名对应的英文 bundle 名
    keys = {sub}
    for app_name, bundles in _KNOWN_APPS_MAC.items():
        if sub == app_name or sub in app_name:
            keys.update(bundles)
    keys_lower = {k.lower() for k in keys if k}

    window_list = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    matches = []
    for win in window_list:
        title = win.get(Quartz.kCGWindowName, "")
        owner = win.get(Quartz.kCGWindowOwnerName, "")
        alpha = win.get(Quartz.kCGWindowAlpha, 0)
        if alpha <= 0:
            continue
        # 优先精确匹配 owner（"DingTalk" 完整匹配），其次 title，最后子串匹配
        owner_l = owner.lower()
        title_l = title.lower()
        exact = any(k and owner_l == k for k in keys_lower)
        contains = False
        if not exact:
            for k in keys_lower:
                if k and (k in title_l or k in owner_l):
                    contains = True
                    break
        if not (exact or contains):
            continue
        bounds = win.get(Quartz.kCGWindowBounds)
        if not bounds:
            continue
        x, y = int(bounds.get("X", 0)), int(bounds.get("Y", 0))
        w, h = int(bounds.get("Width", 0)), int(bounds.get("Height", 0))
        if w <= 0 or h <= 0:
            continue
        layer = int(win.get(Quartz.kCGWindowLayer, 0))
        matches.append((win, x, y, w, h, layer, exact))

    if not matches:
        return None, None

    # 排序：精确匹配优先；layer=0（普通窗口）优先；面积大的优先
    matches.sort(key=lambda m: (-m[6], abs(m[5]), -(m[3] * m[4])))
    win, x, y, w, h, *_ = matches[0]

    # Quartz 返回的是物理像素（左下角原点），Pillow/screencapture 期望逻辑坐标（左上角原点）。
    # 用 NSScreen 获取缩放因子和逻辑屏幕高度做转换。
    try:
        from Cocoa import NSScreen
        screen = NSScreen.mainScreen() or NSScreen.screens()[0]
        scale = float(screen.backingScaleFactor())
        logical_h = float(screen.frame().size.height)
    except Exception:
        scale, logical_h = 1.0, None
    if scale and logical_h:
        x_log = x / scale
        y_log_from_bottom = y / scale
        w_log = w / scale
        h_log = h / scale
        y_top = logical_h - y_log_from_bottom - h_log
        return win, (int(x_log), int(y_top), int(x_log + w_log), int(y_top + h_log))
    # 兜底：未取到缩放因子时直接传物理坐标
    return win, (x, y, x + w, y + h)


def _wait_for_window_title(sub: str, timeout: float = 10.0, poll: float = 0.4):
    """轮询等待标题含 sub 的可见窗口出现，返回平台相关的窗口句柄或 None。"""
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        win, _ = _find_window_by_title(sub)
        if win:
            return win
        time.sleep(poll)
    return None


def _force_refresh_known_app(window_title: str):
    """对已知会出现「过期 UI」的应用（目前覆盖钉钉登录二维码），**真正杀进程**后重新拉起，
    确保拿到全新 UI。仅在 window_title 命中已知应用名时生效，避免误关。"""
    if sys.platform == "darwin":
        return _force_refresh_known_app_mac(window_title)
    return _force_refresh_known_app_windows(window_title)


def _force_refresh_known_app_windows(window_title: str):
    """Windows：钉钉单实例，os.startfile 只会前置旧窗口，必须 taskkill 杀进程树后重启。"""
    import time
    if not window_title:
        return False
    targets = []  # [(应用名, 进程名列表)]
    wl = window_title.lower()
    if "钉钉" in window_title or "dingtalk" in wl:
        targets.append(("钉钉", ["DingTalk.exe", "DingTalkLite.exe", "DingTalkLauncher.exe"]))
    if not targets:
        return False

    killed_any = False
    for app_name, proc_names in targets:
        # 1) 真杀进程（先杀主进程，再杀进程树；并发杀，避开单实例复用）
        for n in proc_names:
            try:
                subprocess.run(["taskkill", "/F", "/T", "/IM", n],
                               capture_output=True, timeout=8)
            except Exception:
                pass
        # 兜底：枚举所有含 DingTalk 的进程，逐个 kill（防漏网子进程）
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            out = subprocess.run(
                ["wmic", "process", "where", "name like '%DingTalk%'", "get", "ProcessId,Name"],
                capture_output=True, text=True, timeout=8, startupinfo=si
            ).stdout
            for line in (out or "").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    try:
                        subprocess.run(["taskkill", "/F", "/PID", parts[1]],
                                       capture_output=True, timeout=5)
                        killed_any = True
                    except Exception:
                        pass
        except Exception:
            pass
        time.sleep(2.0)  # 让钉钉的托盘/服务进程完全退出

        # 2) 重启 —— 用 Popen 直接调 exe（绕过 ShellExecute 单实例协调）
        exe = _find_app(app_name)
        if not exe:
            continue
        try:
            subprocess.Popen([exe], shell=False, close_fds=True)
        except Exception:
            try:
                if os.name == "nt":
                    os.startfile(exe)
                else:
                    subprocess.Popen([exe], shell=False)
            except Exception:
                continue

        # 3) 等窗口出现，再 settle 让二维码渲染
        if _wait_for_window_title(window_title, timeout=15):
            time.sleep(3.0)  # 钉钉启动到显示登录码需要 2~4 秒
            return True
    return killed_any


def _force_refresh_known_app_mac(window_title: str):
    """macOS：pkill 杀掉钉钉相关进程后，用 open -a 重启，拿到全新登录二维码。"""
    import time
    if not window_title:
        return False
    targets = []
    wl = window_title.lower()
    if "钉钉" in window_title or "dingtalk" in wl:
        targets.append(("钉钉", ["DingTalk", "DingTalkLite"]))
    if not targets:
        return False

    for app_name, proc_keywords in targets:
        # 1) 杀进程（含子进程/相关守护）
        for kw in proc_keywords:
            try:
                subprocess.run(["pkill", "-9", "-f", kw],
                               capture_output=True, timeout=5)
            except Exception:
                pass
        time.sleep(2.0)  # 让托盘/服务进程退出

        # 2) 重启
        exe = _find_app(app_name)
        if not exe:
            continue
        try:
            _launch_macos(exe)
        except Exception:
            continue

        # 3) 等窗口出现，再 settle 让二维码渲染
        if _wait_for_window_title(window_title, timeout=15):
            time.sleep(3.0)
            return True
    return bool(targets)


@tool(
    "open_and_screenshot",
    "原子化「打开应用并立即截图」：先启动应用，轮询等待目标窗口出现，短暂 settle 后立刻截图。适合「打开钉钉并截图」这类对时效敏感（二维码 1~2 分钟即过期）的场景。",
    {
        "type": "object",
        "properties": {
            "name_or_path": {"type": "string", "description": "应用名或 exe 路径（钉钉/微信/QQ/浏览器等，或完整路径）"},
            "window_title": {"type": "string", "description": "可选，要截的窗口标题关键字（如 钉钉）；留空则用应用名作标题关键字"},
            "settle_seconds": {"type": "integer", "description": "窗口出现后再等几秒让 UI 渲染，默认 2，上限 8"},
            "max_wait": {"type": "integer", "description": "等待窗口出现的最长时间（秒），默认 12，上限 30"},
            "refresh_qr": {"type": "boolean", "description": "若为 true 且目标是钉钉，会先关闭再重开以拿到全新登录二维码，默认 false"},
        },
        "required": ["name_or_path"],
    },
)
def open_and_screenshot(name_or_path: str, window_title: str = "", settle_seconds: int = 2, max_wait: int = 12, refresh_qr: bool = False):
    import time
    target = (name_or_path or "").strip()
    if not target:
        return "[错误] 请提供应用名或 exe 路径"
    exe = _find_app(target)
    if not exe:
        return f"[未找到] 无法定位应用: {target}"

    wl = (window_title or target).strip()
    # 1) 可选：强制刷新（关旧+启新），主要给钉钉登录码过期用
    if refresh_qr:
        if not _force_refresh_known_app(wl):
            # 不在已知列表或刷新失败，退回普通启动
            try:
                if sys.platform == "darwin":
                    _launch_macos(exe)
                elif os.name == "nt":
                    os.startfile(exe)
                else:
                    subprocess.Popen([exe], shell=False)
            except Exception as e:
                return f"[启动失败] {type(e).__name__}: {e}"
    else:
        # 2) 正常启动
        try:
            if sys.platform == "darwin":
                _launch_macos(exe)
            elif os.name == "nt":
                os.startfile(exe)
            else:
                subprocess.Popen([exe], shell=False)
        except Exception as e:
            return f"[启动失败] {type(e).__name__}: {e}"

    # 3) 轮询等待窗口
    win_handle = _wait_for_window_title(wl, timeout=min(max(1, max_wait), 30))
    if not win_handle:
        return f"[未检测到窗口] 启动 {exe} 后 {max_wait}s 内没出现标题含「{wl}」的窗口"
    # 4) 短暂 settle 让 UI 渲染
    time.sleep(max(0, min(int(settle_seconds or 0), 8)))
    # 5) 截窗口
    try:
        from PIL import ImageGrab
        if sys.platform == "darwin":
            _, rect = _find_window_by_title_mac(wl)
            if not rect:
                return "[截图失败] macOS 下未获取到窗口边界"
            img = ImageGrab.grab(bbox=rect)
        else:
            import win32gui
            rect = win32gui.GetWindowRect(win_handle)
            img = ImageGrab.grab(bbox=tuple(rect))
    except Exception as e:
        return f"[截图失败] {type(e).__name__}: {e}"
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(SCREENSHOTS_DIR, f"shot_{ts}.png")
    try:
        img.save(path)
    except Exception as e:
        return f"[保存失败] {type(e).__name__}: {e}"
    rel = "/screenshots/" + os.path.basename(path)
    w, h = img.size
    return (f"📸 已打开并截图（窗口「{wl}」，{w}×{h}）：\n\n"
            f"![screenshot]({rel})\n\n"
            f"🔗 [查看原图（新窗口打开）]({rel})")


# ---------- 截图工具（把界面/二维码回传给用户） ----------
# SCREENSHOTS_DIR 统一由 config.py 提供（指向 %LOCALAPPDATA%/MiniAgentWorkbench/screenshots）


@tool(
    "screenshot",
    "截取屏幕画面回传给用户。优先截指定窗口（window_title）或当前前台窗口（auto_window=True，自动聚焦刚启动的应用），否则截全屏。delay_seconds 等待几秒让窗口先弹出。",
    {
        "type": "object",
        "properties": {
            "delay_seconds": {"type": "integer", "description": "截图前等待秒数，默认 3，上限 15"},
            "window_title": {"type": "string", "description": "可选，截取标题含该字的窗口（如 钉钉），优先级最高"},
            "auto_window": {"type": "boolean", "description": "未指定 window_title 时，是否自动截当前前台窗口（默认 true，能聚焦到刚打开的应用）"},
            "refresh_qr": {"type": "boolean", "description": "若为 true 且 window_title 命中已知应用（钉钉），会先关闭再重开以拿到全新登录二维码，默认 false"},
        },
        "required": [],
    },
)
def screenshot(delay_seconds: int = 3, window_title: str = "", auto_window: bool = True, refresh_qr: bool = False):
    try:
        from PIL import ImageGrab
    except ImportError:
        return "[错误] 后端未安装 Pillow，请先 pip install Pillow"
    import time
    if delay_seconds:
        time.sleep(max(0, min(int(delay_seconds), 15)))

    # 强制刷新已知应用的过期 UI（如钉钉登录码），刷新后窗口会重建，让下方窗口选择重新匹配
    if refresh_qr and window_title:
        _force_refresh_known_app(window_title)

    bbox = None
    scope_label = None

    # 优先级：指定窗口标题 > 自动前台窗口 > 全屏
    if window_title:
        if sys.platform == "darwin":
            _, rect = _find_window_by_title_mac(window_title)
            if rect:
                bbox = rect
                scope_label = window_title
            else:
                scope_label = f"{window_title}（未找到）"
        else:
            try:
                import win32gui
                found = [None]

                def _cb(h, _):
                    t = win32gui.GetWindowText(h)
                    if window_title in t and win32gui.IsWindowVisible(h) and not found[0]:
                        found[0] = h

                win32gui.EnumWindows(_cb, None)
                if found[0]:
                    bbox = win32gui.GetWindowRect(found[0])
                    scope_label = window_title
                else:
                    scope_label = f"{window_title}（未找到）"
            except Exception:
                pass
    elif auto_window:
        if sys.platform == "darwin":
            # macOS 自动前台窗口：取当前最上层可聚焦窗口（近似）
            try:
                import Quartz
                window_list = Quartz.CGWindowListCopyWindowInfo(
                    Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                    Quartz.kCGNullWindowID,
                )
                # 取第一个有标题、非 Dock/通知的窗口
                for win in window_list:
                    title = win.get(Quartz.kCGWindowName, "")
                    alpha = win.get(Quartz.kCGWindowAlpha, 0)
                    owner = win.get(Quartz.kCGWindowOwnerName, "")
                    if title and alpha > 0 and owner not in ("Window Server", "Dock", "Notification Center"):
                        _, rect = _find_window_by_title_mac(title)
                        if rect:
                            bbox = rect
                            scope_label = title
                            break
            except Exception:
                pass
        else:
            try:
                import win32gui
                hwnd = win32gui.GetForegroundWindow()
                if hwnd and win32gui.IsWindowVisible(hwnd):
                    rect = win32gui.GetWindowRect(hwnd)
                    w, hh = rect[2] - rect[0], rect[3] - rect[1]
                    # 过滤过小或明显全屏窗口，避免截到桌面/任务栏
                    if 200 < w < 5000 and 200 < hh < 5000:
                        bbox = rect
                        try:
                            scope_label = win32gui.GetWindowText(hwnd) or "前台窗口"
                        except Exception:
                            scope_label = "前台窗口"
            except Exception:
                pass

    try:
        img = ImageGrab.grab(bbox=tuple(bbox)) if bbox else ImageGrab.grab()
    except Exception as e:
        return f"[截图失败] {type(e).__name__}: {e}（当前环境可能无显示器/桌面）"
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(SCREENSHOTS_DIR, f"shot_{ts}.png")
    try:
        img.save(path)
    except Exception as e:
        return f"[保存失败] {type(e).__name__}: {e}"
    rel = "/screenshots/" + os.path.basename(path)
    w, h = img.size
    scope = f'窗口「{scope_label}」' if scope_label else '全屏'
    return (f"📸 已截图（{scope}，{w}×{h}）：\n\n"
            f"![screenshot]({rel})\n\n"
            f"🔗 [查看原图（新窗口打开）]({rel})")


# ---------- 进程 / 服务管理（通用关闭工具） ----------
# 设计要点（解决「agent 说关 mmm.bat 没查到」的根因）：
#   .bat / .cmd 不是进程名，真正的进程是 cmd.exe，命令行里才含 mmm.bat。
#   所以不能 taskkill /IM mmm.bat，必须按 进程名 / 命令行 / 窗口标题 / 服务名 多路匹配。
#   本工具是通用的，关闭 mmm.bat、nginx、redis、DingTalk 等都走同一套逻辑。

@tool(
    "kill_process",
    "关闭/终止本地电脑上匹配名称的进程或服务（通用，可关闭任意服务，不止 mmm.bat）。name 可传：进程名（如 DingTalk.exe）、命令行关键字（如 mmm、mmm.bat）、窗口标题关键字、或 Windows 服务名/显示名。会按 进程名→命令行→窗口标题→服务 多路查找，先优雅结束、超时再强制杀进程树；force=true 直接强制终止（含子进程）。找不到时明确回报而非误报。",
    {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "要关闭的进程/服务名或关键字，例如 mmm.bat、mmm、DingTalk、nginx、redis"},
            "force": {"type": "boolean", "description": "是否直接强制终止（含进程树）。默认 false（先优雅结束）"},
        },
        "required": ["name"],
    },
)
def kill_process(name: str, force: bool = False):
    term = (name or "").strip()
    if not term:
        return "[错误] 请提供要关闭的进程/服务名（name）"
    if sys.platform == "win32":
        return _kill_process_windows(term, force)
    return _kill_process_posix(term, force)


def _kill_process_windows(term, force):
    """Windows：用 PowerShell 多路查找（进程名/命令行/窗口标题/服务）后终止。

    为什么用 PowerShell 而不是 taskkill /IM：
      taskkill /IM 只认精确镜像名（mmm.bat 不是镜像名），且不支持命令行模糊匹配，
      所以之前会「没查到」。Get-CimInstance 能拿到 Name+CommandLine，Get-Process 能拿
      MainWindowTitle，Get-Service 能拿服务名，三者并集后逐个 taskkill /PID（含 /T 杀进程树）。
    """
    ps = r'''
$OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$term = $args[0]
$force = [bool]::Parse($args[1])
$ErrorActionPreference = "SilentlyContinue"
# 注意：PowerShell 的 $PID 是自动变量（当前宿主进程 PID），大小写不敏感，
# 若用 $pid 当循环变量会被同名自动变量覆盖、恒等于宿主 PID 导致全部误判为自身跳过。
# 因此这里一律用 $procId 作为局部变量名，避开自动变量冲突。
$pids = @{}   # procId -> desc
$lines = @()

# 排除自身（宿主进程），避免把正在运行本工具的桌面端一起关了。
# 注意：只排除真正的宿主标识（冻结后的 MiniAgentWorkbench.exe、开发态的 launcher.py），
# 绝不能排除项目目录名（agent-scaffold 等）——否则会误伤任何从项目目录启动的目标进程。
$selfPid = $PID
$excludeCmd = @("MiniAgentWorkbench", "launcher.py")

# 1) 进程名 / 命令行（先收集再 foreach 遍历，避免管道闭包把匹配对象吞掉）
$matched = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -like "*$term*") -or ($_.CommandLine -and $_.CommandLine -like "*$term*")
}
foreach ($p in $matched) {
    $procId = $p.ProcessId
    if ($procId -eq $selfPid) { continue }
    $cmd = ($p.CommandLine -replace "`r|`n", " ").Trim()
    if (-not $cmd) { $cmd = $p.Name }
    $skip = $false
    foreach ($x in $excludeCmd) { if ($cmd -like "*$x*") { $skip = $true; break } }
    if ($skip) { continue }
    $pids[$procId] = "$($p.Name) | $cmd"
}

# 2) 窗口标题
$winProcs = Get-Process | Where-Object { $_.MainWindowTitle -and $_.MainWindowTitle -like "*$term*" }
foreach ($p in $winProcs) {
    $procId = $p.Id
    if ($procId -eq $selfPid) { continue }
    if (-not $pids.ContainsKey($procId)) {
        $pids[$procId] = "WindowTitle: $($p.MainWindowTitle) (Name=$($p.Name))"
    }
}

# 3) Windows 服务
$svcs = Get-Service | Where-Object { $_.Name -like "*$term*" -or $_.DisplayName -like "*$term*" }
foreach ($s in $svcs) {
    try {
        Stop-Service -Name $s.Name -Force -ErrorAction Stop
        $lines += "✅ 已停止服务: $($s.Name) ($($s.DisplayName))"
    } catch {
        $lines += "⚠️ 停止服务失败: $($s.Name) - $_"
    }
}

if ($pids.Count -eq 0 -and $svcs.Count -eq 0) {
    "🔍 未找到匹配 '$term' 的进程或服务（进程名/命令行/窗口标题/服务名 均不匹配）。"
    exit 0
}

foreach ($kv in $pids.GetEnumerator()) {
    $procId = $kv.Key; $desc = $kv.Value
    if ($force) {
        & taskkill /F /T /PID $procId 2>$null
    } else {
        & taskkill /PID $procId 2>$null
        Start-Sleep -Milliseconds 800
        & taskkill /F /T /PID $procId 2>$null
    }
    $lines += "🔪 已终止 PID=$procId ($desc)"
}
$lines -join "`n"
'''
    fd, path = tempfile.mkstemp(suffix=".ps1")
    try:
        # 必须带 BOM（utf-8-sig），否则 PowerShell 会按系统代码页(GBK)读取，
        # 导致脚本里的非 ASCII（中文/emoji）变成乱码、字符串语法断裂。
        with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
            f.write(ps)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", path, term, "true" if force else "false"],
            capture_output=True, timeout=30,
        )
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

    # PowerShell 在部分系统仍会按代码页输出，按字节捕获后做 UTF-8→GBK 回退
    def _decode(b):
        for enc in ("utf-8", "gbk", "cp936", "latin-1"):
            try:
                return b.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return b.decode("utf-8", "replace")

    out = _decode(proc.stdout).strip()
    err = _decode(proc.stderr).strip()
    if proc.returncode != 0 and not out:
        return f"[执行失败] kill 脚本返回 {proc.returncode}：{err[:500]}"
    return out or "[无输出]"


def _kill_process_posix(term, force):
    """macOS / Linux：pgrep 匹配进程名+命令行；launchctl 匹配服务。"""
    lines = []
    # 1) 进程名 + 命令行
    try:
        out = subprocess.run(["pgrep", "-fl", term],
                             capture_output=True, text=True, timeout=10).stdout
    except Exception:
        out = ""
    pids = {}
    for line in out.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            pids[int(parts[0])] = parts[1]
    # 排除自身（桌面端进程）
    self_pid = os.getpid()
    for pid, cmd in pids.items():
        if pid == self_pid:
            continue
        if force:
            try:
                subprocess.run(["kill", "-9", str(pid)],
                               capture_output=True, timeout=5)
                lines.append(f"🔪 已强制终止 PID={pid} ({cmd})")
            except Exception as e:
                lines.append(f"⚠️ 终止 PID={pid} 失败: {e}")
        else:
            try:
                subprocess.run(["kill", "-15", str(pid)],
                               capture_output=True, timeout=5)
                time.sleep(0.8)
                try:
                    os.kill(pid, 0)
                    # 仍存活 → 强杀
                    subprocess.run(["kill", "-9", str(pid)],
                                   capture_output=True, timeout=5)
                except OSError:
                    pass
                lines.append(f"🔪 已终止 PID={pid} ({cmd})")
            except Exception as e:
                lines.append(f"⚠️ 终止 PID={pid} 失败: {e}")
    # 2) launchd 服务（macOS）
    try:
        lc = subprocess.run(["launchctl", "list"],
                            capture_output=True, text=True, timeout=10).stdout
        for line in lc.splitlines()[1:]:
            cols = line.split()
            if len(cols) >= 3 and term.lower() in cols[-1].lower():
                label = cols[-1]
                try:
                    subprocess.run(["launchctl", "stop", label],
                                   capture_output=True, timeout=10)
                    lines.append(f"✅ 已停止 launchd 服务: {label}")
                except Exception as e:
                    lines.append(f"⚠️ 停止服务失败: {label} - {e}")
    except Exception:
        pass
    if not lines:
        return f"🔍 未找到匹配 '{term}' 的进程或 launchd 服务。"
    return "\n".join(lines)

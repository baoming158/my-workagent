import os
import sys
import json
import subprocess
import shutil
import tempfile
import datetime
import zoneinfo
from config import TOOL_TIMEOUT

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
def run_python(code: str):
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
    """把 ~ 和相对路径展开成绝对路径，统一用正斜杠。"""
    return os.path.abspath(os.path.expanduser(path)).replace("\\", "/")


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


@tool(
    "launch_app",
    "在本地电脑上启动一个应用程序。name_or_path 可传 exe 完整路径，也可传应用名（钉钉/微信/QQ/浏览器等）。会后台启动，不阻塞对话。",
    {
        "type": "object",
        "properties": {
            "name_or_path": {
                "type": "string",
                "description": "应用名或 exe 绝对路径，例如 钉钉 或 C:\\Program Files (x86)\\DingTalk\\DingTalk.exe",
            }
        },
        "required": ["name_or_path"],
    },
)
def launch_app(name_or_path: str):
    target = (name_or_path or "").strip()
    if not target:
        return "[错误] 请提供应用名或 exe 路径"

    exe = _find_app(target)
    if not exe:
        return f"[未找到] 无法定位应用: {target}。请直接提供 exe 的完整路径，或确认该软件已安装。"

    try:
        if os.name == "nt":
            os.startfile(exe)  # Windows 原生非阻塞打开，支持 exe/lnk/url/文件
        else:
            subprocess.Popen([exe], shell=False)
        return f"✅ 已启动: {exe}"
    except Exception as e:
        # 兜底：用 subprocess 启动
        try:
            subprocess.Popen([exe], shell=False)
            return f"✅ 已启动（备用方式）: {exe}"
        except Exception as e2:
            return f"[启动失败] 主方式: {type(e).__name__}: {e}；备用: {type(e2).__name__}: {e2}"


def _find_app(target: str):
    """按 路径 → 已知映射 → PATH → 常见安装根 的顺序定位 exe。"""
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


# ---------- 截图工具（把界面/二维码回传给用户） ----------
SCREENSHOTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screenshots")
try:
    os.makedirs(SCREENSHOTS_DIR, exist_ok=True)
except OSError:
    pass


@tool(
    "screenshot",
    "截取屏幕画面回传给用户。优先截指定窗口（window_title）或当前前台窗口（auto_window=True，自动聚焦刚启动的应用），否则截全屏。delay_seconds 等待几秒让窗口先弹出。",
    {
        "type": "object",
        "properties": {
            "delay_seconds": {"type": "integer", "description": "截图前等待秒数，默认 3，上限 15"},
            "window_title": {"type": "string", "description": "可选，截取标题含该字的窗口（如 钉钉），优先级最高"},
            "auto_window": {"type": "boolean", "description": "未指定 window_title 时，是否自动截当前前台窗口（默认 true，能聚焦到刚打开的应用）"},
        },
        "required": [],
    },
)
def screenshot(delay_seconds: int = 3, window_title: str = "", auto_window: bool = True):
    try:
        from PIL import ImageGrab
    except ImportError:
        return "[错误] 后端未安装 Pillow，请先 pip install Pillow"
    import time
    if delay_seconds:
        time.sleep(max(0, min(int(delay_seconds), 15)))

    bbox = None
    scope_label = None

    # 优先级：指定窗口标题 > 自动前台窗口 > 全屏
    if window_title:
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

# platform_utils.py - 跨平台（Windows / macOS / Linux）桌面端能力抽象层。
#
# 目的：把 launcher.py 里原本写死的 Windows ctypes / win32 逻辑抽出来，
# 让 Windows 行为零变化、macOS / Linux 有对应实现，便于把桌面端打包成
# .app（macOS）/ 可执行文件（Linux）。
#
# 设计约定：
#   - 只在真正用到的分支里 import 平台专有模块（ctypes / fcntl / win32api），
#     避免在非目标平台上 import 失败导致整个模块加载崩溃。
#   - 所有函数保证在当前平台上都能安全调用（其它平台的实现只是空操作或降级）。
import os
import sys

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

APP_NAME = "Mini Agent Workbench"
APP_ID = "MiniAgentWorkbench"  # 目录名 / 锁文件名 / 单实例标识


def get_app_support_dir():
    """返回跨平台的『应用数据目录』（用户级、可写、稳定）。

    Windows : %LOCALAPPDATA%\\MiniAgentWorkbench
    macOS   : ~/Library/Application Support/MiniAgentWorkbench
    Linux   : $XDG_CONFIG_HOME/MiniAgentWorkbench 或 ~/.config/MiniAgentWorkbench
    """
    if IS_MAC:
        base = os.path.expanduser("~/Library/Application Support")
    elif IS_WIN:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    path = os.path.join(base, APP_ID)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    return path


class SingleInstance:
    """跨平台单实例锁。

    Windows：沿用原 named mutex（Global\\MiniAgentWorkbench_SingleInstance_v1），
             第二次启动 → 把已有主窗口带到前台并退出。
    macOS   ：用 ~/Library/Application Support/MiniAgentWorkbench/.lock 的
             fcntl 非阻塞锁，第二次启动 → osascript 激活已有 app 并退出。
    Linux   ：同 macOS 走 flock。
    """

    def __init__(self):
        self._handle = None       # Windows mutex handle
        self._lock_fd = None      # POSIX flock fd
        self._lock_path = None

    def acquire(self):
        """返回 True 表示『我是首个实例』可继续启动；False 表示已有实例在跑。"""
        if IS_WIN:
            return self._acquire_win()
        return self._acquire_posix()

    def _acquire_win(self):
        import ctypes
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            handle = kernel32.CreateMutexW(None, False,
                                          "Global\\MiniAgentWorkbench_SingleInstance_v1")
            last_err = kernel32.GetLastError()
            if handle == 0:
                return False
            if last_err == 183:  # ERROR_ALREADY_EXISTS
                self._handle = handle
                return False
            self._handle = handle
            return True
        except Exception:
            return True  # 失败时不阻塞主进程

    def _acquire_posix(self):
        import fcntl
        self._lock_path = os.path.join(get_app_support_dir(), ".lock")
        try:
            self._lock_fd = open(self._lock_path, "w")
            fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def focus_existing(self):
        """把『已有实例』带到前台（不同平台实现不同）。返回是否成功。"""
        if IS_WIN:
            return _focus_existing_window_win()
        return _focus_existing_window_mac()

    def notify_duplicate(self):
        """重复启动时给用户的提示（弹窗）。"""
        if IS_WIN:
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0,
                    "Mini Agent Workbench 已在运行中。\n"
                    "已自动把已有主窗口调到前台。\n"
                    "无需重复启动。",
                    "Mini Agent Workbench", 0x40,  # MB_ICONINFORMATION
                )
            except Exception:
                pass
        else:
            _mac_dialog(
                "Mini Agent Workbench 已在运行中。\n"
                "已自动把已有主窗口调到前台。\n"
                "无需重复启动。"
            )

    def release(self):
        if self._handle and IS_WIN:
            try:
                import ctypes
                ctypes.windll.kernel32.CloseHandle(self._handle)
            except Exception:
                pass
        if self._lock_fd:
            try:
                import fcntl
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
                self._lock_fd.close()
            except Exception:
                pass


# ---------- Windows 专用 ----------
def _focus_existing_window_win():
    """找标题含 'Mini Agent Workbench' 的可见窗口，把它带到前台。"""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        found = [None]

        def _cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return
            length = user32.GetWindowTextLengthW(hwnd)
            if length == 0:
                return
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if "Mini Agent Workbench" in buf.value:
                found[0] = hwnd

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        if found[0]:
            user32.ShowWindow(found[0], 9)  # SW_RESTORE
            user32.SetForegroundWindow(found[0])
            return True
    except Exception:
        pass
    return False


# ---------- macOS / Linux 专用 ----------
def _focus_existing_window_mac():
    """macOS 没有 EnumWindows；用 osascript 把同名 app 主窗口置前。"""
    try:
        os.system(
            'osascript -e \'tell application "System Events" to set frontmost of '
            'every process whose name contains "Mini Agent Workbench" to true\''
        )
        return True
    except Exception:
        return False


def _mac_dialog(message, title="Mini Agent Workbench"):
    try:
        os.system(
            'osascript -e \'display dialog "{}" with title "{}" buttons {{"OK"}} '
            'default button 1\''.format(message.replace('"', '\\"'), title)
        )
    except Exception:
        pass


def show_error_dialog(detail):
    """主窗口无法创建时的错误提示（跨平台）。"""
    msg = (
        "无法启动主窗口。\n"
        "请确认系统已安装 Microsoft Edge WebView2 运行时（Windows），"
        "或相应 WebKit 依赖（macOS）。\n\n"
        "错误详情：" + detail
    )
    if IS_WIN:
        try:
            import win32api
            win32api.MessageBox(0, msg, "Mini Agent Workbench", 0x10)
        except Exception:
            pass
    else:
        _mac_dialog(msg)

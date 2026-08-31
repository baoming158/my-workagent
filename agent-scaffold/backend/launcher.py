# launcher.py - 系统托盘 + 主窗口启动器（用户登录会话内运行，便于截图 / 拉起桌面应用）
#
# 设计约束：
#  - 后端 tools.py 用 win32gui 截图、os.startfile 拉起钉钉，必须在「用户会话」内运行，
#    不能做成 Windows 系统服务（Session 0 隔离会截不到桌面）。故采用用户态桌面程序。
#  - 主交互形态：弹出一个原生窗口（pywebview 内嵌 Edge WebView2），直接展示自带的
#    Web 控制台页面（http://127.0.0.1:PORT），即「主窗口」。
#  - 系统托盘作为辅助：窗口关闭后最小化到托盘，可从托盘「显示主窗口 / 打开 Web 控制台 / 退出」。
#  - 主交互形态就是桌面窗口（pywebview/WebView2 内嵌渲染），绝不降级为浏览器显示；
#    仅托盘菜单提供「在浏览器中打开」作为可选的手动操作。若 WebView2 运行时缺失，
#    弹窗提示并要求安装，后端仍保持运行。
#  - PyInstaller one-folder 打包后，BASE_DIR 即安装目录（稳定）；.env 优先写安装目录
#    （便携），不可写时（如安装到 Program Files）自动落 %LOCALAPPDATA%，保证配置可持久。
#  - **单实例锁 + 已有窗口前置**：避免用户重复点桌面快捷方式或外部 agent 通过 LAN 反复
#    触发导致「一直弹开桌面端」——第二次启动时只会把已有主窗口带到前台，然后自己退出。
import ctypes
import os
import socket
import sys
import threading
import time
import webbrowser
import logging
import urllib.request

def _app_root():
    """稳定安装目录（持久、可写）。

    打包后 __file__ 与 sys._MEIPASS 都会解析到 PyInstaller 的临时解压目录
    （形如 Temp\\_MEIxxxx，进程退出即删除），若据此写 .env 会导致每次重启丢失
    用户配置。故 frozen 态一律用 sys.executable 的真实安装路径。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


# 基础目录：安装目录（one-folder 下即此目录，持久可写）
BASE_DIR = _app_root()
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# 跨平台能力抽象（单实例锁 / 应用数据目录 / 弹窗 / focus 窗口），Windows 行为与原实现一致
import platform_utils as pu
from platform_utils import IS_MAC

# 日志落盘到用户数据目录（跨平台）：Windows=%LOCALAPPDATA%/MiniAgentWorkbench，
# macOS=~/Library/Application Support/MiniAgentWorkbench，避免 --noconsole 下 uvicorn 日志丢失
_USER_DIR = pu.get_app_support_dir()
logging.basicConfig(
    filename=os.path.join(_USER_DIR, "server.log"),
    filemode="a",
    encoding="utf-8",  # Windows 默认 cp936 会把日志里的中文变成乱码
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("launcher")


def _pick_port(preferred, max_try=20):
    """若 preferred 端口被占用（如本机已有别的 Python 服务），自动回退到空闲端口。

    关键：8000 是大量本地服务的默认值（Ollama、Django、Airflow…），用户机器装上
    后端口经常冲突，必须兜底；否则会一直 ERR_CONNECTION_REFUSED。"""
    for offset in range(max_try):
        p = preferred + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("0.0.0.0", p))
                note = (
                    f"{p} (preferred {preferred} 已被占用，自动切换)"
                    if offset
                    else f"{p}"
                )
                return p, note
            except OSError:
                continue
    return preferred, "无可用端口，将尝试原值（uvicorn 大概率失败）"


PORT, port_note = _pick_port(int(os.getenv("MINIAGENT_PORT", "8000")))
URL = f"http://127.0.0.1:{PORT}"

# 首次运行无 .env 时自动生成的最简配置：默认走「真实调用大模型」(USE_MOCK=0)。
# OPENAI_BASE_URL/MODEL 默认按用户指定「SiliconFlow + DeepSeek-V3」预填，
# 减少首次启动后还要再到 ⚙ 设置里手动输入的工作量。
_MOCK_ENV = (
    "# 由启动器自动生成。\n"
    "# 默认 USE_MOCK=0：真实调用大模型（推荐）。\n"
    "# 首次使用请到右上角 ⚙ 设置里粘贴 OPENAI_API_KEY，然后退出再打开一次本程序即可。\n"
    "OPENAI_API_KEY=\n"
    "OPENAI_BASE_URL=https://api.siliconflow.cn/v1\n"
    "MODEL=deepseek-ai/DeepSeek-V3\n"
    "USE_MOCK=0\n"
    "MAX_STEPS=8\n"
    "TOOL_TIMEOUT=10\n"
)


def _resolve_env_path():
    """统一把 .env 写到 %LOCALAPPDATA%\\MiniAgentWorkbench\\.env（用户数据目录，权限稳定）。

    历史原因：以版本 v1.0.x 早期会把 .env 写到 INSTDIR（\"便携\"），但装到 Program Files / D:\\Program Files
    等系统路径下时：
      - 部分 Windows 版本会因为 ACL 把 INSTDIR/.env 设成只读
      - 即便能写，UAC 虚拟化（File System Redirection）会让原路径\"看似写成功\"但其实写到 VirtualStore，
        下次 launcher 重启就读不到用户刚保存的 Key —— 引发 401 但调试时一切正常
      - 卸载/重装时 INSTDIR/.env 会丢（NSIS RMDir /r _internal），用户配置静默失踪

    新策略：**永远写到用户数据目录**（同 macOS ~/Library/Application Support 思路）。
    兼容升级：检测到旧版本 INSTDIR/.env 存在则迁移一份过去，且强制把 USE_MOCK 改成 0（早期
    默认 USE_MOCK=1 与"用户要求真调用"的设计冲突）。
    """
    os.makedirs(_USER_DIR, exist_ok=True)
    user_env = os.path.join(_USER_DIR, ".env")
    legacy = os.path.join(BASE_DIR, ".env")

    # 1) 用户数据目录已有 .env → 优先用它
    if os.path.isfile(user_env):
        return user_env

    # 2) 兼容升级：旧 INSTDIR/.env 迁移过来，强制 USE_MOCK=0（迁移完不再读 INsTdir）
    if os.path.isfile(legacy) and os.path.abspath(legacy) != os.path.abspath(user_env):
        try:
            with open(legacy, "r", encoding="utf-8") as f:
                legacy_content = f.read()
            # 旧文件里若有 USE_MOCK=1，强制改成 0（避免"上次是 Mock 这次也 Mock"）
            legacy_content = legacy_content.replace("USE_MOCK=1", "USE_MOCK=0")
            with open(user_env, "w", encoding="utf-8") as f:
                f.write(legacy_content)
            log.info("已将旧 INSTDIR/.env 迁移到用户数据目录（USE_MOCK 强制为 0）：%s -> %s", legacy, user_env)
            return user_env
        except OSError as e:
            log.warning("迁移旧 .env 失败（继续使用 INsTdir/.env）：%s", e)
            return legacy

    # 3) 首次启动：留到 _ensure_env 创建
    return user_env


def _ensure_env(env_path):
    """确保 .env 存在：不存在则生成默认配置（USE_MOCK=0，真调用大模型）。

    若 .env 已存在但 USE_MOCK 仍是 1 而 OPENAI_API_KEY 非空（说明用户填过 Key 但忘了切回真调用），
    自动把 USE_MOCK 改成 0，让设置立刻生效，不用再到 ⚙ 里改一行。"""
    if os.path.isfile(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except OSError:
            return

        has_key = False
        new_lines = []
        for ln in lines:
            s = ln.strip()
            if s.startswith("OPENAI_API_KEY="):
                v = s.split("=", 1)[1].strip()
                if v:
                    has_key = True
            # 有 Key 但 USE_MOCK 还是 1 → 自动改 0（前提是整行格式 = "USE_MOCK=1"）
            if has_key and s == "USE_MOCK=1":
                ln = "USE_MOCK=0\n"
            new_lines.append(ln)
        if has_key:
            try:
                with open(env_path, "w", encoding="utf-8") as f:
                    f.writelines(new_lines)
                log.info("已自动将 USE_MOCK 切换为 0（真实调用大模型）")
            except OSError as e:
                log.warning("自动切换 USE_MOCK 失败：%s", e)
        return

    try:
        with open(env_path, "w", encoding="utf-8") as f:
            f.write(_MOCK_ENV)
        log.warning("未找到 .env，已自动生成默认配置（USE_MOCK=0 真实调用）：%s", env_path)
    except Exception as e:  # 极端只读场景：退化为无 .env（config 仍进 USE_MOCK=0 默认）
        log.warning("生成 .env 失败：%s", e)


# 解析并生成 .env，随后显式 load_dotenv(指定路径) —— 必须在 import main
# （main -> config，config 顶层就会读取 OPENAI_API_KEY 等）之前完成，否则配置不生效。
_env_path = _resolve_env_path()
_ensure_env(_env_path)
_has_env = os.path.isfile(_env_path)

os.chdir(BASE_DIR)
from dotenv import load_dotenv
load_dotenv(_env_path, override=True)

# py2app 打包后的 .app 会自动设置 SSL_CERT_FILE 为
#   Contents/Resources/openssl.ca/no-such-file
# 但该文件并不存在，导致 httpx2 调用 ssl.create_default_context(cafile=...) 时报
# FileNotFoundError。若 certifi 可用，强制覆盖为真实证书路径。
try:
    import certifi
    cert_path = certifi.where()
    if cert_path and __import__("os").path.isfile(cert_path):
        os.environ["SSL_CERT_FILE"] = cert_path
        log.info("已覆盖 SSL_CERT_FILE=%s", cert_path)
    else:
        log.warning("certifi.where() 返回无效路径：%s", cert_path)
except Exception as e:
    log.warning("设置 SSL_CERT_FILE 失败：%s", e)

import uvicorn
from main import app  # main -> agent -> tools -> config（含 load_dotenv）


def run_server():
    """启动 uvicorn。重要：必须用 Server(Config(...)) 而不是直接 uvicorn.run()，
    否则：
      - PyInstaller console=False 打包态下，uvicorn 默认 log_config=dictConfig 会失败
        （找不到 stderr），startup 异常被 bootloader 吞噬，launcher 完全看不到原因，
        导致 ERR_CONNECTION_REFUSED 这样的"哑故障"。
      - 默认 run() 抛异常时无 try/except 保护。
    """
    log.info("启动 uvicorn on 0.0.0.0:%d（%s）", PORT, port_note)
    # 把后端实际端口告诉子进程 → main.py 的 /api/server-info 会原样回给前端，
    # 这样界面上看到的「后端服务接口」永远是当前真实监听的 URL（包括端口自动避让后的）。
    os.environ["MINIAGENT_PORT"] = str(PORT)
    os.environ.setdefault("MINIAGENT_HOST", "127.0.0.1")
    # 把 uvicorn / uvicorn.error / uvicorn.access 都桥接到我们的 launcher.log
    _bridge_uvicorn_logging()

    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=PORT,
        log_config=None,        # 不使用默认 dictConfig（它在 console=False 下会失败）
        access_log=True,
        loop="asyncio",
        lifespan="on",
    )
    server = uvicorn.Server(config)
    try:
        server.run()
    except Exception as e:
        log.exception("uvicorn 启动失败：%s", e)
        # 抛出异常到主线程 → main() 检测到后弹错误对话框
        _SERVER_FATAL[0] = f"uvicorn 启动失败：{e}"
        raise


def _bridge_uvicorn_logging():
    """让 uvicorn / uvicorn.error / uvicorn.access 走 launcher.log 文件，
    否则 console=False 打包态下默认 dictConfig 配置的 StreamHandler 找不到 stderr，
    startup 报错会被静默丢弃。"""
    root = logging.getLogger()
    file_handler = next(
        (h for h in root.handlers if isinstance(h, logging.FileHandler)), None
    )
    if file_handler is None:
        return
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = [file_handler]
        lg.propagate = False
        lg.setLevel(logging.INFO)


# 后端 fatal：run_server 线程异常时回填，main() 轮询发现后弹窗
_SERVER_FATAL = [None]


def _wait_server(timeout=30):
    """等待后端就绪，避免主窗口打开时页面还在加载。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(URL + "/", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


# 主窗口句柄（托盘「显示主窗口」会复用它）
_main_window = None


def _on_closing(window=None):
    """关闭主窗口时尝试最小化到托盘（返回 False 取消关闭）。

    若当前 GUI 后端不支持取消关闭，则窗体正常关闭、webview.start() 返回，
    由 main() 在之后统一退出，行为始终可控、不丢数据。
    """
    if _main_window is not None:
        try:
            _main_window.hide()
        except Exception:
            pass
    return False  # 取消关闭


def start_gui():
    """启动主窗口（pywebview + 系统 Edge WebView2），阻塞当前线程。"""
    global _main_window
    import webview

    _main_window = webview.create_window(
        "Mini Agent Workbench",
        URL,
        width=1180,
        height=800,
        min_size=(900, 600),
        text_select=True,
    )
    # 订阅 closing 事件，关闭时最小化到托盘而非直接退出（返回 False 取消关闭）
    try:
        _main_window.events.closing += _on_closing
    except Exception:
        pass
    # private_mode=False 让页面可正常访问本地存储；gui 默认会用 Edge（WebView2）
    webview.start(private_mode=False)


def _build_tray():
    # macOS 上 pystray 与 pywebview 共用 NSApplication runloop 易冲突，
    # 暂用 Dock 菜单 + 主窗口代替系统托盘（避免 app 卡死/无响应）。
    # 如需托盘可后续改为独立 NSStatusItem 方案。Windows/Linux 不受影响。
    if IS_MAC:
        log.info("macOS 下跳过系统托盘（pystray 与 pywebview 共用 runloop 冲突），依赖 Dock + 主窗口")
        return None
    from pystray import Icon, Menu, MenuItem
    from PIL import Image, ImageDraw

    def _icon_img():
        img = Image.new("RGBA", (64, 64), (33, 150, 243, 255))
        d = ImageDraw.Draw(img)
        d.rectangle([18, 18, 46, 46], fill=(255, 255, 255, 255))
        d.line([32, 22, 32, 42], fill=(33, 150, 243, 255), width=4)
        d.line([22, 32, 42, 32], fill=(33, 150, 243, 255), width=4)
        return img

    def on_show(icon, item):
        if _main_window is not None:
            try:
                _main_window.show()
                return
            except Exception:
                pass
        # 主窗口不可用（被销毁/无显示）时退而求其次打开浏览器
        webbrowser.open(URL)

    def on_open(icon, item):
        webbrowser.open(URL)

    def on_exit(icon, item):
        try:
            if _main_window is not None:
                _main_window.destroy()
        except Exception:
            pass
        icon.stop()
        os._exit(0)

    title = "Mini Agent Workbench" + ("" if _has_env else "（演示模式：未配置 API Key）")
    return Icon(
        "MiniAgentWorkbench",
        _icon_img(),
        title,
        menu=Menu(
            MenuItem("显示主窗口", on_show),
            MenuItem("在浏览器中打开", on_open),
            MenuItem("退出", on_exit),
        ),
    )


def _show_fatal_error(detail):
    """主窗口无法创建时，尽量弹出提示（告知需安装 WebView2 运行时 / WebKit 依赖），
    绝不退化为浏览器显示。Headless 环境下弹窗会失败，仅记录日志。"""
    msg = (
        "无法启动主窗口。\n"
        "请确认系统已安装 Microsoft Edge WebView2 运行时（Windows）或相应 WebKit 依赖（macOS）：\n"
        "https://developer.microsoft.com/zh-cn/microsoft-edge/webview2/\n\n"
        "错误详情："
    ) + detail
    try:
        pu.show_error_dialog(msg)
    except Exception:
        log.warning("无法弹出错误对话框（可能处于无桌面环境），已记录日志")


# 单实例锁（跨平台）：Windows 走 named mutex，macOS/Linux 走 flock。
# 实现抽离到 platform_utils，Windows 行为与原实现完全一致。
_single_instance = None


def _acquire_single_instance():
    """跨平台单实例锁。返回 (acquired, instance)。

    acquired=True  -> 本次是首个实例，继续启动后端+webview+托盘。
    acquired=False -> 已有实例在跑；调用方应 _focus_existing_window() 后退出。"""
    global _single_instance
    _single_instance = pu.SingleInstance()
    return _single_instance.acquire(), _single_instance


def _focus_existing_window():
    """把已有实例的主窗口带到前台（跨平台）。"""
    if _single_instance is None:
        return False
    return _single_instance.focus_existing()


def _notify_existing_instance():
    """当已有实例在跑、这次启动为重复时的处理：
    1) 把已有主窗口带到前台
    2) 弹一个小提示（仅一次，告知用户）
    3) 当前进程立即退出（不启动第二个 webview/uvicorn/托盘）

    解决「无论搜索什么 一直弹开桌面端」：再点桌面快捷方式只会 focus 已有窗口，
    不会重启后端、不会新建 webview、不会覆盖 _main_window 单例。
    """
    focused = _focus_existing_window()
    log.info("检测到已有实例在运行，已 focus 已有窗口=%s", focused)
    if _single_instance is not None:
        _single_instance.notify_duplicate()
        _single_instance.release()
    os._exit(0)


def main():
    # 0) 单实例锁：防止「一直弹开桌面端」（重复启动 → focus 已有 → 退出）
    acquired, _ = _acquire_single_instance()
    if not acquired:
        _notify_existing_instance()
        return

    # 1) 后台启动后端服务
    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()

    # 显示一个「正在启动」窗口，避免用户看到一闪而过的 ERR_CONNECTION_REFUSED
    # 而以为应用坏掉了（uvicorn 起来到监听一般 <1.5s，但偶尔因为冷启动更慢）。
    if not _wait_server():
        log.error("后端在超时时间内未就绪：%s", _SERVER_FATAL[0] or "未知原因（uvicorn 可能未启动）")
        # 即便后端未就绪，仍尝试弹主窗口（URL 可能连通），但同时给个明确报错框
        msg = (
            "后端服务未能在 30 秒内启动。\n"
            + (f"原因：{_SERVER_FATAL[0]}\n\n" if _SERVER_FATAL[0] else "")
            + f"已自动选择端口：{PORT}\n"
            + f"请稍后刷新主窗口重试；详细日志查看：\n{os.path.join(_USER_DIR, 'server.log')}"
        )
        try:
            _show_fatal_error(msg)
        except Exception:
            pass

    # 2) 启动托盘（后台线程，独立于主窗口事件循环）
    tray = None
    try:
        tray = _build_tray()
        threading.Thread(target=tray.run, daemon=False).start()
    except Exception as e:
        log.warning("系统托盘不可用，将仅依赖主窗口/浏览器：%s", e)

    # 3) 主窗口（桌面程序页面，由 pywebview/WebView2 内嵌渲染，不是浏览器）
    try:
        start_gui()
        # 主窗口被真正销毁（如托盘「退出」）后 webview.start 返回，统一退出
        os._exit(0)
    except Exception as e:
        log.exception("主窗口（WebView2）启动失败：%s", e)
        _show_fatal_error(str(e))

    # 4) 主窗口不可用（如无 WebView2 运行时）：保持后端存活，不打开浏览器。
    #    用户可经托盘「在浏览器中打开」自行查看；此处仅空闲等待。
    log.warning("主窗口未启动，后端仍在运行；可通过托盘菜单打开页面")
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()

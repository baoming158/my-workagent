# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Mini Agent Workbench backend (Windows, one-folder, windowed).
# 入口为 launcher.py（系统托盘启动器），打包后可经 NSIS 制作安装包。
import os

backend_dir = os.path.dirname(os.path.abspath(SPEC))
project_dir = os.path.dirname(backend_dir)  # agent-scaffold（frontend 与 backend 同级）

# pythonnet 的 .NET 运行时（pywebview Edge 后端依赖 clr），需整目录收集，
# 镜像到 _internal/pythonnet/runtime/，使 clr_loader 能找到 Python.Runtime.dll
_pythonnet_runtime = os.path.join(
    backend_dir, ".venv", "Lib", "site-packages", "pythonnet", "runtime"
)

added_files = [
    (os.path.join(project_dir, "frontend"), "frontend"),
    (os.path.join(project_dir, ".env.example"), "."),
    (_pythonnet_runtime, "pythonnet/runtime"),
]

ico = os.path.join(backend_dir, "app.ico")
icon_arg = ico if os.path.isfile(ico) else None

a = Analysis(
    [os.path.join(backend_dir, "launcher.py")],
    pathex=[backend_dir],
    binaries=[],
    datas=added_files,
    hiddenimports=[
        # 显式声明 PyInstaller 静态扫描可能遗漏的模块
        "pystray", "pystray._win32", "pystray._base", "pystray._dummy",
        "PIL", "PIL.ImageGrab", "PIL.ImageDraw",
        "win32gui", "win32con", "win32api", "win32process",
        "pywintypes", "win32event", "pythoncom",
        "openai", "uvicorn", "uvicorn.logging", "uvicorn.loops", "uvicorn.loops.auto",
        "starlette", "pydantic", "dotenv",
        "fastapi", "httpx", "anyio", "sniffio", "truststore",
        # 跨平台能力抽象层（本机模块，静态扫描易漏）
        "platform_utils",
        # pywebview 主窗口 + Edge(WebView2) 后端依赖的 pythonnet/clr
        "webview", "webview.platforms", "webview.platforms.edgechromium",
        "webview.platforms.mshtml", "webview.platforms.winforms",
        "webview.platforms.cef", "webview.js", "webview.util", "webview.http",
        "webview.window", "webview.menu",
        "clr", "pythonnet", "pythonnet.misc",
        "bottle", "cffi", "clr_loader", "proxy_tools",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="MiniAgentWorkbench",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_arg,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="MiniAgentWorkbench",
)

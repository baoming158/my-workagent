# setup_mac.py - macOS 打包入口（py2app 出 .app，再用 create-dmg 出 .dmg）
#
# 用法（必须在 macOS 上执行）：
#   python3 -m venv .venv-mac && . .venv-mac/bin/activate
#   pip install -r requirements-macos.txt
#   python setup_mac.py py2app
#   # 之后用 package_mac.sh 包成 .dmg（含 Applications 快捷方式）
#
# 说明：
#   - 入口为 launcher.py（与 Windows 版同一份代码，平台差异由 platform_utils 屏蔽）。
#   - frontend 目录作为资源拷进 .app/Contents/Resources/frontend，
#     由 main._resolve_frontend_html 的 macOS 分支定位。
#   - macOS 上单实例锁走 platform_utils 的 flock（~/Library/Application Support/MiniAgentWorkbench/.lock）。
from setuptools import setup

APP = ["launcher.py"]
DATA_FILES = []

OPTIONS = {
    "argv_emulation": False,
    # 把整个 frontend 目录作为资源拷进 .app/Contents/Resources/frontend
    "resources": ["../frontend"],
    "packages": [
        "fastapi", "uvicorn", "openai", "dotenv",
        "pywebview", "pystray", "PIL",
    ],
    "includes": ["platform_utils"],
    "plist": {
        "CFBundleName": "Mini Agent Workbench",
        "CFBundleDisplayName": "Mini Agent Workbench",
        "CFBundleIdentifier": "com.miniagent.workbench",
        "CFBundleVersion": "1.1.1",
        "CFBundleShortVersionString": "1.1.1",
        "LSMinimumSystemVersion": "11.0",
        "NSRequiresAquaSystemAppearance": False,
        # 允许 WebView 加载本地 http://127.0.0.1 页面（pywebview 内嵌的本地服务）
        "NSAppTransportSecurity": {
            "NSAllowsArbitraryLoads": True,
        },
    },
    # 可选：提供 icns 图标后取消注释
    # "iconfile": "app.icns",
}

setup(
    app=APP,
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)

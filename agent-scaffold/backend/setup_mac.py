# setup_mac.py - macOS 打包入口（py2app 出 .app，再用 create-dmg 出 .dmg）
#
# 用法（必须在 macOS 上执行）：
#   python3 -m venv .venv-mac && . .venv-mac/bin/activate
#   pip install -r requirements-macos.txt
#   python setup_mac.py py2app
#   # 之后用 package_mac.sh 包成 .dmg（含 Applications 快捷方式）
#
# 重要前提：
#   - py2app 必须用「framework 构建」的 Python（系统自带 Python 不是 framework 构建，
#     py2app 会警告且 WebView 起不来）。推荐用官方 python.org 安装包，或
#     `brew install python@3.11` 后据此建 venv。GitHub Actions 的 setup-python 已是 framework 构建。
#   - 入口为 launcher.py（与 Windows 版同一份代码，平台差异由 platform_utils 屏蔽）。
#   - frontend 目录作为资源拷进 .app/Contents/Resources/frontend，
#     由 main._resolve_frontend_html 的 macOS 分支定位。
#   - macOS 上单实例锁走 platform_utils 的 flock（~/Library/Application Support/MiniAgentWorkbench/.lock）。
from setuptools import setup

APP = ["launcher.py"]
DATA_FILES = []

# py2app 依赖自动探测有时漏掉 FastAPI/uvicorn/openai 的传递依赖，导致运行时
# 「No module named pydantic / starlette / h11 ...」。这里显式声明，避免构建出的
# .app 一启动就崩。pyobjc 相关模块由 pywebview/pystray 依赖引入，这里一并兜底。
OPTIONS = {
    "argv_emulation": False,
    # 把整个 frontend 目录作为资源拷进 .app/Contents/Resources/frontend
    "resources": ["../frontend"],
    "packages": [
        # 后端运行时
        "fastapi", "uvicorn", "starlette", "h11", "anyio", "sniffio", "click",
        "typing_extensions", "dotenv",
        "openai", "httpx2", "httpcore2", "idna", "truststore", "jiter",
        # 注：openai>=3 依赖已迁移为 httpx2/httpcore2（httpx 的马甲包），
        # 旧版依赖 charset_normalizer/urllib3 已不存在于依赖树，勿再声明。
        # certifi 虽非 openai 依赖，但 py2app 打包后 macOS 系统证书可能访问失败，
        # 显式打包并在 launcher.py 中设 SSL_CERT_FILE 兜底。
        "certifi",
        # 数据校验（main.py 用了 pydantic.BaseModel）
        "pydantic", "pydantic_core", "annotated_types",
        # 桌面窗口 / 截图 / 托盘（pywebview 的导入名是 webview，不是 pip 包名）
        "webview", "PIL", "pystray",
        # 本项目模块
        "platform_utils",
    ],
    "includes": [
        # pyobjc 框架模块（pywebview 在 macOS 走 Cocoa/WebKit，pystray 走 Cocoa）
        "Cocoa", "WebKit", "SystemConfiguration", "Quartz",
        # py2app 偶尔漏掉的单模块
        "pkg_resources",
    ],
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

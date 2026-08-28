import os
from dotenv import load_dotenv

load_dotenv()

# 默认值与 launcher._MOCK_ENV 保持一致：阿里云百炼 DashScope + qwen-plus，
# 减少用户在 ⚙ 设置里手动逐项填写的负担。
DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_MODEL = "qwen-plus"

LLM_API_KEY = os.getenv("OPENAI_API_KEY", "")
LLM_BASE_URL = os.getenv("OPENAI_BASE_URL", DEFAULT_BASE_URL)
LLM_MODEL = os.getenv("MODEL", DEFAULT_MODEL)

# 是否走 Mock 引擎：仅根据 USE_MOCK 环境变量判断（默认 0 = 真实调用大模型）。
# 没 Key 时不再自动兜底走 Mock —— 没 Key 就直接报错让用户去 ⚙ 设置里粘贴，
# （这是用户明确要求「我是要真调用模型」的设计）
USE_MOCK = os.getenv("USE_MOCK", "0") == "1"

MAX_STEPS = int(os.getenv("MAX_STEPS", "8"))
TOOL_TIMEOUT = int(os.getenv("TOOL_TIMEOUT", "10"))

# 版本号：每次发布时改这里；同时写到 main.py / 打包常量，让前端 / 安装包同步。
__version__ = "1.1.1"


def _resolve_screenshots_dir():
    """截图等运行时写文件统一放到用户可写目录，避免打包安装到 Program Files 后无写权限。"""
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(local, "MiniAgentWorkbench", "screenshots")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    return path


SCREENSHOTS_DIR = _resolve_screenshots_dir()

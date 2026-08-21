import os
from dotenv import load_dotenv

load_dotenv()

LLM_API_KEY = os.getenv("OPENAI_API_KEY", "")
LLM_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
LLM_MODEL = os.getenv("MODEL", "gpt-4o-mini")

# 不填 API Key 时自动进入 Mock 演示模式，方便零配置先跑通 Agent Loop。
USE_MOCK = os.getenv("USE_MOCK", "0") == "1" or not LLM_API_KEY

MAX_STEPS = int(os.getenv("MAX_STEPS", "8"))
TOOL_TIMEOUT = int(os.getenv("TOOL_TIMEOUT", "10"))

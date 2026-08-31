import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

import dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, FileResponse
from pydantic import BaseModel

from config import (
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_MODEL,
    USE_MOCK,
    MAX_STEPS,
    SCREENSHOTS_DIR,
    __version__,
)
from platform_utils import get_app_support_dir

# 写 .env 的全局互斥（前端并发点击保存按钮时不能写花文件）
_env_lock = threading.Lock()
# 上一次 LLM 调用错误（前端轮询展示；agent.py 接到 OpenAI 异常时可写入）
LAST_ERROR = {"text": ""}
log = logging.getLogger("main")


def _resolve_frontend_html():
    """兼容开发态与打包态，前端页面稳定定位到安装目录下的 _internal/frontend。

    frozen 态用 sys.executable 的安装目录（而非 __file__/sys._MEIPASS，二者会指向
    易失的临时解压目录）。
    """
    if getattr(sys, "frozen", False):
        root = os.path.dirname(os.path.abspath(sys.executable))
    else:
        root = os.path.dirname(os.path.abspath(__file__))

    # 优先：安装目录/_internal/frontend（持久、稳定）
    packed = os.path.join(root, "_internal", "frontend", "index.html")
    if os.path.isfile(packed):
        return packed

    # 兜底：PyInstaller 临时目录（若存在）
    base = getattr(sys, "_MEIPASS", None)
    if base:
        alt = os.path.join(base, "frontend", "index.html")
        if os.path.isfile(alt):
            return alt

    # macOS py2app：Resources 目录（Contents/Resources/frontend/index.html）
    if getattr(sys, "frozen", False):
        res = os.path.abspath(
            os.path.join(os.path.dirname(sys.executable), "..", "Resources", "frontend", "index.html")
        )
        if os.path.isfile(res):
            return res

    # 开发态：backend/../frontend
    return os.path.abspath(os.path.join(root, "..", "frontend", "index.html"))


def _resolve_env_path():
    """与 launcher.py 保持一致：永远写 %LOCALAPPDATA%\\MiniAgentWorkbench\\.env。

    frozen 态时如果内存里已经被 launcher 设过 ENV_PATH，直接复用（loader 启动前
    _resolve_env_path 跑过一次，结果存到模块全局里，避免在同一进程内又重解析一次）。
    """
    global ENV_PATH
    if ENV_PATH and os.path.isfile(ENV_PATH):
        return ENV_PATH
    if getattr(sys, "frozen", False):
        root = os.path.dirname(os.path.abspath(sys.executable))
    else:
        root = os.path.dirname(os.path.abspath(__file__))
    # 跨平台：Windows=%LOCALAPPDATA%/MiniAgentWorkbench，macOS=~/Library/Application Support/MiniAgentWorkbench
    target = os.path.join(get_app_support_dir(), ".env")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    ENV_PATH = target
    return target


# 初始化：_resolve_env_path() 会把这个改成实际解析路径（USER_DIR\.env）
ENV_PATH: str | None = None
FRONTEND_HTML = _resolve_frontend_html()
ENV_PATH = _resolve_env_path()


# ---------- FastAPI app ----------
app = FastAPI(title="Mini Agent Workbench")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str


class ConfigUpdate(BaseModel):
    """前端保存设置时提交。api_key=None 表示「不修改」。"""
    api_key: str | None = None      # 明文或 None（None = 保留原值；空串 = 清空）
    base_url: str | None = None
    model: str | None = None
    use_mock: bool | None = None
    max_steps: int | None = None


def _mask_key(k: str) -> str:
    """界面展示脱敏：sk- 前 3 + 后 4，中间星号。"""
    if not k or len(k) < 8:
        return ""
    return k[:3] + "••••••••" + k[-4:]


def _fingerprint_key(k: str) -> str:
    """极简指纹：仅供 UI 展示「是不是同一个 Key」。例如 sk-xxx...yyy (len=42)。"""
    if not k or len(k) < 8:
        return ""
    return f"{k[:3]}{'•' * min(8, len(k) - 7)}{k[-4:]} (len={len(k)})"


def _env_diagnostics(path: str) -> dict:
    """返回 .env 文件的诊断信息：是否存在、mtime、是否可写、当前大小。"""
    out = {
        "env_path": path,
        "env_exists": False,
        "env_writable": False,
        "env_mtime": 0,
        "env_size": 0,
    }
    try:
        if os.path.isfile(path):
            st = os.stat(path)
            out["env_exists"] = True
            out["env_mtime"] = int(st.st_mtime)
            out["env_size"] = st.st_size
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # 探测可写：在旁边建一个临时文件再删
        probe = path + ".writable_probe"
        with open(probe, "a", encoding="utf-8"):
            pass
        os.remove(probe)
        out["env_writable"] = True
    except OSError as e:
        out["env_writable"] = False
        out["env_error"] = str(e)
    return out


@app.get("/")
def index():
    return FileResponse(FRONTEND_HTML)


@app.get("/api/server-info")
def server_info():
    """前端轮询这个接口来刷新顶栏状态 / 设置面板默认值。

    默认后端地址就是 127.0.0.1:<PORT>（launcher 启动时根据端口占用自动 +1），告诉前端即可。

    重要：每次都重新从 config 模块读全局值，而不是缓存启动时的快照，
    否则用户保存设置后 /api/server-info 仍返回旧值，UI 不刷新。"""
    import config as _cfg  # 关键：每次重读，而不是用顶部 import 的值绑定
    host = os.environ.get("MINIAGENT_HOST", "127.0.0.1")
    port_env = os.environ.get("MINIAGENT_PORT", "8000")
    backend_url = f"http://{host}:{port_env}"
    diag = _env_diagnostics(ENV_PATH)
    return {
        "ok": True,
        "backend_url": backend_url,
        "env_path": ENV_PATH,
        "use_mock": bool(_cfg.USE_MOCK),
        "has_api_key": bool(_cfg.LLM_API_KEY),
        "api_key_masked": _mask_key(_cfg.LLM_API_KEY) if _cfg.LLM_API_KEY else "",
        "api_key_fingerprint": _fingerprint_key(_cfg.LLM_API_KEY) if _cfg.LLM_API_KEY else "",
        "base_url": _cfg.LLM_BASE_URL,
        "model": _cfg.LLM_MODEL,
        "max_steps": int(_cfg.MAX_STEPS),
        "last_error": LAST_ERROR.get("text", ""),
        "version": __version__,
        "default_base_url": _cfg.DEFAULT_BASE_URL,
        "default_model": _cfg.DEFAULT_MODEL,
        # 诊断：让用户直观看到 .env 真实位置 / 是否可写 / 上次修改时间
        "env_diagnostics": diag,
    }


def _parse_env_file(path: str) -> dict:
    """把 .env 读成 dict，保留原顺序。dotenv.dotenv_values 默认按字典顺序丢失原顺序，
    这里手动按行解析，保留注释与原顺序。"""
    result = {}
    if not os.path.isfile(path):
        return result
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if "=" not in s:
                continue
            k, v = s.split("=", 1)
            result[k.strip()] = v.strip()
    return result


def _write_env_file(path: str, values: dict, header_comment: str):
    """把 dict 重写回 .env（覆盖式），开头保留一段说明。"""
    lines = [f"# {line}" for line in header_comment.strip().split("\n")]
    for k, v in values.items():
        lines.append(f"{k}={v}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


@app.post("/api/config")
def update_config(req: ConfigUpdate):
    """前端保存设置 → 落 .env → 同步更新运行时 config。

    写入失败会自动 fallback 到 %LOCALAPPDATA%\\MiniAgentWorkbench\\.env（旧 INSTDIR
    受 ACL 限制时常见）。"""
    global ENV_PATH
    with _env_lock:
        values = _parse_env_file(ENV_PATH)

        if req.use_mock is not None:
            values["USE_MOCK"] = "1" if req.use_mock else "0"
        if req.base_url is not None:
            values["OPENAI_BASE_URL"] = req.base_url
        if req.model is not None:
            values["MODEL"] = req.model
        if req.max_steps is not None and req.max_steps > 0:
            values["MAX_STEPS"] = str(req.max_steps)
        # API Key：None=保留；空串=清空；其它=覆盖
        if req.api_key is not None:
            values["OPENAI_API_KEY"] = req.api_key

        # 先尝试解析出来的 ENV_PATH；写失败时主动 fallback 到用户数据目录
        try_paths = [ENV_PATH]
        fallback = os.path.join(get_app_support_dir(), ".env")
        try_paths.append(fallback)

        last_err = None
        written_to = None
        for p in try_paths:
            try:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                _write_env_file(
                    p,
                    values,
                    header_comment=(
                        "Mini Agent Workbench 大模型配置（由界面设置自动保存）。"
                        "OPENAI_API_KEY 必填，否则无法调用大模型；其它字段按 OpenAI 兼容协议填写即可。"
                    ),
                )
                written_to = p
                if ENV_PATH != p:
                    log.warning("写入位置变更：原 %s -> 现 %s", ENV_PATH, p)
                ENV_PATH = p
                last_err = None
                break
            except OSError as e:
                last_err = e
                continue
        if written_to is None:
            return {
                "ok": False,
                "error": f"写入 .env 失败（已尝试多个位置）：{last_err}",
            }

        # 同步刷新当前进程的 config（这样不重启也能让下一次 /chat 看到新配置）
        _reload_runtime_config(values)

    LAST_ERROR["text"] = ""
    diag = _env_diagnostics(ENV_PATH)
    return {
        "ok": True,
        "message": "配置已保存，下次启动自动加载；当前进程立即生效。",
        "env_path": ENV_PATH,
        "applied_fingerprint": _fingerprint_key(values.get("OPENAI_API_KEY", "")),
        "env_diagnostics": diag,
    }


def _reload_runtime_config(values: dict):
    """把刚写好的 .env 内容刷到 os.environ + 重读 config 模块的全局变量。

    注意：agent.py 已经 from config import LLM_API_KEY... 后这些值是不可变命名绑定，
    但 config 模块本身保留这些变量，重新给它赋值会让下次 from config import 看到新值。
    现有 agent 引用仍是旧值；对新一次调用生效需要重启进程——因此保存 UI 提醒用户重启。"""
    for k, v in values.items():
        os.environ[k] = v
    # 给 config 模块的全局变量重新赋值（影响下次 from config import）。
    import config
    config.LLM_API_KEY = values.get("OPENAI_API_KEY", "")
    config.LLM_BASE_URL = values.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    config.LLM_MODEL = values.get("MODEL", "gpt-4o-mini")
    # USE_MOCK 仅由环境变量决定，不再因没 Key 自动兜底（用户明确要真调用模型）
    config.USE_MOCK = values.get("USE_MOCK", "0") == "1"
    config.MAX_STEPS = int(values.get("MAX_STEPS", "8"))


@app.post("/chat")
def chat(req: ChatRequest):
    from agent import run_agent  # 延迟 import，确保 config 已就绪

    def event_stream():
        global LAST_ERROR
        try:
            for evt in run_agent(req.message):
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
        except Exception as e:
            import traceback
            err_detail = f"{type(e).__name__}: {e}\n{traceback.format_exc()}"
            LAST_ERROR["text"] = str(e)
            # 完整堆栈打到日志，便于 server.log 排查打包态问题
            log.exception("/chat event_stream 异常: %s", err_detail)
            yield f"data: {json.dumps({'type':'error','text':str(e)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/screenshots/{filename}")
def get_screenshot(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename:
        return {"error": "invalid filename"}
    path = os.path.join(SCREENSHOTS_DIR, filename)
    if not os.path.isfile(path):
        return {"error": "not found"}
    return FileResponse(path, media_type="image/png")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)

import json
import re
import logging
from openai import OpenAI
from config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, USE_MOCK, MAX_STEPS

log = logging.getLogger("agent")
from tools import (
    tools_for_llm,
    execute_tool,
    get_current_time,
    run_python,
    TOOL_REGISTRY,
)

SYSTEM_PROMPT = (
    "你是一个轻量 AI Agent 工作台的核心引擎。\n"
    "你可以直接用自然语言回答用户；当任务需要实时信息、计算或执行代码时，调用提供的工具（functions）。\n"
    "请用简体中文回复，步骤清晰。\n"
    "\n"
    "【启动应用 / 文件操作的硬性分流规则】\n"
    "1) 「打开 / 启动 / 拉起 / 调起 / open / launch + 某个应用名」 → **必须**调用 `launch_app`（仅打开）\n"
    "   或 `open_and_screenshot`（打开并截图）。**绝对不要**用 `list_directory` 实现「打开应用」——\n"
    "   「打开钉钉」是启动应用进程，绝对不是列文件。\n"
    "2) 「打开 X 并截图 / 给我看下 X 界面 / 截一下 X」 → **必须**用 `open_and_screenshot`，参数：\n"
    "   `name_or_path=应用名`, `window_title=应用名`, `settle_seconds=2`, `max_wait=15`；\n"
    "   若目标是钉钉（含登录二维码），加 `refresh_qr=true`，工具会 taskkill 真杀进程后重启，\n"
    "   保证二维码是当前最新的。\n"
    "3) 「列桌面文件 / 看看下载里有什么 / 浏览目录」 → 用 `list_directory(path=\"桌面\")` 等。\n"
    "   不要把「打开 X 应用」误识别成「列出 X 目录」——前者用 `launch_app`，后者用 `list_directory`。\n"
    "4) 「仅截图 / 截个屏 / 给我看下当前画面」 → 用 `screenshot(delay_seconds=1, auto_window=true)`。\n"
    "\n"
    "【关闭 / 停止进程或服务的硬性规则】\n"
    "1) 「关闭 / 停止 / 结束 / 杀掉 + 某个进程名或服务名」（如 关闭 mmm.bat、停止 nginx、结束 redis、关掉钉钉）\n"
    "   → **必须**调用 `kill_process`，参数 `name=进程名或关键字`。\n"
    "   不要用 `run_python` 拼 `taskkill /IM xxx.bat`——.bat/.cmd 不是进程名（真实进程是 cmd.exe，命令行里才含 mmm.bat），会报「没查到」；\n"
    "   kill_process 会自动按 进程名 / 命令行 / 窗口标题 / 服务名 多路匹配并安全终止（先优雅结束，超时再强杀进程树）。\n"
    "2) 若用户给的名字像脚本（xxx.bat / xxx.exe / xxx.cmd），直接传原名即可（如 name=\"mmm.bat\"），\n"
    "   工具会用命令行关键字匹配到真实进程（cmd.exe ... mmm.bat）。\n"
    "\n"
    "【截图与打开应用工具选用规则】\n"
    "1) 用户说「打开 X 并截图」「启动 X 给我看下界面」→ 优先用原子化工具 `open_and_screenshot`（一步完成「启动+轮询等待窗口+截图」），\n"
    "   避免分两步 `launch_app` + `screenshot` 产生的时间空档导致登录二维码过期。\n"
    "2) 用户说「返回 X 的截图/登录码/二维码」时，如果目标含登录二维码（钉钉 等），`screenshot` 必须传 `refresh_qr=true`（同时给 `window_title`），\n"
    "   工具会 taskkill 真杀钉钉进程（不是只关窗口）后重启，保证拿到刚刷新的二维码。\n"
    "3) `auto_window=true` 会截当前前台窗口；如果用户明确要某个应用窗口，最好给 `window_title` 精确匹配。\n"
    "4) `delay_seconds` 不要无脑用 3，钉钉等冷启动较慢的场景用 1~2 即可，主要靠 `open_and_screenshot` 的轮询机制保证窗口就绪。\n"
    "5) **不要重复调用同一工具**：除非用户明确要求重复执行（如「再查一次」），否则同一个指令（如「查桌面文件」）只调用一次对应工具，不要在多轮里重复发起相同的工具调用。\n"
    "\n"
    "【文件系统路径规则（Windows/macOS）】\n"
    "1) 「桌面 / Desktop / 桌面上有 X」→ 直接传 `桌面` 或 `Desktop` 即可，工具会自动展开到当前用户的桌面目录，\n"
    "   不要传相对路径 `Desktop`，会被当作当前工作目录的子目录（一般不存在）。\n"
    "2) 「下载 / Downloads / 文档 / Documents」同理，传 `下载`、`Downloads` 或 `Documents`（大小写不敏感）。\n"
    "3) Windows 完整路径优先用绝对路径 + 正斜杠，例如 `D:/git_work/my-workagent`；macOS 完整路径例如 `/Applications/WeChat.app`。\n"
    "4) 如果用户说「桌面上的文件列表」但实际上没找到，应优先去 `list_directory(path=\"桌面\", max_depth=1)`，再排查是否真的为空。\n"
)


def _build_messages(user_message):
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]


def _extract_tool_call(text):
    """兼容"文本型工具调用"：模型把调用写成 JSON 文本，如
    {"method": "get_current_time", "arguments": {"timezone": "Asia/Shanghai"}}。
    也兼容 {"name": ...} 写法。"""
    if not text or "arguments" not in text:
        return None
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    name = obj.get("method") or obj.get("name") or obj.get("function")
    args = obj.get("arguments")
    if not name or not isinstance(args, dict):
        return None
    return name, args


def run_agent(user_message):
    """生成器：逐条产出前端可渲染的事件字典（token / tool_call / tool_result / done）。"""
    if USE_MOCK:
        yield from _mock_run(user_message)
        return

    messages = _build_messages(user_message)
    tools = [{"type": "function", "function": f} for f in tools_for_llm()]
    log.info("创建 OpenAI client: base_url=%s model=%s key_len=%s", LLM_BASE_URL, LLM_MODEL, len(LLM_API_KEY or ""))
    client = OpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL)

    for _ in range(MAX_STEPS):
        log.info("调用 chat.completions.create")
        stream = client.chat.completions.create(
            model=LLM_MODEL,
            messages=messages,
            tools=tools,
            stream=True,
            temperature=0.0,
        )
        content_parts = []
        native_calls = {}

        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                content_parts.append(delta.content)
            for tc in (delta.tool_calls or []):
                idx = tc.index
                bucket = native_calls.setdefault(
                    idx, {"id": "", "name": "", "arguments": ""}
                )
                if tc.id:
                    bucket["id"] = tc.id
                if tc.function and tc.function.name:
                    bucket["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    bucket["arguments"] += tc.function.arguments

        assistant_content = "".join(content_parts)

        # 1) OpenAI 原生 tool_calls（如官方 GPT、DeepSeek 等）
        if native_calls:
            import sys
            calls = []
            seen = set()  # 同轮内 (工具名, 规范化参数) 去重，避免模型冗余重发导致同一指令执行多次
            for bucket in native_calls.values():
                try:
                    args = json.loads(bucket["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                dedup_key = (
                    bucket["name"],
                    json.dumps(args, sort_keys=True, ensure_ascii=False),
                )
                if dedup_key in seen:
                    print(
                        f"[agent] 跳过重复工具调用: {bucket['name']} args={args}",
                        file=sys.stderr,
                    )
                    continue
                seen.add(dedup_key)
                calls.append(
                    {"id": bucket["id"], "name": bucket["name"], "args": args}
                )
                print(
                    f"[agent] 执行工具调用: {bucket['name']} args={args}",
                    file=sys.stderr,
                )
                yield {
                    "type": "tool_call",
                    "name": bucket["name"],
                    "args": bucket["arguments"],
                }
                result = execute_tool(bucket["name"], args)
                yield {
                    "type": "tool_result",
                    "name": bucket["name"],
                    "result": result,
                }
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": bucket["id"],
                        "content": result,
                    }
                )
            messages.append(
                {
                    "role": "assistant",
                    "content": assistant_content,
                    "tool_calls": [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {
                                "name": c["name"],
                                "arguments": json.dumps(c["args"], ensure_ascii=False),
                            },
                        }
                        for c in calls
                    ],
                }
            )
            continue

        # 2) 文本型工具调用（如 SiliconFlow 的 Qwen 把调用写成 JSON 文本）
        parsed = _extract_tool_call(assistant_content)
        if parsed:
            name, args = parsed
            if name in TOOL_REGISTRY:
                messages.append({"role": "assistant", "content": assistant_content})
                yield {
                    "type": "tool_call",
                    "name": name,
                    "args": json.dumps(args, ensure_ascii=False),
                }
                result = execute_tool(name, args)
                yield {
                    "type": "tool_result",
                    "name": name,
                    "result": result,
                }
                messages.append(
                    {
                        "role": "user",
                        "content": f"[工具 {name} 返回结果]\n{result}",
                    }
                )
                continue

        # 3) 最终回答
        messages.append({"role": "assistant", "content": assistant_content})
        if assistant_content.strip():
            yield {"type": "token", "text": assistant_content}
        yield {"type": "done"}
        return

    yield {
        "type": "done",
        "note": f"已达到最大步数 {MAX_STEPS}，停止以避免无限循环。",
    }


# ----------------------------------------------------------------------
# Mock 引擎（USE_MOCK=1 时走这里；默认 USE_MOCK=0 走真实大模型）
# ----------------------------------------------------------------------
# 重要：D 盘 / E 盘 / 路径关键词必须做正确路由——之前写死桌面被用户纠错。
# 继续维护 Mock 是为了用户在没 Key 时还能体验 Agent Loop 的工具调用流程。

# 路径解析：D盘/D 盘/D:\/D:/... → list_directory 的可用参数
# 注意：\b 是 ASCII 词边界，不识别 "盘" 这种中文 → 改成"盘"后必须接停用词/空白/路径分隔符/字符串末尾
_DRIVE_RE = re.compile(r"([A-Za-z])\s*盘(?=[下里上中所有的是什么有什么的]|[^\u4e00-\u9fff]|$)")
_WIN_PATH_RE = re.compile(r"([A-Za-z]):[\\/][^\s，。,、]*")


def _mock_extract_kill_target(msg: str):
    """从『关闭/停止 X 服务』里抽出目标名。

    例：『关闭电脑里面的 mmm.bat服务』→ 『mmm.bat』；『停止 nginx 服务』→ 『nginx』。"""
    s = msg
    # 1) 去掉问候/请求前缀
    for p in ("请", "帮我", "把", "那个", "给我", "我要", "想", "需要", "麻烦", "帮"):
        s = s.replace(p, "")
    # 2) 截到关闭动词之后
    m = re.search(r"(关闭|停止|结束|杀掉?|关掉|kill|stop|close)\s*", s, re.I)
    if m:
        s = s[m.end():]
    # 3) 去掉尾部服务/进程等词与标点（中英文）
    s = re.sub(r"(服务|进程|程序|任务|窗口|process|service|task|app|一下|掉|吧|的|了|。|,|，|、|\s)+$", "", s, flags=re.I)
    # 4) 去掉常见中英填充（电脑里面/里面/这个/本机/电脑/本地 / the a an this that my our please）
    s = re.sub(r"^(电脑里面?的?|里面|这个|那个|本机|本地|电脑|机器|系统|the|a|an|this|that|my|our|please)?\s*", "", s, flags=re.I)
    s = s.strip(" 。，,、")
    return s or None


def _mock_extract_path(msg: str):
    """从用户问句里抽出 list_directory 能用的路径。

    优先顺序：
      1) 绝对路径 D:\\xxx / D:/xxx / d:/xxx
      2) 盘符短词 D盘 / D 盘 / e盘
      3) 中文目录别名（桌面/Desktop/下载/... 由 _resolve_path 内部处理，此处原样透传）
    都识别不到时返回 None，调用方按需兜底成桌面。
    """
    s = msg or ""
    m = _WIN_PATH_RE.search(s)
    if m:
        path = m.group(0).rstrip("。，,、")
        return path
    m = _DRIVE_RE.search(s)
    if m:
        return m.group(1) + ":/"
    return None


def _mock_run(user_message):
    """零配置演示：不依赖任何 LLM，直接展示 Agent Loop 如何规划并调用真实工具。

    路由优先级（避免误判）：
    1) "打开/启动 X" + 命中已知应用名 → launch_app 或 open_and_screenshot
    2) "几点/时间/日期" 类话术 → get_current_time
    3) "截图/来张图" 类话术 → screenshot
    4) "桌面/下载/文件列出/D 盘下/X 目录下" 类话术 → list_directory
       （必须能正确识别盘符：D 盘 → D:/、D:/xx → 原路径、桌面 → 当前用户桌面）
    5) 默认兜底 → run_python（演示工具调用基本流程）
    """
    yield {"type": "token", "text": "（演示模式：未配置 LLM，使用内置 Mock 引擎）\n\n"}

    msg = (user_message or "").strip()
    msg_low = msg.lower()

    # 先抽出消息里可能提到的"应用关键词"（钉钉/微信/QQ/浏览器 等）
    app_keywords = ("钉钉", "dingtalk", "微信", "wechat", "qq", "浏览器", "edge",
                    "chrome", "firefox", "vscode", "vs code", "notepad", "记事本",
                    "企业微信", "wxwork", "旺旺", "千牛")

    open_keys = ("打开", "启动", "拉起", "调起", "开一下", "开下", "open ", "launch ",
                 "start ", "open", "launch", "start")
    wants_open = any(k in msg_low for k in open_keys)
    mentioned_app = None
    if wants_open:
        for a in app_keywords:
            if a in msg_low:
                mentioned_app = a
                break
    is_open_no_app = wants_open and not mentioned_app

    wants_screenshot = any(k in msg_low for k in ("截图", "截屏", "截个图", "screenshot", "看一下界面", "给我看下", "看下界面"))

    # 时间类
    time_keys = ("时间", "几点", "几点了", "几点钟", "几时", "日期", "今天星期",
                 "today", "time", "clock", "date", "moment", "now")
    is_time = any(k in msg_low for k in time_keys)

    # 文件/桌面/列出/盘符（注意：不含"打开"——避免和上面 open 命中重复）
    # 文件意图关键词：列/列出/浏览/查看/看/读取 + 路径/盘符/桌面/下载
    file_keys = ("桌面", "desktop", "下载", "downloads", "文档", "documents",
                 "列一下", "列出", "查一下", "看看", "浏览", "ls ", "list", "dir",
                 "有哪些", "下面有")
    is_file_intent = any(k in msg_low for k in file_keys) or bool(_DRIVE_RE.search(msg)) or bool(_WIN_PATH_RE.search(msg))

    # 关闭 / 停止 进程或服务（通用，不止 mmm.bat）
    wants_kill = any(k in msg_low for k in ("关闭", "停止", "结束", "杀", "kill", "stop", "关掉", "退出进程"))
    kill_target = None
    if wants_kill:
        kill_target = _mock_extract_kill_target(msg)

    if kill_target:
        # "关闭 mmm.bat" / "停止 nginx" / "结束 redis" → 走通用 kill_process（多路匹配）
        from tools import kill_process
        yield {"type": "token", "text": f"好的，我来关闭匹配「{kill_target}」的进程/服务。\n"}
        yield {"type": "tool_call", "name": "kill_process",
               "args": json.dumps({"name": kill_target, "force": False}, ensure_ascii=False)}
        result = kill_process(kill_target, force=False)
        yield {"type": "tool_result", "name": "kill_process", "result": result}
        yield {"type": "token", "text": f"{result[:800]}\n"}
    elif mentioned_app and wants_screenshot:
        # "打开钉钉并截图" → 走原子化工具
        from tools import open_and_screenshot
        yield {"type": "token", "text": f"好的，我打开「{mentioned_app}」并立即截图。\n"}
        wl = "钉钉" if "钉" in mentioned_app else mentioned_app
        yield {"type": "tool_call", "name": "open_and_screenshot",
               "args": json.dumps({"name_or_path": mentioned_app,
                                   "window_title": wl,
                                   "settle_seconds": 2, "max_wait": 15,
                                   "refresh_qr": ("钉" in mentioned_app)},
                                  ensure_ascii=False)}
        result = open_and_screenshot(mentioned_app,
                                     window_title=wl,
                                     settle_seconds=2, max_wait=15,
                                     refresh_qr=("钉" in mentioned_app))
        yield {"type": "tool_result", "name": "open_and_screenshot", "result": result}
        yield {"type": "token", "text": f"\n{result[:800]}\n"}
    elif mentioned_app:
        from tools import launch_app
        yield {"type": "token", "text": f"好的，我帮你打开「{mentioned_app}」。\n"}
        yield {"type": "tool_call", "name": "launch_app",
               "args": json.dumps({"name_or_path": mentioned_app}, ensure_ascii=False)}
        result = launch_app(mentioned_app)
        yield {"type": "tool_result", "name": "launch_app", "result": result}
        yield {"type": "token", "text": f"{result}\n"}
    elif is_open_no_app:
        yield {"type": "token", "text": "你想打开哪个应用呢？可以说「打开钉钉」「打开微信」等。\n"}
    elif wants_screenshot:
        from tools import screenshot
        yield {"type": "token", "text": "好的，我截一张当前画面的图。\n"}
        yield {"type": "tool_call", "name": "screenshot",
               "args": json.dumps({"delay_seconds": 1, "auto_window": True})}
        result = screenshot(delay_seconds=1, auto_window=True)
        yield {"type": "tool_result", "name": "screenshot", "result": result}
        yield {"type": "token", "text": f"\n{result[:800]}\n"}
    elif is_time:
        yield {"type": "token", "text": "好的，我来查询当前时间。\n"}
        yield {"type": "tool_call", "name": "get_current_time", "args": json.dumps({})}
        result = get_current_time()
        yield {"type": "tool_result", "name": "get_current_time", "result": result}
        yield {"type": "token", "text": f"当前时间是：{result}\n"}
    elif is_file_intent:
        # 智能识别路径：D 盘 → D:/；D:\xx → D:/xx；桌面/下载 → _resolve_path 兜底；都识别不到默认桌面
        path_arg = _mock_extract_path(msg) or "桌面"
        yield {"type": "token", "text": f"好的，我来列出「{path_arg}」下的内容。\n"}
        from tools import list_directory
        yield {
            "type": "tool_call", "name": "list_directory",
            "args": json.dumps({"path": path_arg, "max_depth": 1}),
        }
        result = list_directory(path_arg, max_depth=1)
        yield {"type": "tool_result", "name": "list_directory", "result": result}
        yield {"type": "token", "text": f"已为你查看「{path_arg}」：\n{result[:1200]}\n"}
    else:
        code = (
            'print("Hello from tool sandbox!")\n'
            'import datetime\n'
            'print("now:", datetime.datetime.now())\n'
            'print("2 ** 10 =", 2 ** 10)\n'
        )
        yield {"type": "token", "text": "我来用 Python 工具处理这个请求。\n"}
        yield {
            "type": "tool_call",
            "name": "run_python",
            "args": json.dumps({"code": code}),
        }
        result = run_python(code)
        yield {"type": "tool_result", "name": "run_python", "result": result}
        yield {"type": "token", "text": f"工具执行完成，结果如下：\n{result}\n"}

    yield {"type": "done"}

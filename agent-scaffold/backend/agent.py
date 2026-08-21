import json
import re
from openai import OpenAI
from config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, USE_MOCK, MAX_STEPS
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
    "请用简体中文回复，步骤清晰。"
)


def _build_messages(user_message):
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]


def _extract_tool_call(text):
    """兼容“文本型工具调用”：模型把调用写成 JSON 文本，如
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
    client = OpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL)

    for _ in range(MAX_STEPS):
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
            calls = []
            for bucket in native_calls.values():
                try:
                    args = json.loads(bucket["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                calls.append(
                    {"id": bucket["id"], "name": bucket["name"], "args": args}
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


def _mock_run(user_message):
    """零配置演示：不依赖任何 LLM，直接展示 Agent Loop 如何规划并调用真实工具。"""
    yield {"type": "token", "text": "（演示模式：未配置 LLM，使用内置 Mock 引擎）\n\n"}

    if "时间" in user_message or "time" in user_message.lower():
        yield {"type": "token", "text": "好的，我来查询当前时间。\n"}
        yield {"type": "tool_call", "name": "get_current_time", "args": json.dumps({})}
        result = get_current_time()
        yield {"type": "tool_result", "name": "get_current_time", "result": result}
        yield {"type": "token", "text": f"当前时间是：{result}\n"}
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

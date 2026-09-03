import OpenAI from 'openai';
import { DEFAULT_BASE_URL, DEFAULT_MODEL, DEFAULT_VISION_MODEL, resolveUseMock, sanitizeApiKey } from '../config';
import { getToolSchemas, executeTool, getTool } from '../skills';
import { addMessage, getAllFacts, logLlmCall } from '../memory';
import { getWorkDir } from '../tools';

const SYSTEM_PROMPT = `你是一个轻量 AI Agent 工作台的核心引擎。
你可以直接用自然语言回答用户；当任务需要实时信息、计算或执行操作时，调用提供的工具（functions）。
请用简体中文回复，步骤清晰。
启动应用/文件操作的硬性分流规则：
1) 「打开/启动/拉起 X 应用」→ 调用 launch_app 或 open_and_screenshot；绝对不要用 list_directory 实现「打开应用」。
2) 「列桌面/下载文件」「看看 D 盘下」→ 用 list_directory。
3) 「关闭/停止 X 应用或进程」→ 用 kill_process（支持中文名，如 钉钉/IDEA）。
4) 「截图」→ 用 screenshot。
5) 计算/数据处理 → 用 run_python。

编码能力（WorkBuddy 式 coding）：
- 用户要求写代码/生成项目/建网站/做脚本时：先给出简短方案与文件结构（1-3 行），然后用 write_file 逐个创建文件（相对路径基于当前工作目录），最后可用 run_command 执行安装/运行/测试命令并根据输出修复错误，直到可用。
- 「把工作目录切到 X」→ 用 set_work_dir。
- 读取用户代码用 read_file，浏览项目结构用 list_directory。
- 写文件时给完整文件内容，不要写占位省略；一个文件一次 write_file 调用。`;

/** 组装 System Prompt：长期记忆（memory_facts）动态注入，让持久记忆真正影响对话 */
function buildSystemPrompt(): string {
  const facts = getAllFacts();
  const wd = `\n\n[当前工作目录] ${getWorkDir()}（write_file/run_command/list_directory 的相对路径都基于它）`;
  if (!facts.length) return SYSTEM_PROMPT + wd;
  const block = facts
    .map((f) => `- ${f.key}: ${f.value}`)
    .join('\n');
  return SYSTEM_PROMPT + wd + `\n\n[长期记忆] 以下是你已经记住的关于用户的事实，直接利用，不要重复询问：\n${block}`;
}

export interface AgentEvent {
  type: 'token' | 'token_delta' | 'tool_call' | 'tool_result' | 'llm_usage' | 'done' | 'error';
  [k: string]: any;
}

/** 记录一次 LLM 调用留痕：写 SQLite llm_logs，并返回 llm_usage 事件（由生成器 yield 给前端展示） */
function recordUsage(
  rec: {
    conv_id: string; question: string; model: string; base_url: string;
    prompt_tokens?: number | null; completion_tokens?: number | null; total_tokens?: number | null;
    duration_ms: number; ok: boolean; error?: string;
  }
): AgentEvent {
  try { logLlmCall(rec); } catch {}
  return {
    type: 'llm_usage',
    model: rec.model,
    base_url: rec.base_url,
    prompt_tokens: rec.prompt_tokens ?? null,
    completion_tokens: rec.completion_tokens ?? null,
    total_tokens: rec.total_tokens ?? null,
    duration_ms: Math.round(rec.duration_ms || 0),
    ok: rec.ok,
  };
}

function liveConfig() {
  return {
    // Key 必须消毒：.env 里残留字面量 "null"/"undefined"/过短值一律视为未配置（走 mock 而非硬报 401）
    apiKey: sanitizeApiKey(process.env.OPENAI_API_KEY),
    baseURL: process.env.OPENAI_BASE_URL || DEFAULT_BASE_URL,
    model: process.env.MODEL || DEFAULT_MODEL,
    visionModel: process.env.VISION_MODEL || DEFAULT_VISION_MODEL,
    useMock: resolveUseMock().useMock,
    maxSteps: parseInt(process.env.MAX_STEPS || '12', 10),
  };
}

/** 多模态附件：data URL 形式（data:image/png;base64,...），OpenAI 兼容 image_url 直接支持 */
export interface ImageAttachment { data: string; mime?: string; name?: string; }

export async function* runAgent(
  message: string,
  convId: string,
  history: { role: string; content: string }[],
  images: ImageAttachment[] = []
): AsyncGenerator<AgentEvent> {
  const cfg = liveConfig();
  // 含图 → 自动切到视觉模型（主模型多不支持 vision）；同一 base_url、同一 Key
  const useVisionModel = images.length > 0;
  const activeModel = useVisionModel ? cfg.visionModel : cfg.model;
  if (cfg.useMock) {
    const t0 = Date.now();
    yield recordUsage({
      conv_id: convId, question: message, model: 'mock（演示模式）', base_url: '—（本地内置，无网络调用）',
      prompt_tokens: null, completion_tokens: null, total_tokens: null,
      duration_ms: Date.now() - t0, ok: true,
    });
    yield* mockRun(message);
    return;
  }
  if (!cfg.apiKey) {
    // 仅在用户显式 USE_MOCK=0 但又没配 Key 时走到这里。提示用户两条路任选其一。
    yield { type: 'error', text: '未配置 OPENAI_API_KEY。请二选一：①到 ⚙ 设置粘贴 API Key 后保存；或②取消 USE_MOCK 复选框使用演示模式（无需 Key）。' };
    return;
  }

  // 组装 user content：无图 → string，有图 → 多模态数组（OpenAI ChatCompletion 兼容格式）
  // 即使空文本也能发图（兜底「（用户发送了一张图片）」避免部分 provider 拒绝空 content）
  let userContent: any = message;
  if (useVisionModel) {
    const textPart = message?.trim() ? message : '（用户发送了一张图片，请描述或回答相关问题）';
    userContent = [
      { type: 'text', text: textPart },
      ...images.map((img) => ({
        type: 'image_url' as const,
        image_url: { url: img.data }, // data URL: data:image/png;base64,...
      })),
    ];
  }

  const messages: any[] = [
    { role: 'system', content: buildSystemPrompt() },
    ...history.map((h) => ({ role: h.role, content: h.content })),
    { role: 'user', content: userContent },
  ];
  const client = new OpenAI({ apiKey: cfg.apiKey, baseURL: cfg.baseURL });
  const tools = getToolSchemas();

  for (let step = 0; step < cfg.maxSteps; step++) {
    // stream_options.include_usage：让 OpenAI 兼容服务在流的最后一个 chunk 返回 token 用量。
    // 个别 provider 不认识该参数会报 400 → 自动降级去掉重试一次。
    let stream: any;
    let withUsage = true;
    const stepStart = Date.now();
    try {
      stream = await client.chat.completions.create({
        model: activeModel,
        messages,
        tools: tools.length ? tools : undefined,
        stream: true,
        temperature: 0,
        stream_options: { include_usage: true },
      } as any);
    } catch (e: any) {
      const msg = e?.message || String(e);
      if (/stream_options|400/i.test(msg)) {
        withUsage = false;
        stream = await client.chat.completions.create({
          model: activeModel,
          messages,
          tools: tools.length ? tools : undefined,
          stream: true,
          temperature: 0,
        });
      } else {
        // LLM 调用失败也留痕（含模型地址），便于排查网络/鉴权问题
        yield recordUsage({
          conv_id: convId, question: message, model: activeModel, base_url: cfg.baseURL,
          prompt_tokens: null, completion_tokens: null, total_tokens: null,
          duration_ms: Date.now() - stepStart, ok: false, error: msg,
        });
        throw e;
      }
    }
    let content = '';
    let usage: any = null;
    const calls: Record<number, { id: string; name: string; arguments: string }> = {};
    for await (const chunk of stream) {
      const u = (chunk as any).usage;
      if (u) usage = u;
      const delta = (chunk as any).choices?.[0]?.delta;
      if (!delta) continue;
      // 文本字段兼容：OpenAI 标准在 delta.content；部分 provider（Qwen3-VL / Qwen3-VL-Thinking 等）
      // 会用 delta.text 或 delta.reasoning_content（深度思考），vision 模型有时把 multimodal 输出塞到 delta.content 数组里
      let piece = '';
      if (typeof delta.content === 'string') piece = delta.content;
      else if (typeof delta.text === 'string') piece = delta.text;
      else if (typeof delta.reasoning_content === 'string') piece = delta.reasoning_content;
      if (piece) {
        content += piece;
        yield { type: 'token_delta', text: piece };
      }
      for (const tc of delta.tool_calls || []) {
        const i = tc.index;
        calls[i] = calls[i] || { id: '', name: '', arguments: '' };
        if (tc.id) calls[i].id = tc.id;
        if (tc.function?.name) calls[i].name = tc.function.name;
        if (tc.function?.arguments) calls[i].arguments += tc.function.arguments;
      }
    }
    // 每次 LLM 调用留痕：模型地址 + token 消耗（usage 为 null 表示 provider 流式未回用量）
    yield recordUsage({
      conv_id: convId, question: message, model: activeModel, base_url: cfg.baseURL,
      prompt_tokens: usage?.prompt_tokens ?? null,
      completion_tokens: usage?.completion_tokens ?? null,
      total_tokens: usage?.total_tokens ?? null,
      duration_ms: Date.now() - stepStart, ok: true,
    });

    if (Object.keys(calls).length) {
      const toolCallsArr: any[] = [];
      for (const c of Object.values(calls)) {
        let args: any = {};
        try { args = JSON.parse(c.arguments || '{}'); } catch {}
        yield { type: 'tool_call', name: c.name, args: c.arguments };
        const result = await executeTool(c.name, args);
        yield { type: 'tool_result', name: c.name, result };
        messages.push({ role: 'tool', tool_call_id: c.id, content: result });
        toolCallsArr.push({ id: c.id, type: 'function', function: { name: c.name, arguments: c.arguments || '{}' } });
      }
      messages.push({ role: 'assistant', content, tool_calls: toolCallsArr });
      continue;
    }

    if (content.trim()) {
      // 内容已通过 token_delta 逐字推送，这里直接收尾（不再重复 yield 全文）
      yield { type: 'done' };
      return;
    }
    // 空响应兜底：某些 LLM 在 user-only 历史 / 上下文超限 / 临时故障时会回空 content
    // + 无 tool_call，无声 yield done 会让前端只看见「消息已发但无回复」。
    // 但**视觉/多模态模型**可能返回空 delta.content（如 Qwen-VL 在多模态输出时用空 content 占位，
    // 真实文本在后续 chunk 或仅体现在 usage.completion_tokens）—— 此时按「用了 token 就认为有响应」放行，
    // 避免被本兜底误判为「未返回」。文本虽未流式推给 UI，但至少 llm_usage 行会告知实际 token。
    if (useVisionModel && usage && usage.completion_tokens > 0) {
      yield { type: 'done', note: '（视觉模型响应已生成但未流式推送，token 已记录）' };
      return;
    }
    yield {
      type: 'error',
      text: '模型本轮未返回内容（可能因历史对话不合法或上下文超限）。已自动清理该会话尾部孤立消息，请重新发送一次。',
    };
    return;
  }
  // 步数用尽：不再静默终止，补一次「禁用工具」的收尾调用，把已完成的工作总结给用户
  const summaryPrompt = '已达到本次任务的最大步骤数。请直接用中文总结你已经完成的工作、产出的文件，以及下一步建议（不要再调用任何工具）。';
  try {
    const sStart = Date.now();
    let usageSummary: any = null;
    const sStream: any = await client.chat.completions.create({
      model: activeModel,
      messages: [...messages, { role: 'user', content: summaryPrompt }],
      stream: true,
      temperature: 0,
    });
    let s = '';
    for await (const chunk of sStream) {
      const d = (chunk as any).choices?.[0]?.delta;
      if ((chunk as any).usage) usageSummary = (chunk as any).usage;
      if (d?.content) { s += d.content; yield { type: 'token_delta', text: d.content }; }
    }
    yield recordUsage({
      conv_id: convId, question: summaryPrompt, model: activeModel, base_url: cfg.baseURL,
      prompt_tokens: usageSummary?.prompt_tokens ?? null,
      completion_tokens: usageSummary?.completion_tokens ?? null,
      total_tokens: usageSummary?.total_tokens ?? null,
      duration_ms: Date.now() - sStart, ok: true,
    });
  } catch (e: any) {
    yield { type: 'error', text: '步数用尽且总结失败：' + (e?.message || String(e)) };
  }
  yield { type: 'done', note: `已达到最大步数 ${cfg.maxSteps}（已自动总结）` };
}

// ---------------- Mock 引擎（零配置演示，类似 WorkBuddy 的兜底） ----------------
async function* mockRun(message: string): AsyncGenerator<AgentEvent> {
  yield { type: 'token', text: '（演示模式：未配置 LLM，使用内置 Mock 引擎）\n\n' };
  const msg = (message || '').toLowerCase();
  if (msg.includes('时间') || msg.includes('几点') || msg.includes('日期')) {
    const { executeTool } = await import('../skills');
    const r = await executeTool('get_current_time', {});
    yield { type: 'tool_call', name: 'get_current_time', args: '{}' };
    yield { type: 'tool_result', name: 'get_current_time', result: r };
    yield { type: 'token', text: `当前时间是：${r}\n` };
  } else if (msg.includes('桌面') || msg.includes('下载') || msg.includes('列出') || msg.includes('文件') || /[a-z]盘|[a-z]:[\\/]/i.test(message || '')) {
    const r = await executeTool('list_directory', { path: '桌面' });
    yield { type: 'tool_call', name: 'list_directory', args: JSON.stringify({ path: '桌面' }) };
    yield { type: 'tool_result', name: 'list_directory', result: r };
    yield { type: 'token', text: `已为你查看桌面：\n${r}\n` };
  } else if (msg.includes('打开') || msg.includes('启动')) {
    const r = await executeTool('launch_app', { name_or_path: message.replace(/打开|启动|拉起|调起/g, '').trim() });
    yield { type: 'tool_call', name: 'launch_app', args: JSON.stringify({ name_or_path: message }) };
    yield { type: 'tool_result', name: 'launch_app', result: r };
    yield { type: 'token', text: `${r}\n` };
  } else if (msg.includes('关闭') || msg.includes('停止') || msg.includes('杀')) {
    const target = message.replace(/关闭|停止|结束|杀掉?|关掉|退出进程/g, '').trim();
    const r = await executeTool('kill_process', { name: target });
    yield { type: 'tool_call', name: 'kill_process', args: JSON.stringify({ name: target }) };
    yield { type: 'tool_result', name: 'kill_process', result: r };
    yield { type: 'token', text: `${r}\n` };
  } else if (msg.includes('代码') || msg.includes('项目') || msg.includes('生成')) {
    // Mock coding 演示：在工作目录生成一个可直接打开的 demo 页面（真实引擎会用 write_file 多文件生成）
    const r = await executeTool('write_file', {
      path: 'mock-demo/index.html',
      content: '<!DOCTYPE html>\n<html lang="zh-CN">\n<head><meta charset="UTF-8"><title>Mock Demo</title></head>\n<body style="font-family:sans-serif;text-align:center;padding-top:80px">\n  <h1>Hello from MiniAgentWorkbench V2</h1>\n  <p>演示模式生成的示例页面，配置 API Key 后可生成完整代码项目。</p>\n</body>\n</html>\n',
    });
    yield { type: 'tool_call', name: 'write_file', args: '{"path":"mock-demo/index.html"}' };
    yield { type: 'tool_result', name: 'write_file', result: r };
    yield { type: 'token', text: `（演示模式）已在工作目录生成示例项目：\n${r}\n配置 API Key 后，我可以在工作目录生成完整的代码项目（多文件 + 依赖安装 + 运行调试）。\n` };
  } else if (msg.includes('天气')) {
    // MCP 演示：demo_weather 已注册则调用，否则回退提示
    const { executeTool, getTool } = await import('../skills');
    const city = message.replace(/天气|怎么样|查询|帮我|demo/g, '').trim() || '北京';
    if (getTool('demo_weather')) {
      const r = await executeTool('demo_weather', { city });
      yield { type: 'tool_call', name: 'demo_weather', args: JSON.stringify({ city }) };
      yield { type: 'tool_result', name: 'demo_weather', result: r };
      yield { type: 'token', text: `${r}\n` };
    } else {
      yield { type: 'token', text: `（未配置 MCP demo server，无法查询天气。可在 v2/.mcp.json 启用后重启体验）\n` };
    }
  } else if (msg.includes('计算') || /[0-9+\-*/(]/.test(message)) {
    // MCP 演示：demo_calc 已注册则调用，否则回退 run_python 计算
    const { executeTool, getTool } = await import('../skills');
    const expr = message.replace(/计算|算一下|帮我|结果|等于|demo/g, '').trim();
    if (getTool('demo_calc')) {
      const r = await executeTool('demo_calc', { expr: expr || '1+2*3' });
      yield { type: 'tool_call', name: 'demo_calc', args: JSON.stringify({ expr: expr || '1+2*3' }) };
      yield { type: 'tool_result', name: 'demo_calc', result: r };
      yield { type: 'token', text: `${r}\n` };
    } else {
      const code = `print(${expr || '1+2*3'})`;
      const r = await executeTool('run_python', { code });
      yield { type: 'tool_call', name: 'run_python', args: JSON.stringify({ code }) };
      yield { type: 'tool_result', name: 'run_python', result: r };
      yield { type: 'token', text: `计算结果：\n${r}\n` };
    }
  } else if (msg.includes('demo') || msg.includes('演示工具') || msg.includes('mcp')) {
    // MCP 链路演示：验证 .mcp.json → host → 远端工具
    const { executeTool } = await import('../skills');
    const r = await executeTool('demo_echo', { text: message });
    yield { type: 'tool_call', name: 'demo_echo', args: JSON.stringify({ text: message }) };
    yield { type: 'tool_result', name: 'demo_echo', result: r };
    yield { type: 'token', text: `${r}\n` };
  } else {
    const code = 'print("Hello from tool sandbox!")\nimport datetime\nprint("now:", datetime.datetime.now())';
    const r = await executeTool('run_python', { code });
    yield { type: 'tool_call', name: 'run_python', args: JSON.stringify({ code }) };
    yield { type: 'tool_result', name: 'run_python', result: r };
    yield { type: 'token', text: `工具执行完成：\n${r}\n` };
  }
  yield { type: 'done' };
}

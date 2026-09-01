// ============================================================
// MCP Demo Server（手写 stdio JSON-RPC 2.0，零依赖）
// 用途：验证 V2 的 MCP Host（src/mcp.ts）能启动外部 server、
//       完成 initialize / tools/list / tools/call 全链路，
//       并把远端工具注册进 Agent 可调用列表。
// 用法：由 .mcp.json 配置，随服务启动自动拉起；也可独立调试：
//       node mcp-server-demo.js  （然后手动逐行发 JSON-RPC）
// ============================================================
'use strict';

const readline = require('readline');

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });

function send(msg) {
  process.stdout.write(JSON.stringify(msg) + '\n');
}

const TOOLS = [
  {
    name: 'demo_echo',
    description: '回显输入文本（MCP 演示工具）',
    inputSchema: {
      type: 'object',
      properties: { text: { type: 'string', description: '要回显的文本' } },
      required: ['text'],
    },
  },
  {
    name: 'demo_calc',
    description: '四则运算计算器（MCP 演示工具），支持 + - * / 与括号',
    inputSchema: {
      type: 'object',
      properties: { expr: { type: 'string', description: '算术表达式，如 1+2*3' } },
      required: ['expr'],
    },
  },
  {
    name: 'demo_weather',
    description: '返回指定城市的模拟天气（MCP 演示工具，数据为静态示例）',
    inputSchema: {
      type: 'object',
      properties: { city: { type: 'string', description: '城市名，如 北京/上海/深圳/广州' } },
      required: ['city'],
    },
  },
];

function callTool(name, args) {
  switch (name) {
    case 'demo_echo':
      return { content: [{ type: 'text', text: `[demo_echo] ${String(args.text || '')}` }] };
    case 'demo_calc': {
      // 只允许数字与运算符号，杜绝注入
      const expr = String(args.expr || '').replace(/[^0-9+\-*/().\s]/g, '');
      let val;
      try {
        val = Function(`"use strict"; return (${expr || '0'});`)();
      } catch (e) {
        val = '表达式非法';
      }
      return { content: [{ type: 'text', text: `[demo_calc] ${expr || '(空)'} = ${val}` }] };
    }
    case 'demo_weather': {
      const table = { 北京: '晴，26℃', 上海: '小雨，24℃', 深圳: '多云，30℃', 广州: '雷阵雨，29℃' };
      return { content: [{ type: 'text', text: `[demo_weather] ${args.city}：${table[args.city] || '晴，25℃（模拟数据）'}` }] };
    }
    default:
      return { isError: true, content: [{ type: 'text', text: `未知工具: ${name}` }] };
  }
}

rl.on('line', (line) => {
  let msg;
  try { msg = JSON.parse(line); } catch { return; }

  if (msg.method === 'initialize') {
    send({
      jsonrpc: '2.0',
      id: msg.id,
      result: {
        protocolVersion: '2024-11-05',
        capabilities: { tools: { listChanged: false } },
        serverInfo: { name: 'demo-mcp-server', version: '1.0.0' },
      },
    });
  } else if (msg.method === 'notifications/initialized') {
    // 通知类：无需响应
  } else if (msg.method === 'tools/list') {
    send({ jsonrpc: '2.0', id: msg.id, result: { tools: TOOLS } });
  } else if (msg.method === 'tools/call') {
    send({ jsonrpc: '2.0', id: msg.id, result: callTool(msg.params.name, msg.params.arguments || {}) });
  } else {
    send({ jsonrpc: '2.0', id: msg.id, error: { code: -32601, message: `Method not found: ${msg.method}` } });
  }
});

process.stdout.write('demo-mcp-server 已就绪（stdio JSON-RPC）\n');

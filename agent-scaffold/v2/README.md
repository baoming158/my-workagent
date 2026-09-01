# Mini Agent Workbench V2

WorkBuddy 同款架构的本地 AI Agent 桌面工作台（全量 Node.js 重写）。

## 技术栈（对齐 WorkBuddy）
- **桌面外壳**：Electron（替代原 pywebview）
- **后端引擎**：Node.js + TypeScript，OpenAI 兼容协议调大模型
- **工具协议**：本地 Skill 加载器 + MCP Host（stdio JSON-RPC），对标 WorkBuddy 的 Skill + MCP 双机制
- **记忆**：SQLite（better-sqlite3，不可用时回退 JSON），对标 WorkBuddy 的本地持久化
- **安全**：`run_python` 改为子进程沙箱执行（不再主进程 exec）
- **健壮性**：`.env` 多候选可写路径探测；`/chat` 首包立即下发（flushHeaders）+ 总超时兜底（默认 120s，`CHAT_TIMEOUT_MS` 可调）

## 目录
```
v2/
  src/
    config.ts      # 配置（env 驱动，兜底 SiliconFlow+DeepSeek-V3；.env 多候选路径探测）
    memory.ts      # 持久记忆（对话历史 / 长期事实 / 工具审计）
    tools.ts       # 8 个内置工具（run_python 子进程沙箱）
    skills.ts      # 工具注册表 + Skill 加载器
    mcp.ts         # MCP Host（手写 stdio JSON-RPC）
    agent/engine.ts# Agent 循环（替代 agent.py 的 run_agent）
    server.ts      # HTTP + SSE + 静态前端 + /api/*（替代 main.py）
    index.ts       # 入口（先注册内置工具，再起扩展加载与服务）
  electron/        # Electron 主进程 + preload
  frontend/        # 桌面窗口 UI（index.html，Express 静态托管）
  skills/          # 用户/内置技能（SKILL.md + handler.js，重启即加载）
  _build.js        # 构建脚本（见下「为什么不用 tsc CLI」）
  .mcp.json.example# MCP 服务接入示例
```

## 开发
```bash
npm install --ignore-scripts   # 跳过 electron 大体积下载与 better-sqlite3 原生编译（用 JSON 回退）
npm run dev                    # _build.js 编译 + 启动后端（build/index.js）
# 另开终端：npm run electron    # 编译 + 启动 Electron 桌面壳
```

## 为什么不用 tsc CLI（_build.js 的由来）
本开发机（WorkBuddy 管控环境）存在两个文件系统钩子，导致 `tsc` CLI 无法落盘：
1. **`dist/` 目录被锁**：对其下已存在文件覆盖写会抛 `EPERM`，且 `fs.rmSync('dist')` 被
   `[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]` 拒绝（批量删除阈值 50）；
2. **刚被执行过的 .js 会被 Defender 锁定**：服务被强杀后覆盖写其产物同样 `EPERM`。

因此 `_build.js` 用 TypeScript Compiler API 进程内编译到 **`build/**（未被锁定的目录），
遇到锁定的文件输出 `.new` 副本提示手工同步，绝不让构建中断。
普通机器上 `npx tsc -p tsconfig.json`（outDir=build）同样可用。

## 与 V1/main 的关系
- `main` = Windows 版（PyInstaller + py2app，pywebview）
- `feature/macos-port` = macOS 移植
- `v2` = WorkBuddy 同款架构重写：Electron 壳 + Node 后端 + 可插拔工具 + 持久记忆

## 已知限制（阶段一）
- better-sqlite3 未编译原生模块时自动回退 JSON 存储（功能等价，非 SQLite）；需 `npm rebuild better-sqlite3`（要求本机构建工具链）启用真 SQLite
- MCP Host 已实现但需在 `v2/.mcp.json` 配置服务器后实测
- Electron GUI 需在本地桌面会话中运行 `npm run electron` 实测

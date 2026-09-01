# Mini Agent Workbench V2

WorkBuddy 同款架构的本地 AI Agent 桌面工作台（全量 Node.js 重写）。

## 技术栈（对齐 WorkBuddy）
- **桌面外壳**：Electron（替代原 pywebview；关闭窗口最小化到托盘，单实例锁）
- **后端引擎**：Node.js + TypeScript，OpenAI 兼容协议调大模型
- **工具协议**：本地 Skill 加载器 + MCP Host（stdio JSON-RPC），对标 WorkBuddy 的 Skill + MCP 双机制
- **记忆**：SQLite（better-sqlite3，不可用时回退 JSON），会话列表自动命名，长期事实注入 System Prompt
- **安全**：`run_python` 子进程沙箱执行（不再主进程 exec）
- **健壮性**：`.env` 多候选可写路径探测；`/chat` 首包立即下发（flushHeaders）+ 总超时兜底（默认 120s，`CHAT_TIMEOUT_MS` 可调）

## 目录
```
v2/
  src/
    config.ts      # 配置（env 驱动，兜底 SiliconFlow+DeepSeek-V3；.env 多候选路径探测）
    memory.ts      # 持久记忆（对话历史 / 长期事实 / 工具审计）
    tools.ts       # 8 个内置工具（run_python 子进程沙箱）
    skills.ts      # 工具注册表 + Skill 加载器
    mcp.ts         # MCP Host（手写 stdio JSON-RPC；node 命令自动解析为当前可执行文件）
    agent/engine.ts# Agent 循环（替代 agent.py 的 run_agent；长期记忆动态注入 System Prompt）
    server.ts      # HTTP + SSE + 静态前端 + /api/*（替代 main.py）
    index.ts       # 入口（先注册内置工具，再起扩展加载与服务）
  electron/        # Electron 主进程 + preload（关闭到托盘、防白屏、任务栏分组）
  frontend/        # 桌面窗口 UI（会话列表 + 工具面板 + 设置抽屉，Express 静态托管）
  skills/          # 用户/内置技能（SKILL.md + handler.js，重启即加载）
  mcp-server-demo.js # MCP 演示 server（3 个工具：demo_echo/demo_calc/demo_weather）
  .mcp.json        # MCP 服务配置（demo server 已接入，随服务自动启动）
  _build.js        # 构建脚本（见下「为什么不用 tsc CLI」）
```

## 开发
```bash
npm install --ignore-scripts   # 跳过 electron 大体积下载与 better-sqlite3 原生编译（用 JSON 回退）
npm run dev                    # _build.js 编译 + 启动后端（build/index.js）
# 另开终端：npm run electron    # 编译 + 启动 Electron 桌面壳
# 浏览器等价体验：启动后访问 http://127.0.0.1:8000（Electron 窗口加载的就是同一地址）
```

> ⚠️ **在 WorkBuddy 等 Electron 宿主的终端里测试 electron 的坑**：宿主会给子进程注入
> `ELECTRON_RUN_AS_NODE=1` 和 `NODE_OPTIONS=--use-system-ca`（Electron 33 内嵌 Node 20 不认识后者），
> 导致 electron.exe 被迫以纯 Node 模式运行：打包 exe 秒退(exit 0)、dev 模式报
> `Cannot find module 'electron'`。这不是应用的问题。测试前清掉即可：
> ```bash
> env -u ELECTRON_RUN_AS_NODE -u NODE_OPTIONS ./node_modules/.bin/electron .
> ```
> （PowerShell：`$env:ELECTRON_RUN_AS_NODE=$null; $env:NODE_OPTIONS=$null`）
> 用户从资源管理器双击不受影响。启动卡壳时可看 `%APPDATA%\mini-agent-workbench-v2\boot-trace.log`。

## MCP 接入（工具/技能可插拔之二）
`v2/.mcp.json` 声明 stdio MCP server，服务启动时自动拉起并注册其工具：

```json
{ "mcpServers": { "demo": { "command": "node", "args": ["mcp-server-demo.js"] } } }
```

- `command` 为 `node` 时自动使用当前进程的可执行文件（不依赖 PATH，Electron 打包后同样成立）
- 请求带 15s 超时兜底、spawn 失败不崩溃宿主
- 启动日志出现 `[mcp] ✅ 已连接 "demo"，注册 3 个工具` 即成功；`/api/server-info` 的 `tools` 中
  带 `source: "mcp"` 条目
- Mock 演示模式下直接对话即可验证：`北京天气怎么样`（demo_weather）、`帮我计算 12*8-3`（demo_calc）、`演示工具`（demo_echo）

## 运行模式（开箱即用 + 一键升级）

引擎根据环境自动决定走 mock 还是真 LLM，由 `config.resolveUseMock()` 集中判断：

| `OPENAI_API_KEY` | `USE_MOCK` 环境 | 实际模式 | `use_mock_reason` |
|---|---|---|---|
| 空 / 未设 | 未设 | **Mock（演示模式）** | `no_api_key` ← 开箱即用 |
| 空 / 未设 | `=1` | Mock | `explicit_env` |
| 空 / 未设 | `=0` | 报错（提示去 ⚙ 设置粘贴 Key 或开 USE_MOCK） | `env_off` |
| 已设 | 未设 | 真 LLM | `api_key_present` |
| 已设 | `=1` | Mock | `explicit_env` |
| 已设 | `=0` | 真 LLM | `env_off` |

UI 顶栏会同步显示模式徽标：橙色「🎭 演示模式（未配置 API Key）」或绿色「🔑 API 已配置」。
从演示模式升级到真引擎：⚙ 设置 → 粘贴 `OPENAI_API_KEY` → 保存 → 退出 exe 重启即可（`.env` 写在 `%LOCALAPPDATA%\MiniAgentWorkbench\.env`）。

## 启用真 SQLite（默认 JSON 回退）
better-sqlite3 是原生模块，`--ignore-scripts` 安装时无编译产物，会自动回退 JSON 存储。
两种启用方式：

```bash
# 方式 A（推荐，有预编译包）：先确保用 Node ≥ 20 再重装
export PATH="/c/Users/Administrator/.workbuddy/binaries/node/versions/22.22.2:$PATH"
cd agent-scaffold/v2 && npm rebuild better-sqlite3
# 或直接重装：npm install better-sqlite3

# 方式 B（无预编译包时）：本机构建工具链编译
npm install --build-from-source better-sqlite3
```

启用后启动日志显示 `[memory] SQLite 持久化已启用`，`/api/server-info` 的 `storage_mode` 变为 `sqlite`。

## Electron 打包（Windows 安装包）
```bash
npm install            # 补装 electron 二进制（国内网络慢：见下方镜像说明）
npm run dist:win       # _build.js + electron-builder → release/ 下生成 NSIS 安装包
```
- electron-builder 配置见 `package.json` 的 `build` 字段（appId `com.miniagent.workbench.v2`、NSIS、桌面快捷方式）
- Electron 二进制下载慢：设置镜像 `set ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/` 后重跑 install.js；
  或把 `electron-v33.4.11-win32-x64.zip` 放到 `%LOCALAPPDATA%\electron\Cache\` 离线安装；
  开发期可 `set ELECTRON_SKIP_BINARY_DOWNLOAD=1` 跳过（此时浏览器访问等效体验）
- **已验证产物**（v22 node + npmmirror）：
  - `release/MiniAgentWorkbenchV2 Setup 2.0.0.exe` ≈ 82MB（NSIS 安装包，含 Chromium）
  - `release/win-unpacked/MiniAgentWorkbenchV2.exe` ≈ 181MB（绿色版，asar 内含 build/ + skills/ + mcp/ + .mcp.json + 适配 Electron 的 better-sqlite3 binding）
  - 总耗时约 1 分 46 秒（含 better-sqlite3 原生 binding 重新构建为 Electron 兼容版本）
  - 安装包内 sqlite binding 由 electron-builder 重新编译，**桌面启动后即真 SQLite 存储**，不再 JSON 回退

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

import './tools'; // 加载时把 8 个内置工具注册进注册表（必须最先 import）
import { startServer } from './server';
import { loadSkills } from './skills';
import { loadMcpServers } from './mcp';

// 启动顺序（对标 WorkBuddy：引擎 + 扩展 + 记忆全部就绪后再开门）
loadSkills();
loadMcpServers();
startServer().catch((e) => {
  console.error('启动失败:', e);
  process.exit(1);
});

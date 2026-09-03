// Electron 主进程（对标 WorkBuddy：Electron 壳 spawn/承载 Node 后端，再开窗口）
const { app, BrowserWindow, Tray, Menu, nativeImage } = require('electron');
const path = require('path');

let mainWindow = null;
let tray = null;
let server = null;
let isQuitting = false; // 区分「关闭到托盘」与「真正退出」

// 启动追踪：写入 userData（打包后 app.asar 只读，__dirname 相对路径会静默失败）
const TRACE = path.join(app.getPath('userData'), 'boot-trace.log');
const trace = (m) => { try { require('fs').appendFileSync(TRACE, `${new Date().toISOString()} ${m}\n`); } catch {} };
process.on('uncaughtException', (e) => trace('uncaughtException: ' + (e && e.stack || e)));
process.on('unhandledRejection', (e) => trace('unhandledRejection: ' + (e && (e.stack || e))));
trace(`=== 启动 argv=${process.argv.join(' ')} NODE_OPTIONS=${process.env.NODE_OPTIONS || ''}`);

async function boot() {
  try {
    trace('boot: 开始');
    // 初始化顺序必须与 build/index.js 一致：工具注册 → skills → MCP → 开门
    // （此前只 require 了 server.js，导致打包版 tools:[] —— 内置工具/skill/MCP 全部缺失）
    require('../build/tools.js');                       // 副作用 import：注册 8 个内置工具
    trace('boot: tools.js 已加载');
    const { loadSkills } = require('../build/skills.js');
    const { loadMcpServers } = require('../build/mcp.js');
    const { startServer } = require('../build/server.js');
    loadSkills();
    trace('boot: skills 已加载');
    loadMcpServers();
    trace('boot: mcp 已启动');
    server = await startServer();
    trace('boot: server 已启动 port=' + (global.PORT || 8000));
    createWindow();
    createTray();
    trace('boot: 窗口+托盘完成');
  } catch (e) {
    trace('boot 失败: ' + ((e && e.stack) || e));
    // 打包后没有控制台，启动失败必须弹窗可见，否则表现为"连不上后端"的哑故障
    const { dialog } = require('electron');
    dialog.showErrorBox('Mini Agent Workbench 启动失败', String((e && e.stack) || e));
    app.quit();
  }
}

function createWindow() {
  const port = global.PORT || 8000;
  mainWindow = new BrowserWindow({
    title: 'Mini Agent Workbench V2',
    width: 1280,
    height: 820,
    minWidth: 960,
    minHeight: 640,
    backgroundColor: '#0f1115', // 与前端背景一致，避免白屏闪烁
    autoHideMenuBar: true,       // 隐藏默认菜单栏
    webPreferences: {
      // preload 必须从真实文件系统加载；asar 内的 preload 在 Electron 33 下会导致页面无法完成加载。
      // 打包态指向 app.asar.unpacked/electron/preload.js，dev 态回退真实路径 __dirname/preload.js。
      preload: process.resourcesPath
        ? path.join(process.resourcesPath, 'app.asar.unpacked', 'electron', 'preload.js')
        : path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  mainWindow.loadURL(`http://127.0.0.1:${port}`);
  mainWindow.webContents.on('did-fail-load', (event, errorCode, errorDescription, validatedURL) => {
    trace(`window did-fail-load: code=${errorCode} desc=${errorDescription} url=${validatedURL}`);
  });
  mainWindow.webContents.on('did-finish-load', () => {
    trace('window did-finish-load: ' + mainWindow.webContents.getURL());
  });
  // 关闭按钮 → 隐藏到托盘（后台常驻），真正退出走托盘菜单
  mainWindow.on('close', (e) => {
    if (!isQuitting) {
      e.preventDefault();
      mainWindow.hide();
    }
  });
  mainWindow.on('closed', () => { mainWindow = null; });
}

function createTray() {
  try {
    tray = new Tray(nativeImage.createEmpty());
    const ctx = Menu.buildFromTemplate([
      { label: '显示主窗口', click: () => { if (mainWindow) { mainWindow.show(); mainWindow.focus(); } } },
      { type: 'separator' },
      { label: '退出', click: () => { isQuitting = true; app.quit(); } },
    ]);
    tray.setToolTip('Mini Agent Workbench V2');
    tray.setContextMenu(ctx);
    tray.on('double-click', () => { if (mainWindow) { mainWindow.show(); mainWindow.focus(); } });
  } catch (e) {
    console.warn('[electron] 托盘初始化跳过:', e.message);
  }
}

// 单实例锁（对标 launcher.py 的 SingleInstance）
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.setAppUserModelId('com.miniagent.workbench.v2'); // Windows 任务栏/通知正确分组
  app.on('second-instance', () => {
    if (mainWindow) { mainWindow.show(); mainWindow.focus(); }
  });
  app.whenReady().then(boot);
  // 关窗仅隐藏到托盘，进程常驻；由托盘「退出」真正结束
  app.on('window-all-closed', () => { /* keep running in tray */ });
  app.on('before-quit', () => { isQuitting = true; });
  // 真正退出时统一清理：关 HTTP server + 回收 MCP 子进程，最后强制 exit 兜底。
  // 不清理的话，MCP server 子进程（映像名同为 MiniAgentWorkbenchV2.exe）会成孤儿残留，
  // 用户表现为「退出后任务管理器里进程退不干净」。
  app.on('will-quit', (e) => {
    e.preventDefault(); // 先拦截默认退出，完成清理后自行 exit
    try {
      trace('quit: 开始清理');
      if (server && typeof server.close === 'function') server.close();
      const { shutdownMcpServers } = require('../build/mcp.js');
      shutdownMcpServers();
      trace('quit: 清理完成');
    } catch (err) {
      trace('quit: 清理异常 ' + ((err && err.message) || err));
    }
    // 兜底：即使有句柄/回调未释放，也强制结束进程（保证不残留）
    app.exit(0);
  });
}

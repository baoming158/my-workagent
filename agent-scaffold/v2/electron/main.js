// Electron 主进程（对标 WorkBuddy：Electron 壳 spawn/承载 Node 后端，再开窗口）
const { app, BrowserWindow, Tray, Menu, nativeImage } = require('electron');
const path = require('path');

let mainWindow = null;
let tray = null;
let server = null;

async function boot() {
  // 注意：编译产物在 build/ 下（不是 dist/，dist 在本机被环境钩子锁定）
  const { startServer } = require('../build/server.js');
  server = await startServer();
  createWindow();
  createTray();
}

function createWindow() {
  const port = global.PORT || 8000;
  mainWindow = new BrowserWindow({
    width: 1180,
    height: 800,
    minWidth: 900,
    minHeight: 600,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  mainWindow.loadURL(`http://127.0.0.1:${port}`);
  mainWindow.on('closed', () => { mainWindow = null; });
}

function createTray() {
  try {
    // 无图标时退化为无托盘（避免缺图标崩溃）
    tray = new Tray(nativeImage.createEmpty());
    const ctx = Menu.buildFromTemplate([
      { label: '显示主窗口', click: () => mainWindow && mainWindow.show() },
      { label: '退出', click: () => app.quit() },
    ]);
    tray.setToolTip('Mini Agent Workbench V2');
    tray.setContextMenu(ctx);
  } catch (e) {
    console.warn('[electron] 托盘初始化跳过:', e.message);
  }
}

// 单实例锁（对标 launcher.py 的 SingleInstance）
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) { mainWindow.show(); mainWindow.focus(); }
  });
  app.whenReady().then(boot);
  app.on('window-all-closed', () => { /* 留在托盘，不退出 */ });
}

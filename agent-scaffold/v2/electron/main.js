// Electron 主进程（对标 WorkBuddy：Electron 壳 spawn/承载 Node 后端，再开窗口）
const { app, BrowserWindow, Tray, Menu, nativeImage } = require('electron');
const path = require('path');

let mainWindow = null;
let tray = null;
let server = null;
let isQuitting = false; // 区分「关闭到托盘」与「真正退出」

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
    title: 'Mini Agent Workbench V2',
    width: 1280,
    height: 820,
    minWidth: 960,
    minHeight: 640,
    backgroundColor: '#0f1115', // 与前端背景一致，避免白屏闪烁
    autoHideMenuBar: true,       // 隐藏默认菜单栏
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  mainWindow.loadURL(`http://127.0.0.1:${port}`);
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
}

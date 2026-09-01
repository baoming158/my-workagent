// 预加载脚本：安全桥（对标 WorkBuddy 的 preload IPC 安全桥接）
const { contextBridge, shell } = require('electron');

contextBridge.exposeInMainWorld('maw', {
  openExternal: (url) => shell.openExternal(url),
  platform: process.platform,
});

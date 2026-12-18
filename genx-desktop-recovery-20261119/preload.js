// preload.js — the ONLY bridge between renderer and main (§3.2)
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('genxDesktop', {
  getVersion: () => ipcRenderer.invoke('app:version'),
  getBridgeOverview: () => ipcRenderer.invoke('bridge:get-overview'),
  getBridgeAnalytics: (owner) => ipcRenderer.invoke('bridge:get-analytics', owner),
  setBridgeAnalyticsOwner: (owner) => ipcRenderer.invoke('bridge:set-analytics-owner', owner),
  getBridgeConfig: () => ipcRenderer.invoke('bridge:get-config'),
  saveBridgeConfig: (config) => ipcRenderer.invoke('bridge:save-config', config),
  detectMt5: () => ipcRenderer.invoke('bridge:detect-mt5'),
  installBridgeDependencies: () => ipcRenderer.invoke('bridge:install-dependencies'),
  startBridge: () => ipcRenderer.invoke('bridge:start'),
  stopBridge: () => ipcRenderer.invoke('bridge:stop'),
  setAutoTrading: (enabled) => ipcRenderer.invoke('bridge:set-auto-trading', enabled),
  onBridgeOverview: (callback) => {
    const listener = (_event, overview) => callback(overview);
    ipcRenderer.on('bridge:overview', listener);
    return () => ipcRenderer.removeListener('bridge:overview', listener);
  },
  onBridgeStatus: (callback) => {
    const listener = (_event, status) => callback(status);
    ipcRenderer.on('bridge:status', listener);
    return () => ipcRenderer.removeListener('bridge:status', listener);
  },

  onUpdateAvailable: (cb) =>
    ipcRenderer.on('update:available', (_event, info) => cb(info)),

  onDeepLink: (cb) =>
    ipcRenderer.on('deeplink', (_event, url) => cb(url)),
});

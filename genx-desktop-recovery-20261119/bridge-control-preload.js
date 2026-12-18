const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('genxBridge', {
  getConfig: () => ipcRenderer.invoke('bridge:get-config'),
  saveConfig: (config) => ipcRenderer.invoke('bridge:save-config', config),
  detectMt5: () => ipcRenderer.invoke('bridge:detect-mt5'),
  installDependencies: () => ipcRenderer.invoke('bridge:install-dependencies'),
  start: () => ipcRenderer.invoke('bridge:start'),
  stop: () => ipcRenderer.invoke('bridge:stop'),
  onStatus: (callback) => {
    const listener = (_event, status) => callback(status);
    ipcRenderer.on('bridge:status', listener);
    return () => ipcRenderer.removeListener('bridge:status', listener);
  },
});

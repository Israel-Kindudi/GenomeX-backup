const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('genxAdminMonitor', {
  getData: () => ipcRenderer.invoke('admin-monitor:get-data'),
  onUpdate: (callback) => {
    const listener = (_event, data) => callback(data);
    ipcRenderer.on('admin-monitor:update', listener);
    ipcRenderer.send('admin-monitor:subscribe');
    return () => ipcRenderer.removeListener('admin-monitor:update', listener);
  },
});

// main.js — GenX desktop shell (Hour 1)
const { app, BrowserWindow, dialog, ipcMain, Menu, safeStorage, shell } = require('electron');
const crypto = require('crypto');
const path = require('path');
const fs = require('fs');
const { spawn } = require('child_process');
const readline = require('readline');
const net = require('net');

if (app.isPackaged) {
  app.setPath('userData', path.join(app.getPath('appData'), 'genx-desktop-localtest'));
}

const BRIDGE_URL = 'wss://genx.vortech.markets/bridge/';
let bridgeConfigPath;
let mainWindow;
let bridgeProcess;
let desktopBridgeAnalytics = null;
let desktopBridgeAnalyticsOwner = null;
let frontendProcess;
let frontendOrigin;
let mainFrontendUrl;
let startupLogPath;
let mainLoadErrorShown = false;
const MAX_DIAGNOSTIC_LOG_BYTES = 10 * 1024 * 1024;
const bootstrapLogPath = path.join(
  process.env.TEMP || process.env.TMP || process.cwd(),
  'genx-desktop-bootstrap.log',
);
const desktopBridgeOverview = {
  available: true,
  connected: false,
  authenticated: false,
  configured: false,
  autoTrading: false,
  autoTradingBlocked: null,
  account: null,
  risk: {
    riskPerTradeCapPct: 0.25,
    maxOpenPositions: 3,
    dailyLossStopPct: 1,
    symbolPolicy: 'Authenticated bridge allowlist',
  },
};
function logStartup(message, detail) {
  const detailText = detail
    ? ` ${detail instanceof Error ? detail.stack || detail.message : String(detail)}`
    : '';
  const line = `[${new Date().toISOString()}] ${message}${detailText}`;
  console.error(line);
  try {
    const logPath = startupLogPath || path.join(app.getPath('userData'), 'startup.log');
    fs.mkdirSync(path.dirname(logPath), { recursive: true });
    try {
      const size = fs.existsSync(logPath) ? fs.statSync(logPath).size : 0;
      if (size >= MAX_DIAGNOSTIC_LOG_BYTES) {
        const archivePath = `${logPath}.1`;
        if (fs.existsSync(archivePath)) {
          fs.unlinkSync(archivePath);
        }
        fs.renameSync(logPath, archivePath);
      }
    } catch (rotationError) {
      console.error('Unable to rotate the GenX startup log:', rotationError);
    }
    fs.appendFileSync(logPath, `${line}\n`, 'utf8');
  } catch (error) {
    console.error('Unable to write the GenX startup log:', error);
  }
}

function logBootstrap(message, detail) {
  const detailText = detail
    ? ` ${detail instanceof Error ? detail.stack || detail.message : String(detail)}`
    : '';
  const line = `[${new Date().toISOString()}] ${message}${detailText}`;
  try {
    try {
      const size = fs.existsSync(bootstrapLogPath)
        ? fs.statSync(bootstrapLogPath).size
        : 0;
      if (size >= MAX_DIAGNOSTIC_LOG_BYTES) {
        const archivePath = `${bootstrapLogPath}.1`;
        if (fs.existsSync(archivePath)) {
          fs.unlinkSync(archivePath);
        }
        fs.renameSync(bootstrapLogPath, archivePath);
      }
    } catch (rotationError) {
      console.error('Unable to rotate the GenX bootstrap log:', rotationError);
    }
    fs.appendFileSync(bootstrapLogPath, `${line}\n`, 'utf8');
  } catch (error) {
    console.error('Unable to write the GenX bootstrap log:', error);
  }
}

logBootstrap('GenX main module loaded', process.execPath);

function reportMainLoadError(message, detail) {
  logStartup(message, detail);
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.show();
  }
  if (!mainLoadErrorShown) {
    mainLoadErrorShown = true;
    dialog.showErrorBox('GenX could not load', detail instanceof Error ? detail.message : String(detail));
  }
}

let fatalExceptionHandled = false;
function handleFatalMainError(message, error) {
  if (fatalExceptionHandled) {
    return;
  }
  fatalExceptionHandled = true;
  const detail = error instanceof Error ? error : new Error(String(error));
  logBootstrap(message, detail);
  logStartup(message, detail);
  try {
    dialog.showErrorBox('GenX', 'An internal error occurred. Details were written to the log.');
  } finally {
    app.exit(1);
  }
}

process.on('uncaughtException', (error, origin) => {
  handleFatalMainError(`Fatal main-process exception (${origin})`, error);
});

process.on('unhandledRejection', (reason) => {
  handleFatalMainError('Unhandled main-process rejection', reason);
});

function isAllowed(url) {
  try {
    return Boolean(frontendOrigin) && new URL(url).origin === frontendOrigin;
  } catch {
    return false;
  }
}

function openExternalUrl(url) {
  try {
    const parsedUrl = new URL(url);
    if (parsedUrl.protocol !== 'https:' && parsedUrl.protocol !== 'http:') {
      return;
    }

    shell.openExternal(url).catch((error) => {
      console.error(`Unable to open external URL "${url}":`, error);
    });
  } catch (error) {
    console.error(`Unable to parse external URL "${url}":`, error);
  }
}

function createWindow(frontendUrl) {
  if (!frontendUrl) {
    throw new Error('The local GenX frontend URL is not available');
  }
  logStartup('Creating main window', frontendUrl);
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    show: false,
    icon: path.join(__dirname, 'build', 'genx.ico'),
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false,
      preload: path.join(__dirname, 'preload.js'),
    },
  });

  mainWindow.once('ready-to-show', () => {
    logStartup('Main window is ready to show');
    mainWindow.show();
  });

  mainWindow.webContents.on('did-finish-load', () => {
    logStartup('Main frontend finished loading');
  });

  mainWindow.webContents.on('did-fail-load', (_event, errorCode, description, validatedURL, isMainFrame) => {
    if (!isMainFrame || errorCode === -3) {
      return;
    }
    reportMainLoadError(
      'Main frontend failed to load',
      `${description} (${errorCode}) at ${validatedURL}`,
    );
  });

  mainWindow.webContents.on('render-process-gone', (_event, details) => {
    reportMainLoadError('Main renderer process exited', JSON.stringify(details));
  });

  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!isAllowed(url)) {
      event.preventDefault();
      openExternalUrl(url);
    }
  });

  mainWindow.webContents.on('will-redirect', (event, url) => {
    if (!isAllowed(url)) {
      event.preventDefault();
      openExternalUrl(url);
    }
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    openExternalUrl(url);
    return { action: 'deny' };
  });

  mainWindow.loadURL(frontendUrl).catch((error) => {
    reportMainLoadError(`Unable to load the local GenX frontend at ${frontendUrl}`, error);
  });
}

function frontendServerRoot() {
  return app.isPackaged
    ? path.join(process.resourcesPath, 'frontend')
    : path.join(__dirname, '..', 'genx-website-production-v3', 'frontend', '.next', 'standalone');
}

function listenOnAvailablePort(port) {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once('error', reject);
    server.listen(port || 0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close((error) => error ? reject(error) : resolve(port));
    });
  });
}

async function findAvailablePort(preferredPort) {
  if (preferredPort) {
    try {
      return await listenOnAvailablePort(preferredPort);
    } catch {
      // Pick a fresh local port if the saved one is no longer available.
    }
  }
  return listenOnAvailablePort(0);
}

function waitForFrontend(port, child) {
  const url = `http://127.0.0.1:${port}`;
  const deadline = Date.now() + 30000;
  return new Promise((resolve, reject) => {
    const check = async () => {
      if (child.spawnError) {
        reject(new Error(`Unable to launch local frontend server: ${child.spawnError.message}`));
        return;
      }
      if (child.exitCode !== null) {
        reject(new Error(`Local frontend server exited with code ${child.exitCode}`));
        return;
      }
      try {
        const response = await fetch(url);
        if (response.status < 500) {
          resolve(url);
          return;
        }
      } catch {
        // The server is still starting.
      }
      if (Date.now() >= deadline) {
        reject(new Error('Timed out while starting the local GenX frontend'));
        return;
      }
      setTimeout(check, 250);
    };
    check();
  });
}

async function startFrontendServer() {
  const serverRoot = frontendServerRoot();
  const serverPath = path.join(serverRoot, 'server.js');
  logStartup('Starting local frontend server', serverPath);
  if (!fs.existsSync(serverPath)) {
    throw new Error(`Packaged GenX frontend is missing: ${serverPath}. Build the desktop frontend first.`);
  }

  const userDataPath = app.getPath('userData');
  const portPath = path.join(userDataPath, 'frontend-port');
  const savedPort = fs.existsSync(portPath)
    ? Number(fs.readFileSync(portPath, 'utf8'))
    : 0;
  const port = await findAvailablePort(Number.isInteger(savedPort) ? savedPort : 0);
  fs.mkdirSync(userDataPath, { recursive: true });
  fs.writeFileSync(portPath, String(port));
  const secretPath = path.join(userDataPath, 'nextauth-secret');
  let nextAuthSecret = process.env.NEXTAUTH_SECRET;
  if (!nextAuthSecret) {
    if (fs.existsSync(secretPath)) {
      nextAuthSecret = fs.readFileSync(secretPath, 'utf8');
    } else {
      nextAuthSecret = crypto.randomBytes(32).toString('hex');
      fs.mkdirSync(path.dirname(secretPath), { recursive: true });
      fs.writeFileSync(secretPath, nextAuthSecret, { mode: 0o600 });
    }
  }

  const child = spawn(process.execPath, [serverPath], {
    cwd: serverRoot,
    env: {
      ...process.env,
      ELECTRON_RUN_AS_NODE: '1',
      NODE_ENV: 'production',
      HOSTNAME: '127.0.0.1',
      PORT: String(port),
      NODE_PATH: [
        path.join(serverRoot, 'runtime-modules'),
        process.env.NODE_PATH,
      ].filter(Boolean).join(path.delimiter),
      NEXTAUTH_URL: `http://127.0.0.1:${port}`,
      NEXTAUTH_SECRET: nextAuthSecret,
    },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  frontendProcess = child;
  child.stdout.on('data', (data) => logStartup(`[frontend] ${data.toString().trim()}`));
  child.stderr.on('data', (data) => logStartup(`[frontend] ${data.toString().trim()}`));
  child.once('error', (error) => {
    child.spawnError = error;
    logStartup('Unable to start local frontend server', error);
  });
  child.once('close', (code, signal) => {
    if (frontendProcess === child) frontendProcess = null;
    logStartup('Local frontend server closed', `code=${code} signal=${signal || 'none'}`);
  });

  const frontendUrl = await waitForFrontend(port, child);
  frontendOrigin = new URL(frontendUrl).origin;
  logStartup('Local frontend server is available', frontendUrl);
  return frontendUrl;
}

function bridgeRuntimePath() {
  return app.isPackaged
    ? path.join(process.resourcesPath, 'bridge-runtime', 'bridge_client.py')
    : path.join(__dirname, 'bridge-runtime', 'bridge_client.py');
}

function assertFrontendSender(event) {
  if (event.senderFrame !== event.sender.mainFrame || !isAllowed(event.senderFrame.url)) {
    throw new Error('Trading controls are only available to the GenX production page');
  }
}

function readBridgeConfig() {
  if (!fs.existsSync(bridgeConfigPath)) {
    return null;
  }
  if (!safeStorage.isEncryptionAvailable()) {
    throw new Error('Windows secure credential storage is unavailable');
  }

  const encrypted = fs.readFileSync(bridgeConfigPath, 'utf8');
  return JSON.parse(safeStorage.decryptString(Buffer.from(encrypted, 'base64')));
}

function writeBridgeConfig(config) {
  if (!safeStorage.isEncryptionAvailable()) {
    throw new Error('Windows secure credential storage is unavailable');
  }
  fs.mkdirSync(path.dirname(bridgeConfigPath), { recursive: true });
  const encrypted = safeStorage.encryptString(JSON.stringify(config));
  fs.writeFileSync(bridgeConfigPath, encrypted.toString('base64'), { mode: 0o600 });
}

function emitBridgeStatus(status) {
  if (status.event === 'client_analytics' && status.analytics) {
    if (!desktopBridgeAnalyticsOwner) {
      status = {
        event: 'client_analytics_error',
        message: 'Sign in and connect the bridge to associate MT5 history with your account.',
      };
    } else {
      desktopBridgeAnalytics = status.analytics;
      status = { ...status, analyticsOwner: desktopBridgeAnalyticsOwner };
    }
  } else if (status.event === 'mt5_account') {
    desktopBridgeOverview.account = {
      login: status.login,
      server: status.server,
      currency: status.currency,
      balance: status.balance,
      equity: status.equity,
      marginFree: status.margin_free,
      marginLevel: status.margin_level,
      openPositions: status.open_positions ?? 0,
      connected: status.connected,
      tradeAllowed: status.trade_allowed,
      isDemo: status.is_demo,
      positions: Array.isArray(status.positions) ? status.positions : [],
      updatedAt: new Date().toISOString(),
    };
  } else if (status.event === 'authenticated') {
    desktopBridgeOverview.connected = true;
    desktopBridgeOverview.authenticated = true;
  } else if (status.event === 'configured') {
    desktopBridgeOverview.configured = true;
    if (Number.isFinite(status.riskPerTradeCapPct)) {
      desktopBridgeOverview.risk.riskPerTradeCapPct = status.riskPerTradeCapPct;
    }
    if (Number.isFinite(status.dailyLossStopPct)) {
      desktopBridgeOverview.risk.dailyLossStopPct = status.dailyLossStopPct;
    }
    if (Number.isFinite(status.max_positions)) {
      desktopBridgeOverview.risk.maxOpenPositions = status.max_positions;
    }
    desktopBridgeOverview.risk.symbolPolicy = status.symbolPolicy || 'Authenticated bridge allowlist';
  } else if (status.event === 'auto_trading') {
    desktopBridgeOverview.autoTrading = Boolean(status.enabled);
    desktopBridgeOverview.autoTradingBlocked = status.blocked || null;
  } else if (status.event === 'connection_error' || status.event === 'auth_error' ||
             status.event === 'disconnected' || status.event === 'stopped' ||
             status.event === 'error') {
    desktopBridgeOverview.connected = false;
    desktopBridgeOverview.authenticated = false;
    desktopBridgeOverview.configured = false;
    desktopBridgeOverview.autoTrading = false;
    if (desktopBridgeOverview.account) {
      desktopBridgeOverview.account.connected = false;
    }
  }

  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('bridge:status', status);
    mainWindow.webContents.send('bridge:overview', { ...desktopBridgeOverview });
  }
}

function pythonExecutable() {
  const localVenvPython = path.join(__dirname, '.venv', 'Scripts', 'python.exe');
  const bundledPython = path.join(process.resourcesPath, 'bridge-runtime', 'python', 'python.exe');
  if (!app.isPackaged && fs.existsSync(localVenvPython)) {
    return localVenvPython;
  }
  if (app.isPackaged) {
    if (fs.existsSync(bundledPython)) {
      return bundledPython;
    }
    throw new Error(
      `The bundled bridge Python runtime is missing: ${bundledPython}. Reinstall GenX Desktop.`,
    );
  }
  return basePythonExecutable();
}

function basePythonExecutable() {
  return process.env.GENX_PYTHON || 'python';
}

function startBridgeWorker(mode, config) {
  if (bridgeProcess) {
    throw new Error('The bridge client is already running');
  }

  const workerPath = bridgeRuntimePath();
  if (!fs.existsSync(workerPath)) {
    throw new Error(`Bridge client runtime is missing: ${workerPath}`);
  }

  const executable = pythonExecutable();
  logStartup(`Starting ${mode} worker`, JSON.stringify({ executable, workerPath }));
  const child = spawn(executable, [workerPath, mode], {
    windowsHide: true,
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  if (mode === 'bridge') {
    desktopBridgeAnalytics = null;
  }
  bridgeProcess = child;
  desktopBridgeOverview.connected = false;
  desktopBridgeOverview.authenticated = false;
  desktopBridgeOverview.configured = false;
  desktopBridgeOverview.autoTrading = false;
  desktopBridgeOverview.autoTradingBlocked = null;
  desktopBridgeOverview.risk.symbolPolicy = 'Waiting for authenticated bridge allowlist';

  const stdout = readline.createInterface({ input: child.stdout });
  let lastWorkerExitStatus = null;
  stdout.on('line', (line) => {
    try {
      const status = JSON.parse(line);
      if (status.event === 'runtime_diagnostics' || status.event === 'error') {
        logStartup(`Bridge worker ${status.event}`, JSON.stringify(status));
      }
      if (['error', 'auth_error', 'connection_error', 'disconnected'].includes(status.event)) {
        lastWorkerExitStatus = status;
      }
      emitBridgeStatus(status);
    } catch (error) {
      console.error('Invalid bridge worker output:', error);
    }
  });

  const stderr = readline.createInterface({ input: child.stderr });
  stderr.on('line', (line) => {
    console.error(`[bridge] ${line}`);
    logStartup('Bridge worker stderr', line);
  });

  child.once('error', (error) => {
    emitBridgeStatus({
      event: 'error',
      message: `Unable to start Python bridge client with ${executable}: ${error.message}`,
    });
  });
  child.stdin.on('error', (error) => {
    emitBridgeStatus({ event: 'error', message: `Unable to provide bridge settings to Python: ${error.message}` });
  });
  child.once('close', (code, signal) => {
    if (bridgeProcess === child) {
      bridgeProcess = null;
    }
    logStartup(`${mode} worker closed`, `code=${code} signal=${signal || 'none'}`);
    if (mode === 'probe') {
      desktopBridgeOverview.connected = false;
      emitBridgeStatus({ event: 'probe_complete', success: code === 0 && signal === null, code, signal });
      return;
    }
    const exitDetail = `Bridge worker exited with code ${code}` +
      (signal ? ` after signal ${signal}` : '');
    const lastStatus = lastWorkerExitStatus
      ? ` Last status: ${lastWorkerExitStatus.event}` +
        (lastWorkerExitStatus.message ? ` — ${lastWorkerExitStatus.message}` : '')
      : '';
    emitBridgeStatus({
      event: 'stopped',
      code,
      signal,
      lastEvent: lastWorkerExitStatus?.event || null,
      message: `${exitDetail}.${lastStatus}`,
    });
  });

  child.stdin.write(`${JSON.stringify(config)}\n`);
  if (mode === 'probe') {
    child.stdin.end();
  }
}

function detectMt5Account() {
  const config = readBridgeConfig() || {};
  startBridgeWorker('probe', { mt5Path: config.mt5Path || '' });
}

function sendBridgeCommand(command) {
  if (!bridgeProcess || bridgeProcess.killed || !bridgeProcess.stdin.writable) {
    throw new Error('Start and authenticate the MT5 bridge before changing automatic trading');
  }
  bridgeProcess.stdin.write(`${JSON.stringify(command)}\n`);
}

ipcMain.handle('bridge:get-overview', (event) => {
  assertFrontendSender(event);
  return { ...desktopBridgeOverview };
});

ipcMain.handle('bridge:get-analytics', (event, owner) => {
  assertFrontendSender(event);
  return typeof owner === 'string' &&
    owner.trim().toLowerCase() === desktopBridgeAnalyticsOwner
    ? desktopBridgeAnalytics
    : null;
});

ipcMain.handle('bridge:set-analytics-owner', (event, owner) => {
  assertFrontendSender(event);
  if (typeof owner !== 'string' || !owner.includes('@')) {
    throw new Error('A verified signed-in account is required to link MT5 history');
  }
  desktopBridgeAnalyticsOwner = owner.trim().toLowerCase();
  desktopBridgeAnalytics = null;
  return { linked: true };
});

ipcMain.handle('bridge:set-auto-trading', async (event, enabled) => {
  assertFrontendSender(event);
  if (typeof enabled !== 'boolean') {
    throw new TypeError('Automatic trading state must be a boolean');
  }

  if (!enabled) {
    sendBridgeCommand({ command: 'auto_trading', enabled: false });
    desktopBridgeOverview.autoTrading = false;
    return { ...desktopBridgeOverview };
  }

  const account = desktopBridgeOverview.account;
  if (!desktopBridgeOverview.connected || !desktopBridgeOverview.authenticated ||
      !desktopBridgeOverview.configured || !account?.connected || !account.tradeAllowed) {
    throw new Error('Connect and authenticate a trade-enabled MT5 account and receive bridge risk configuration first.');
  }

  if (desktopBridgeOverview.autoTradingBlocked) {
    throw new Error(`Automatic trading is blocked: ${desktopBridgeOverview.autoTradingBlocked}`);
  }

  if (!account.isDemo) {
    throw new Error('Live trading is disabled. Connect a demo MT5 account to enable automation.');
  }

  sendBridgeCommand({
    command: 'auto_trading',
    enabled: true,
  });
  desktopBridgeOverview.autoTrading = true;
  desktopBridgeOverview.autoTradingBlocked = null;
  return { ...desktopBridgeOverview };
});

ipcMain.handle('bridge:get-config', (event) => {
  assertFrontendSender(event);
  const config = readBridgeConfig();
  return {
    licenseConfigured: Boolean(config?.license),
    mt5Path: config?.mt5Path || '',
    dailyLossStopOverridePct: config?.dailyLossStopOverridePct ?? null,
    bridgeUrl: BRIDGE_URL,
    executionMode: 'demo only',
    maxPositions: 3,
  };
});

ipcMain.handle('bridge:save-config', (event, values) => {
  assertFrontendSender(event);
  if (!values || typeof values !== 'object') {
    throw new TypeError('Bridge settings are required');
  }
  const existing = readBridgeConfig() || {};
  const license = String(values.license || '').trim() || existing.license || '';
  const mt5Path = String(values.mt5Path || '').trim();
  const hasDailyLossStopOverride =
    Object.prototype.hasOwnProperty.call(values, 'dailyLossStopOverridePct') &&
    values.dailyLossStopOverridePct !== undefined;
  const dailyLossStopOverridePct = hasDailyLossStopOverride
    ? values.dailyLossStopOverridePct
    : existing.dailyLossStopOverridePct ?? null;
  if (!license) {
    throw new Error('A bridge license key is required');
  }
  if (dailyLossStopOverridePct !== null &&
      (typeof dailyLossStopOverridePct !== 'number' ||
       !Number.isFinite(dailyLossStopOverridePct) ||
       dailyLossStopOverridePct < 0 ||
       dailyLossStopOverridePct > 20)) {
    throw new RangeError('Daily loss stop override must be between 0 and 20 percent');
  }

  writeBridgeConfig({
    ...existing,
    license,
    mt5Path,
    dailyLossStopOverridePct,
  });
  return { saved: true, licenseConfigured: true, dailyLossStopOverridePct };
});

ipcMain.handle('bridge:detect-mt5', (event) => {
  assertFrontendSender(event);
  detectMt5Account();
  return { started: true };
});

ipcMain.handle('bridge:install-dependencies', (event) => {
  assertFrontendSender(event);
  const scriptPath = app.isPackaged
    ? path.join(process.resourcesPath, 'bridge-runtime', 'setup-bridge.ps1')
    : path.join(__dirname, 'bridge-runtime', 'setup-bridge.ps1');
  const requirementsPath = app.isPackaged
    ? path.join(process.resourcesPath, 'bridge-runtime', 'requirements-bridge.txt')
    : path.join(__dirname, 'bridge-runtime', 'requirements-bridge.txt');
  const venvPath = app.isPackaged
    ? path.join(app.getPath('userData'), 'bridge-python')
    : path.join(__dirname, '.venv');
  const bundledPythonPath = app.isPackaged
    ? path.join(process.resourcesPath, 'bridge-runtime', 'python', 'python.exe')
    : '';

  if (app.isPackaged && !fs.existsSync(bundledPythonPath)) {
    throw new Error(`The bundled bridge Python runtime is missing: ${bundledPythonPath}`);
  }
  if (!fs.existsSync(scriptPath) || !fs.existsSync(requirementsPath)) {
    throw new Error('Bridge dependency installer is missing from this app package');
  }

  const child = spawn('powershell.exe', [
    '-NoProfile',
    '-ExecutionPolicy', 'Bypass',
    '-File', scriptPath,
    '-BasePythonPath', basePythonExecutable(),
    '-VenvPath', venvPath,
    '-RequirementsPath', requirementsPath,
    '-BundledPythonPath', bundledPythonPath,
  ], { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });

  child.stdout.on('data', (data) => {
    const message = data.toString().trim();
    logStartup('Bridge dependency setup', message);
    emitBridgeStatus({ event: 'setup', message });
  });
  child.stderr.on('data', (data) => {
    const message = data.toString().trim();
    logStartup('Bridge dependency setup error', message);
    emitBridgeStatus({ event: 'setup_error', message });
  });
  child.once('error', (error) => emitBridgeStatus({ event: 'error', message: `Dependency setup failed: ${error.message}` }));
  child.once('close', (code, signal) => {
    if (code !== 0 || signal !== null) {
      emitBridgeStatus({
        event: 'error',
        message: `Python dependency setup exited with code ${code}${signal ? ` after signal ${signal}` : ''}`,
      });
      return;
    }

    const detectionAlreadyRunning = Boolean(bridgeProcess);
    emitBridgeStatus({
      event: 'setup_done',
      message: detectionAlreadyRunning
        ? 'Python bridge runtime is ready; MT5 is already initialized.'
        : 'Python bridge runtime is ready. Initializing the default MT5 terminal…',
      detectingMt5: !detectionAlreadyRunning,
    });
    if (!detectionAlreadyRunning) {
      try {
        detectMt5Account();
      } catch (error) {
        emitBridgeStatus({ event: 'mt5_detection_error', message: error.message });
      }
    }
  });
  return { started: true };
});

ipcMain.handle('bridge:start', (event) => {
  assertFrontendSender(event);
  const config = readBridgeConfig();
  if (!config || !config.license) {
    throw new Error('Save a bridge license key before connecting');
  }
  startBridgeWorker('bridge', {
    ...config,
    bridgeUrl: BRIDGE_URL,
    statePath: path.join(app.getPath('userData'), 'bridge-state.sqlite3'),
    riskLimits: {
      maxRiskPerTradePct: 0.25,
      maxOpenPositions: 3,
      dailyLossStopPct: 1,
    },
  });
  return { started: true, executionMode: 'manual opt-in' };
});

ipcMain.handle('bridge:stop', (event) => {
  assertFrontendSender(event);
  if (bridgeProcess && !bridgeProcess.killed) {
    bridgeProcess.stdin.write('{"command":"stop"}\n');
    emitBridgeStatus({ event: 'stopping' });
  }
  return { stopping: true };
});

ipcMain.handle('app:version', () => app.getVersion());

app.whenReady().then(async () => {
  bridgeConfigPath = path.join(app.getPath('userData'), 'bridge-config.enc');
  startupLogPath = path.join(app.getPath('userData'), 'startup.log');
  logStartup('GenX Desktop is ready', JSON.stringify({
    version: app.getVersion(),
    packaged: app.isPackaged,
    executable: process.execPath,
    resourcesPath: process.resourcesPath,
  }));
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    {
      label: 'GenX',
      submenu: [
        { type: 'separator' },
        { role: 'quit' },
      ],
    },
  ]));
  try {
    mainFrontendUrl = await startFrontendServer();
    createWindow(mainFrontendUrl);
  } catch (error) {
    logStartup('Unable to start GenX Desktop', error);
    dialog.showErrorBox('GenX could not start', error.message);
    app.quit();
    return;
  }
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow(mainFrontendUrl);
  });
}).catch((error) => {
  logBootstrap('Electron startup failed', error);
  logStartup('Electron startup failed', error);
  dialog.showErrorBox('GenX could not start', error.message || String(error));
  app.quit();
});

app.on('before-quit', () => {
  logStartup('GenX Desktop is shutting down');
  desktopBridgeOverview.autoTrading = false;
  if (bridgeProcess && !bridgeProcess.killed) {
    bridgeProcess.kill();
  }
  if (frontendProcess && !frontendProcess.killed) {
    frontendProcess.kill();
  }
});

app.on('browser-window-created', (_event, window) => {
  if (window !== mainWindow) {
    return;
  }
  window.on('closed', () => {
    mainWindow = null;
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});

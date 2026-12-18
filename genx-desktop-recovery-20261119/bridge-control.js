const endpoint = document.querySelector('#endpoint');
const account = document.querySelector('#account');
const status = document.querySelector('#status');
const form = document.querySelector('#settings');
const usernameInput = document.querySelector('#username');
const passwordInput = document.querySelector('#password');
const licenseInput = document.querySelector('#license');
const mt5PathInput = document.querySelector('#mt5Path');
const detectButton = document.querySelector('#detect');
const saveButton = document.querySelector('#save');
const connectButton = document.querySelector('#connect');
const disconnectButton = document.querySelector('#disconnect');
const installButton = document.querySelector('#install');

function showStatus(message) {
  status.textContent = message;
}

function showWorkerEvent(message) {
  const event = message.event;
  if (event === 'setup_done') {
    installButton.disabled = false;
    detectButton.disabled = Boolean(message.detectingMt5);
    showStatus(message.message);
    return;
  }

  if (event === 'setup_error') {
    showStatus(`Dependency setup failed: ${message.message}`);
    return;
  }

  if (event === 'probe_complete') {
    detectButton.disabled = false;
    if (message.success) {
      showStatus('MT5 account detected. No trade request was sent.');
    }
    return;
  }

  if (event === 'mt5_detection_error') {
    detectButton.disabled = false;
    showStatus(`MT5 detection failed: ${message.message}`);
    return;
  }

  if (event === 'error') {
    installButton.disabled = false;
    detectButton.disabled = false;
  }

  if (event === 'mt5_account') {
    account.textContent = [
      `Login: ${message.login}`,
      `Server: ${message.server}`,
      `Currency: ${message.currency}`,
      `Balance: ${message.balance}`,
      `Equity: ${message.equity}`,
      `Terminal connected: ${message.connected}`,
      `Trading allowed by terminal: ${message.tradeAllowed}`,
    ].join('\n');
    showStatus('MT5 account detected. No trade request was sent.');
    return;
  }

  if (event === 'signal_preview') {
    showStatus(`Signal received while automatic trading is off; not executed: ${message.payload?.action || ''} ${message.payload?.symbol || ''}`);
    return;
  }

  if (event === 'trade_executed') {
    showStatus(`Order submitted: ${message.action} ${message.symbol}, volume ${message.volume}, ticket ${message.ticket}.`);
    return;
  }

  if (event === 'ack') {
    showStatus(`Signal ${message.id || ''}: ${message.status || 'unknown'}${message.reason ? ` — ${message.reason}` : ''}`);
    return;
  }

  const descriptions = {
    connecting: 'Connecting to the GenX bridge…',
    authenticated: 'Authenticated. Waiting for bridge configuration.',
    configured: `Bridge configuration received. Allowed symbols: ${(message.symbols || []).join(', ') || '(none)'}. Automatic trading remains off until explicitly enabled.`,
    connection_error: `Bridge unavailable: ${message.message}`,
    auth_error: `Bridge authentication failed: ${message.message}`,
    stopped: message.message || 'Bridge client stopped.',
    stopping: 'Stopping bridge client…',
    error: message.message || 'Bridge client error.',
    disconnected: 'Disconnected from the GenX bridge.',
    heartbeat: 'Bridge connected; heartbeat received.',
    setup_done: message.message,
    setup: message.message,
  };
  if (descriptions[event]) {
    showStatus(descriptions[event]);
  }
}

window.genxBridge.onStatus(showWorkerEvent);

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  saveButton.disabled = true;
  try {
    const result = await window.genxBridge.saveConfig({
      username: usernameInput.value,
      password: passwordInput.value,
      license: licenseInput.value,
      mt5Path: mt5PathInput.value,
    });
    passwordInput.value = '';
    showStatus(`Encrypted settings saved for ${result.username}.`);
  } catch (error) {
    showStatus(error.message);
  } finally {
    saveButton.disabled = false;
  }
});

detectButton.addEventListener('click', async () => {
  detectButton.disabled = true;
  account.textContent = 'Initializing the existing MT5 terminal…';
  try {
    await window.genxBridge.detectMt5();
  } catch (error) {
    detectButton.disabled = false;
    account.textContent = 'MT5 detection failed.';
    showStatus(error.message);
  }
});

installButton.addEventListener('click', async () => {
  installButton.disabled = true;
  try {
    await window.genxBridge.installDependencies();
    showStatus('Installing Python bridge dependencies…');
  } catch (error) {
    showStatus(error.message);
    installButton.disabled = false;
  }
});

connectButton.addEventListener('click', async () => {
  connectButton.disabled = true;
  try {
    const result = await window.genxBridge.start();
    showStatus(`Bridge client connected; automatic trading is off (${result.executionMode}).`);
  } catch (error) {
    showStatus(error.message);
  } finally {
    connectButton.disabled = false;
  }
});

disconnectButton.addEventListener('click', async () => {
  try {
    await window.genxBridge.stop();
  } catch (error) {
    showStatus(error.message);
  }
});

window.genxBridge.getConfig().then((config) => {
  endpoint.textContent = config.bridgeUrl;
  usernameInput.value = config.username;
  mt5PathInput.value = config.mt5Path;
  licenseInput.placeholder = config.licenseConfigured ? 'Saved securely' : '';
  licenseInput.required = !config.licenseConfigured;
  passwordInput.placeholder = config.credentialsConfigured ? 'Leave blank to keep saved password' : '';
}).catch((error) => {
  showStatus(error.message);
});

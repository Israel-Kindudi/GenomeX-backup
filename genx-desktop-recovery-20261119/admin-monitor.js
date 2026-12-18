const elements = {
  trading: document.querySelector('#trading'),
  bridge: document.querySelector('#bridge'),
  account: document.querySelector('#account'),
  equity: document.querySelector('#equity'),
  positionCount: document.querySelector('#position-count'),
  risk: document.querySelector('#risk'),
  blocked: document.querySelector('#blocked'),
  positions: document.querySelector('#positions'),
  snapshot: document.querySelector('#snapshot'),
  activity: document.querySelector('#activity'),
};

function currency(value, code) {
  if (!Number.isFinite(Number(value))) return '—';
  return new Intl.NumberFormat(undefined, {
    style: 'currency',
    currency: code || 'USD',
    maximumFractionDigits: 2,
  }).format(Number(value));
}

function cell(row, value) {
  const element = document.createElement('td');
  element.textContent = value == null ? '—' : String(value);
  row.appendChild(element);
}

function renderPositions(positions) {
  elements.positions.replaceChildren();
  if (!positions.length) {
    const row = document.createElement('tr');
    const empty = document.createElement('td');
    empty.colSpan = 9;
    empty.className = 'empty';
    empty.textContent = 'No open positions in the latest account snapshot.';
    row.appendChild(empty);
    elements.positions.appendChild(row);
    return;
  }

  for (const position of positions) {
    const row = document.createElement('tr');
    cell(row, position.ticket);
    cell(row, position.symbol);
    cell(row, position.side);
    cell(row, position.volume);
    cell(row, position.priceOpen);
    cell(row, position.priceCurrent);
    cell(row, position.stopLoss || '—');
    cell(row, position.takeProfit || '—');
    cell(row, position.profit);
    elements.positions.appendChild(row);
  }
}

function renderActivity(activity) {
  elements.activity.replaceChildren();
  if (!activity.length) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = 'No session activity yet.';
    elements.activity.appendChild(empty);
    return;
  }

  for (const item of activity) {
    const entry = document.createElement('div');
    entry.className = 'event';
    const time = document.createElement('time');
    time.dateTime = item.timestamp;
    time.textContent = new Date(item.timestamp).toLocaleString();
    const detail = document.createElement('span');
    detail.textContent = item.message;
    entry.append(time, detail);
    elements.activity.appendChild(entry);
  }
}

function render(data) {
  const overview = data.overview;
  const account = overview.account;
  elements.trading.textContent = `Automatic trading ${overview.autoTrading ? 'ON' : 'OFF'}`;
  elements.trading.className = `value ${overview.autoTrading ? 'good' : 'warn'}`;
  elements.bridge.textContent = overview.authenticated
    ? overview.configured ? 'Authenticated and configured' : 'Authenticated; awaiting configuration'
    : overview.connected ? 'Connected; awaiting authentication' : 'Disconnected';
  elements.bridge.className = `value ${overview.authenticated ? 'good' : 'warn'}`;
  elements.account.textContent = account
    ? `${account.login} · ${account.server} · ${account.isDemo ? 'Demo' : 'Live'}`
    : 'Not detected';
  elements.equity.textContent = account ? currency(account.equity, account.currency) : '—';
  elements.positionCount.textContent = account ? String(account.openPositions) : '—';
  elements.risk.textContent = `${overview.risk.riskPerTradeCapPct}% / trade · ${overview.risk.maxOpenPositions} positions · ${overview.risk.dailyLossStopPct}% daily stop`;
  elements.blocked.textContent = overview.autoTradingBlocked || (overview.autoTrading ? 'Entries enabled' : 'Entries disabled');
  elements.blocked.className = `value ${overview.autoTradingBlocked ? 'bad' : overview.autoTrading ? 'good' : 'warn'}`;
  renderPositions(account?.positions || []);
  elements.snapshot.textContent = account?.updatedAt
    ? `Last MT5 snapshot: ${new Date(account.updatedAt).toLocaleString()}.`
    : 'No MT5 snapshot received.';
  renderActivity(data.activity);
}

window.genxAdminMonitor.onUpdate(render);
window.genxAdminMonitor.getData().then(render).catch((error) => {
  elements.bridge.textContent = `Monitoring unavailable: ${error.message}`;
  elements.bridge.className = 'value bad';
});
